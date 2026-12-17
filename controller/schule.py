"""Schule – Lernaufträge des Menschen, geprüft vom Controller (0.11.41).

Der Mensch vergibt Lernaufträge: **Schwerpunkte** („Konzentriere dich auf ein Physikverständnis“) und
**Sonderaufgaben** („Lerne die ersten 20 Primzahlen auswendig“). Der Controller

* legt dem Geist dazu ein Lernziel an (Quelle ``schule``) – bei Schwerpunkten je Niveau eins; ``neugier`` wählt Vorhaben
  bevorzugt in den Schwerpunkten, der KI-Erzieher unterrichtet darin,
* prüft: Ein Prüfer (Rolle des aktiven LLM) stellt erst zur Prüfung neue Fragen mit Musterlösung – der Geist kennt sie
  vorher nicht, sie liegen nur in der Controller-Tabelle ``schule_pruefung``. Der Geist antwortet ohne Nachschlagen (im
  Gespräch nur das eigene Gedächtnis). Zahlen und feste Begriffe bewertet der Controller selbst, Verständnis ein Prüfer
  gegen die Musterlösung,
* prüft eine Woche nach dem Bestehen erneut mit NEUEN Fragen: erst dann gilt ein Auftrag als **behalten**. Schwerpunkte
  steigen danach ein Niveau auf (1 = Grundlagen … 5 = Studium).

Nach jeder Prüfung bekommt der Geist eine Rückmeldung mit den richtigen Antworten. Ehrlich: Was das Sprachmodell schon
kann (die Primzahlen kennt es), besteht der Geist sofort – echtes Lernen zeigt sich bei Wissen, das nur er haben kann,
und beim Behalten im Gedächtnis.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from typing import Awaitable, Callable

from lifespace import kognition

from .store import SHARED, Store

log = logging.getLogger(__name__)

PREFIX = "schule:"
ARCHIV = "archiv:schule:"
VON = "schule"
ARTEN = {"schwerpunkt": "Schwerpunkt", "aufgabe": "Sonderaufgabe"}
AKTIV_MAX = 20
TEXT_MAX, KRITERIUM_MAX = 500, 500
FRAGEN = 5
BESTANDEN_QUOTE = 0.8
LERNZEIT_S = 6 * 3600          # erste Prüfung frühestens so lange nach dem Auftrag
NACHPRUEFEN_S = 24 * 3600      # nach einer nicht bestandenen Prüfung
WIEDERHOLEN_S = 7 * 86400      # Behaltensprüfung mit neuen Fragen
NIVEAU_MAX = 5
NIVEAUS = {1: "Grundlagen (Grundschule)", 2: "Zusammenhänge (Mittelstufe)", 3: "Anwendung (Oberstufe)",
           4: "Transfer (Studium, Anfang)", 5: "Tiefe (Studium, Fortgeschritten)"}
PRUEFUNGEN_PRO_TAG = 4
PRUEF_ABSTAND_S = 600
STUNDEN = range(7, 22)
ANTWORT_WARTEN_S = 300
FRUEHERE_FRAGEN_MAX = 40


class SchulFehler(ValueError):
    pass


def _zahl(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


ZAHL = re.compile(r"-?\d+(?:[.,]\d+)?")


def _zahlen(text: str) -> list[str]:
    return [z.replace(",", ".").lstrip("0") or "0" for z in ZAHL.findall(str(text or ""))]


def exakt_richtig(erwartet: str, antwort: str) -> bool:
    """Deterministisch: Enthält die Musterlösung Zahlen, müssen sie in der Antwort in derselben Reihenfolge vorkommen
    (Zahlenfolgen wie die Primzahlen); sonst müssen ihre Stichwörter in der Antwort stehen."""
    soll = _zahlen(erwartet)
    if soll:
        ist, i = _zahlen(antwort), 0
        for z in ist:
            if i < len(soll) and z == soll[i]:
                i += 1
        return i == len(soll)
    woerter = set(kognition.stichwoerter(erwartet, 6))
    if not woerter:
        return str(erwartet).strip().lower() in str(antwort).lower()
    return woerter <= set(kognition.stichwoerter(antwort, 80))


def fragen_aus(text: str, n: int = FRAGEN) -> list[dict]:
    d = kognition.json_aus(text, None)
    liste = d.get("fragen") if isinstance(d, dict) else d if isinstance(d, list) else None
    out = []
    for f in liste or []:
        if not isinstance(f, dict) or not isinstance(f.get("frage"), str) or not str(f.get("erwartet") or "").strip():
            continue
        out.append({"frage": f["frage"].strip()[:600], "erwartet": str(f["erwartet"]).strip()[:600],
                    "art": "exakt" if f.get("pruefung") == "exakt" else "inhalt"})
    return out[:n]


def faellig(a: dict, jetzt: float) -> bool:
    return bool(a.get("aktiv", True)) and _zahl(a.get("naechste_pruefung")) is not None and a["naechste_pruefung"] <= jetzt


def behalten(a: dict) -> bool:
    """Zählt für die Stufe „Grundschule“: in der Wiederholungsprüfung (neue Fragen, eine Woche später) bestanden."""
    return int(_zahl(a.get("behalten_niveau")) or 0) >= 1


class Schule:
    def __init__(self, store: Store, publish: Callable[[str, dict], Awaitable], llm, mensch_da: Callable[[], bool],
                 ist_pausiert: Callable[[], bool], belegt: Callable[[], bool] = lambda: False,
                 budget_frei: Callable[[], bool] = lambda: True):
        self.store, self.publish, self.llm = store, publish, llm
        self.mensch_da, self.ist_pausiert, self.belegt, self.budget_frei = mensch_da, ist_pausiert, belegt, budget_frei
        self.laeuft: str | None = None
        self.fehler = ""
        self._antwort: asyncio.Future | None = None
        self._hand: asyncio.Task | None = None

    # -- Aufträge --------------------------------------------------------------
    def _get(self, aid: str) -> dict | None:
        a = self.store.mem_get(SHARED, PREFIX + str(aid))
        return a if isinstance(a, dict) else None

    def auftraege(self, nur_aktiv: bool = False) -> list[dict]:
        out = [a for k in self.store.mem_keys(SHARED, PREFIX) if isinstance(a := self.store.mem_get(SHARED, k), dict)]
        out = [a for a in out if a.get("aktiv", True)] if nur_aktiv else out
        return sorted(out, key=lambda a: _zahl(a.get("erstellt")) or 0)

    async def _lernziel(self, a: dict) -> str:
        """Lernziel für den Geist – bei Schwerpunkten je Niveau."""
        if a["art"] == "aufgabe":
            text = (f"Lernauftrag meines Menschen: {a['text']}. Lerne es so, dass ich es später in einer Prüfung ohne "
                    "Nachschlagen weiß bzw. kann: das Wichtigste mit „merken“ im Gedächtnis ablegen und mich selbst "
                    "abfragen." + (f" Prüfkriterium: {a['kriterium']}" if a.get("kriterium") else ""))
        else:
            n = int(a.get("niveau") or 1)
            text = (f"Schwerpunkt meines Menschen: {a['text']} – Niveau {n} von {NIVEAU_MAX}: {NIVEAUS[n]}. Erarbeite "
                    "dir Verständnis auf diesem Niveau (Zusammenhänge, Anwendung, typische Fehler), lege das Wichtigste "
                    "mit „merken“ im Gedächtnis ab und prüfe dich an selbst gestellten Aufgaben."
                    + (f" Hinweis: {a['kriterium']}" if a.get("kriterium") else ""))
        key = f"ziel:{uuid.uuid4().hex[:10]}"
        self.store.mem_set(SHARED, key, {"text": text[:1000], "kategorie": "lernen", "status": "offen",
                                         "erstellt": time.time(), "quelle": "schule", "schule": a["id"],
                                         "ergebnis": None})
        await self.publish("ziel.neu", {"key": key, "text": text[:1000], "kategorie": "lernen"})
        return key

    async def anlegen(self, art: str, text: str, kriterium: str = "") -> dict:
        art, text, kriterium = str(art or ""), " ".join(str(text or "").split()), str(kriterium or "").strip()
        if art not in ARTEN:
            raise SchulFehler("art: schwerpunkt oder aufgabe")
        if not 3 <= len(text) <= TEXT_MAX:
            raise SchulFehler(f"Text fehlt oder ist länger als {TEXT_MAX} Zeichen")
        if len(self.auftraege(nur_aktiv=True)) >= AKTIV_MAX:
            raise SchulFehler(f"Höchstens {AKTIV_MAX} aktive Lernaufträge – erst einen entfernen")
        jetzt = time.time()
        a = {"id": uuid.uuid4().hex[:10], "art": art, "text": text, "kriterium": kriterium[:KRITERIUM_MAX],
             "erstellt": jetzt, "aktiv": True, "status": "lernt", "niveau": 1, "behalten_niveau": 0,
             "naechste_pruefung": jetzt + LERNZEIT_S, "naechste_art": "erst", "pruefungen": []}
        a["ziele"] = [await self._lernziel(a)]
        self.store.mem_set(SHARED, PREFIX + a["id"], a)
        await self.publish("schule.auftrag", {"id": a["id"], "art": art, "text": text})
        return a

    async def aendern(self, aid: str, text=None, kriterium=None, aktiv=None) -> dict:
        a = self._get(aid)
        if not a:
            raise SchulFehler("Lernauftrag nicht gefunden")
        neu_lernen = False
        if text is not None and " ".join(str(text).split()) != a["text"]:
            text = " ".join(str(text).split())
            if not 3 <= len(text) <= TEXT_MAX:
                raise SchulFehler(f"Text fehlt oder ist länger als {TEXT_MAX} Zeichen")
            a.update(text=text, status="lernt", niveau=1, behalten_niveau=0, naechste_art="erst",
                     naechste_pruefung=time.time() + LERNZEIT_S)      # neuer Stoff: von vorn
            neu_lernen = True
        if kriterium is not None:
            a["kriterium"] = str(kriterium).strip()[:KRITERIUM_MAX]
        if aktiv is not None:
            if aktiv and not a.get("aktiv", True) and len(self.auftraege(nur_aktiv=True)) >= AKTIV_MAX:
                raise SchulFehler(f"Höchstens {AKTIV_MAX} aktive Lernaufträge")
            a["aktiv"] = bool(aktiv)
            if aktiv and _zahl(a.get("naechste_pruefung")) is not None:
                a["naechste_pruefung"] = max(a["naechste_pruefung"], time.time() + 600)
        if neu_lernen:
            a["ziele"] = (list(a.get("ziele") or []) + [await self._lernziel(a)])[-20:]
        self.store.mem_set(SHARED, PREFIX + a["id"], a)
        return a

    def entfernen(self, aid: str) -> bool:
        """Archivieren, nie löschen."""
        a = self._get(aid)
        if not a:
            return False
        self.store.mem_set(SHARED, ARCHIV + a["id"], {**a, "aktiv": False, "archiviert": time.time()})
        self.store.mem_delete(SHARED, PREFIX + a["id"])
        return True

    # -- Prüfung ---------------------------------------------------------------
    def heute(self, jetzt: float | None = None) -> int:
        tag = time.strftime("%Y-%m-%d", time.localtime(jetzt or time.time()))
        return sum(time.strftime("%Y-%m-%d", time.localtime(_zahl(p.get("zeit")) or 0)) == tag
                   for a in self.auftraege() for p in a.get("pruefungen") or [] if isinstance(p, dict))

    def grund_gegen_pruefung(self, jetzt: float | None = None, von_hand: bool = False) -> str | None:
        jetzt = jetzt or time.time()
        if self.laeuft:
            return "Es läuft schon eine Prüfung"
        if self.belegt():
            return "Der Erzieher unterrichtet gerade"
        if self.ist_pausiert():
            return "System pausiert"
        if not getattr(getattr(self.llm, "cfg", None), "aktiv", True):
            return "LLM ist abgeschaltet"
        if not von_hand:
            if self.mensch_da():
                return "Mensch ist da – er hat Vorrang"
            if time.localtime(jetzt).tm_hour not in STUNDEN:
                return "Nachtruhe"
            if self.heute(jetzt) >= PRUEFUNGEN_PRO_TAG:
                return "Tagesgrenze der Prüfungen erreicht"
        if not self.budget_frei():
            return "LLM-Kontingent dieser Stunde zur Hälfte verbraucht"
        return None

    async def _llm(self, prompt: str) -> str:
        for _ in range(2):                       # denkende Modelle: leere Antwort bei Längenabbruch einmal wiederholen
            r = await self.llm.chat([{"role": "user", "content": prompt}], max_tokens=8000)
            text = str(r.get("content") or "")
            if text.strip() or r.get("stop_reason") != "length":
                return text
        return ""

    def fruehere_fragen(self, aid: str) -> list[str]:
        return [z["frage"] for z in self.store.schule_pruefungen(aid)][-FRUEHERE_FRAGEN_MAX:]

    async def fragen_stellen(self, a: dict) -> list[dict]:
        if a["art"] == "aufgabe":
            art = ("Sonderaufgabe – prüfe genau, ob das Verlangte gewusst bzw. gekonnt wird (bei Auswendiggelerntem auch "
                   "einzelne Teile abfragen, z. B. „die 7. …“, und einmal das Ganze).")
        else:
            n = int(a.get("niveau") or 1)
            art = (f"Schwerpunkt, Niveau {n} von {NIVEAU_MAX}: {NIVEAUS[n]}. Stelle Verständnisaufgaben – Anwendung, "
                   "Abschätzung, Erklären eines Effekts, Fehler in einer Behauptung finden – keine bloßen Definitionen.")
        frueher = self.fruehere_fragen(a["id"])
        text = await self._llm(
            "Du bist Prüfer für einen künstlichen Geist, der etwas gelernt haben soll.\n"
            f"Lernauftrag seines Menschen: {a['text']}\n"
            + (f"Prüfkriterium bzw. Hinweis des Menschen: {a['kriterium']}\n" if a.get("kriterium") else "")
            + f"Art: {art}\n"
            + ("Diese Fragen wurden schon gestellt – stelle ANDERE:\n" + "\n".join(f"- {f}" for f in frueher) + "\n"
               if frueher else "")
            + f"\nStelle {FRAGEN} Fragen. Jede ist für sich verständlich und hat eine eindeutig prüfbare Antwort. "
            "pruefung = \"exakt\", wenn die Antwort feste Zahlen oder Begriffe enthalten muss (dann steht in erwartet NUR "
            "das, was vorkommen muss, z. B. \"2, 3, 5, 7\" oder \"Newton\"), sonst \"inhalt\" (erwartet = knappe "
            "Musterlösung, ein Prüfer vergleicht sinngemäß).\n"
            'Antworte nur mit JSON: {"fragen": [{"frage": "…", "erwartet": "…", "pruefung": "exakt"|"inhalt"}]}')
        fragen = fragen_aus(text)
        if len(fragen) < 2:
            raise SchulFehler("Der Prüfer hat keine brauchbaren Fragen gestellt")
        return fragen

    async def inhalt_bewerten(self, a: dict, offen: list[dict]) -> dict[int, tuple[bool, str]]:
        """Verständnisantworten gegen die Musterlösung – in einem Aufruf. Unbrauchbare Antwort → Fehler (Prüfung zählt
        dann nicht: ein LLM-Ausfall ist kein Nichtwissen)."""
        if not offen:
            return {}
        text = await self._llm(
            f"Du bewertest Prüfungsantworten eines künstlichen Geistes zum Lernauftrag „{a['text']}“.\n\n"
            + "\n\n".join(f"Nr. {f['nr']}\nFrage: {f['frage']}\nMusterlösung: {f['erwartet']}\nAntwort: {f['antwort'][:1500]}"
                          for f in offen)
            + "\n\nrichtig = die Antwort trifft den Kern der Musterlösung sinngemäß und enthält keinen wesentlichen Fehler "
            "(andere Worte und zusätzliche richtige Details sind in Ordnung; Ausweichen oder „weiß ich nicht“ ist falsch).\n"
            'Antworte nur mit JSON: {"urteile": [{"nr": 1, "richtig": true|false, "grund": "ein Satz"}]}')
        d = kognition.json_aus(text, None)
        urteile = d.get("urteile") if isinstance(d, dict) else None
        out = {}
        for u in urteile or []:
            if isinstance(u, dict) and isinstance(u.get("richtig"), bool):
                try:
                    out[int(u.get("nr"))] = (u["richtig"], str(u.get("grund") or "")[:300])
                except (TypeError, ValueError):
                    continue
        if not all(f["nr"] in out for f in offen):
            raise SchulFehler("Der Prüfer hat nicht alle Antworten bewertet")
        return out

    def antwort_empfangen(self, event: dict):
        d = event.get("data") if isinstance(event.get("data"), dict) else {}
        if self._antwort and not self._antwort.done() and d.get("an") == VON:
            self._antwort.set_result(str(d.get("text") or ""))

    async def _fragen(self, text: str, daten: dict, warten_s: float) -> str | None:
        loop = asyncio.get_running_loop()
        self._antwort = loop.create_future()
        await self.publish("dialog.eingabe", {"von": VON, "text": text, **daten})
        try:
            return await asyncio.wait_for(self._antwort, warten_s)
        except asyncio.TimeoutError:
            return None
        finally:
            self._antwort = None

    async def pruefen(self, aid: str, von_hand: bool = False, warten_s: float = ANTWORT_WARTEN_S) -> dict:
        if (grund := self.grund_gegen_pruefung(von_hand=von_hand)):
            raise SchulFehler(grund)
        a = self._get(aid)
        if not a:
            raise SchulFehler("Lernauftrag nicht gefunden")
        pid = uuid.uuid4().hex[:10]
        self.laeuft = pid
        try:
            art = a.get("naechste_art") if a.get("naechste_art") in ("erst", "wiederholung") else "erst"
            fragen = await self.fragen_stellen(a)
            for i, f in enumerate(fragen, 1):
                antwort = await self._fragen(
                    f"Prüfung zu deinem Lernauftrag „{a['text'][:160]}“ – Frage {i} von {len(fragen)}:\n{f['frage']}\n\n"
                    "Antworte aus deinem Gedächtnis und Verständnis, ohne nachzuschlagen. Wenn du es nicht weißt, sag es.",
                    {"pruefung": {"auftrag": a["id"], "nr": i, "von": len(fragen)}}, warten_s)
                if antwort is None:
                    raise SchulFehler("Der Geist hat nicht geantwortet – Prüfung zählt nicht")
                f.update(nr=i, antwort=antwort)
            for f in fragen:
                if f["art"] == "exakt":
                    f["richtig"], f["grund"] = exakt_richtig(f["erwartet"], f["antwort"]), "vom Controller verglichen"
            urteile = await self.inhalt_bewerten(a, [f for f in fragen if f["art"] == "inhalt"])
            for f in fragen:
                if f["art"] == "inhalt":
                    f["richtig"], f["grund"] = urteile[f["nr"]]
            richtig = sum(f["richtig"] for f in fragen)
            quote = richtig / len(fragen)
            bestanden = quote >= BESTANDEN_QUOTE
            jetzt = time.time()
            for f in fragen:
                self.store.schule_pruefung_add(a["id"], pid, f, art)
            a = self._get(aid) or a                  # könnte währenddessen geändert worden sein
            niveau = int(a.get("niveau") or 1)
            p = {"id": pid, "zeit": jetzt, "art": art, "richtig": richtig, "von": len(fragen), "quote": round(quote, 2),
                 "bestanden": bestanden, "niveau": niveau if a["art"] == "schwerpunkt" else None, "von_hand": von_hand}
            a["pruefungen"] = ([x for x in a.get("pruefungen") or [] if isinstance(x, dict)] + [p])[-50:]
            neues_niveau = False
            if bestanden and art == "erst":
                a.update(status="bestanden", naechste_art="wiederholung", naechste_pruefung=jetzt + WIEDERHOLEN_S)
            elif bestanden:                           # Wiederholung bestanden: behalten
                a["behalten_niveau"] = max(int(a.get("behalten_niveau") or 0), niveau)
                a["status"] = "behalten"
                if a["art"] == "schwerpunkt" and niveau < NIVEAU_MAX:
                    a.update(niveau=niveau + 1, naechste_art="erst", naechste_pruefung=jetzt + LERNZEIT_S)
                    neues_niveau = True
                else:
                    a.update(naechste_art=None, naechste_pruefung=None)
            else:
                a.update(status="vergessen" if art == "wiederholung" else "lernt", naechste_art="erst",
                         naechste_pruefung=jetzt + NACHPRUEFEN_S)
            falsch = [f for f in fragen if not f["richtig"]]
            ergebnis = (f"{richtig} von {len(fragen)} richtig – "
                        + ("bestanden" if bestanden else f"nicht bestanden (nötig: {BESTANDEN_QUOTE:.0%})")
                        + (" (Wiederholungsprüfung)" if art == "wiederholung" else ""))
            a["rueckmeldung"] = ergebnis
            if neues_niveau:
                a["ziele"] = (list(a.get("ziele") or []) + [await self._lernziel(a)])[-20:]
            self.store.mem_set(SHARED, PREFIX + a["id"], a)
            text = (f"Ergebnis deiner Prüfung zu „{a['text'][:160]}“: {ergebnis}."
                    + ("".join(f"\n- Frage {f['nr']}: {f['frage'][:200]} → richtig wäre: {f['erwartet'][:300]}"
                               for f in falsch) if falsch else "")
                    + ("\nMerk dir die richtigen Antworten – in einer Woche frage ich dich mit neuen Fragen noch einmal."
                       if bestanden and art == "erst" else
                       f"\nDu hast es behalten. Weiter mit Niveau {a['niveau']}: {NIVEAUS[a['niveau']]}." if neues_niveau
                       else "\nDu hast es behalten." if bestanden else
                       "\nMerk dir die richtigen Antworten – morgen prüfe ich dich mit neuen Fragen noch einmal."))
            await self._fragen(text, {"pruefung_ergebnis": {"auftrag": a["id"], "bestanden": bestanden}}, 60)
            await self.publish("schule.pruefung", {"auftrag": a["id"], "art": art, "richtig": richtig,
                                                   "von": len(fragen), "bestanden": bestanden})
            self.fehler = ""
            log.info("Schulprüfung %s (%s): %s", a["id"], art, ergebnis)
            return p
        except SchulFehler as exc:
            self.fehler = str(exc)
            raise
        finally:
            self.laeuft = None

    def von_hand(self, aid: str) -> asyncio.Task:
        async def lauf():
            try:
                await self.pruefen(aid, von_hand=True)
            except SchulFehler as exc:
                self.fehler = str(exc)[:300]
            except Exception as exc:  # noqa: BLE001
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
        self._hand = asyncio.create_task(lauf(), name="schule-hand")
        return self._hand

    def status(self) -> dict:
        return {"laeuft": self.laeuft, "heute": self.heute(), "pro_tag": PRUEFUNGEN_PRO_TAG,
                "warum_nicht": self.grund_gegen_pruefung(), "fehler": self.fehler}

    def anzeige(self) -> dict:
        auftraege = []
        for a in reversed(self.auftraege()):
            zeilen = self.store.schule_pruefungen(a["id"])
            auftraege.append({**a, "fragen": zeilen[-60:]})
        return {"status": self.status(), "auftraege": auftraege, "niveaus": NIVEAUS, "arten": ARTEN}

    async def schleife(self):
        while True:
            try:
                jetzt = time.time()
                if not self.grund_gegen_pruefung(jetzt):
                    a = next((a for a in self.auftraege(nur_aktiv=True) if faellig(a, jetzt)), None)
                    if a:
                        try:
                            await self.pruefen(a["id"])
                        except Exception as exc:  # noqa: BLE001 – auch LLM-Ausfall: in einer Stunde wieder
                            log.warning("Schulprüfung %s: %s", a.get("id"), exc)
                            a = self._get(a["id"])
                            if a:                     # nicht sofort wieder versuchen
                                a["naechste_pruefung"] = time.time() + 3600
                                self.store.mem_set(SHARED, PREFIX + a["id"], a)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("Schule: %s", self.fehler)
            await asyncio.sleep(PRUEF_ABSTAND_S)


def kurz(a: dict) -> str:
    """Eine Zeile für Prompts (Erzieher, neugier)."""
    stand = {"lernt": "lernt", "bestanden": "bestanden, Wiederholung steht aus", "behalten": "behalten",
             "vergessen": "in der Wiederholung vergessen"}.get(str(a.get("status")), str(a.get("status")))
    niveau = f", Niveau {a.get('niveau')} von {NIVEAU_MAX}" if a.get("art") == "schwerpunkt" else ""
    return f"{ARTEN.get(a.get('art'), '?')}: {a.get('text')} ({stand}{niveau})"

