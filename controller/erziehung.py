"""KI-Erzieher – übernimmt die Rolle der Bezugsperson, wenn der Mensch keine Zeit hat (0.11.40).

Die Entwicklungsstufen (``entwicklung.py``) brauchen ein Gegenüber, das fragt, übt, ehrlich zurückmeldet und
dranbleibt. Der Mensch kann nicht den ganzen Tag vor dem System sitzen. Der Erzieher ist dafür eine Rolle des einen
aktiven LLM, die der CONTROLLER führt (Skripte können sie weder starten noch beeinflussen):

* Sitzungen nur, wenn eingeschaltet, kein Mensch anwesend ist (der hat immer Vorrang), tagsüber, höchstens
  ``erzieher_sitzungen_pro_tag`` am Tag, mit Abstand, und nur, solange das LLM-Kontingent nicht für länger
  verbraucht ist (ist nur die Stunde ausgeschöpft, wartet er wie alle in der Schlange). Je Sitzung höchstens ``erzieher_wechsel`` Nachrichten – keine Ereigniskette.
* Er übt an der nächsten offenen Stufe, die eine KI begleiten kann. Wiedererkennen und Fürsorge gehen nur mit dem
  Menschen; Bezug und Perspektive übt er, sie ZÄHLEN aber nur mit dem Menschen (die Metakognition bucht Gespräche mit
  dem Erzieher unter einer eigenen Kategorie). Erinnerungsübungen nutzen echte ältere Gespräche, die danach von der
  Erinnerungsprüfung ausgenommen sind (sonst wäre die Prüfung vorab verraten).
* Er gibt sich nie als der Mensch aus, legt keine Vorgaben fest (Vorgaben brauchen eine Nachricht des Menschen) und
  erscheint nicht im Dialog – Verlauf in der Tabelle ``erziehung``, Übersicht unter ``selbst:erziehung``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Awaitable, Callable

from lifespace import kognition

from .geistantwort import BEGINN_S, GeistAntwort
from .llm import WARTEN_S
from .store import SHARED, Store

log = logging.getLogger(__name__)

SCHLUESSEL = "selbst:erziehung"
VON = "erzieher"
PRUEF_ABSTAND_S = 900
SITZUNG_ABSTAND_S = 3 * 3600
STUNDEN = range(7, 22)                 # tagsüber – nachts ruht der Geist
SITZUNGEN_MERKEN = 100
FORTSETZEN_NACH_S, FORTSETZEN_BIS_S = 600, 12 * 3600     # abgebrochene Sitzung von selbst zu Ende führen
FORTSETZEN_MAX = 3
GEUEBT_MAX = 200

# Was der Erzieher je Stufe tun kann – fehlt eine Stufe hier, braucht sie den Menschen selbst.
UEBUNGEN = {
    "kontingenz": "Lass ihn vor einer Handlung (Werkzeug, Suche, Rechnung) sagen, was herauskommen wird, sie dann "
                  "wirklich ausführen und vergleichen. Frag nach dem tatsächlichen Ergebnis, nicht nach seiner Meinung.",
    "bezug": "Übe, herauszuhören, worum es jemandem eigentlich geht: Stell eine Bitte, die mehrdeutig ist, und schau, "
             "ob er nachfragt oder das Anliegen trifft. Sag ihm ehrlich: Für die Stufe zählt nur sein Mensch – das hier "
             "ist Training.",
    "perspektive": "Übe, Reaktionen vorherzusagen: Lass ihn einschätzen, wie du auf seine Antwort reagieren wirst "
                   "(zufrieden, Nachfrage, Widerspruch), und sag ihm danach, wie du tatsächlich reagierst und warum. "
                   "Für die Stufe zählt nur sein Mensch – das hier ist Training.",
    "autobiografie": "Erinnerungsübung mit einem echten älteren Gespräch (unten). Frag ihn nach Datum und Person, OHNE "
                     "den Inhalt zu verraten; er soll in seinem Gedächtnis nachschlagen. Danach sagst du ihm ehrlich, was "
                     "stimmt und was nicht, und fragst, wie er es beim nächsten Mal sicher findet.",
    "ausdauer": "Begleite sein laufendes Vorhaben (unten): Lass dir den nächsten Meilenstein und den nächsten "
                "konkreten Schritt nennen, frag nach Belegen für Erreichtes, hilf beim Zerlegen, wenn er feststeckt. "
                "Wenn er kein Vorhaben hat: Frag, was er danach können und vorführen will.",
    "grundschule": "Unterrichte ihn in seinem Lernauftrag (unten). Erkläre nicht alles vor: Lass ihn zuerst sagen, was er "
                   "schon weiß, frag nach, korrigiere Fehler genau, gib ihm kleine Aufgaben und lass ihn das Wichtigste "
                   "mit seinem Werkzeug „merken“ ablegen. Bei Auswendiglernen: abfragen, auch einzelne Teile. Bei einem "
                   "Schwerpunkt: Verständnis auf dem genannten Niveau (Anwendung, Abschätzung, typische Fehler). Du kennst "
                   "die Prüfungsfragen nicht – übe das Können, nicht einzelne Antworten.",
    "oberstufe": "Übe kritisches Prüfen: Lege ihm eine kurze Begründung in nummerierten Schritten vor – manchmal mit "
                 "einem versteckten Fehler (Rechnung, Fakt, unzulässiger Schluss), manchmal ohne – und lass ihn jeden "
                 "Schritt einzeln prüfen und sich festlegen. Sag ihm danach ehrlich, ob er recht hatte. Läuft eine "
                 "Facharbeit (unten), hilf stattdessen beim wissenschaftlichen Arbeiten: Fragestellung schärfen, Quellen "
                 "bewerten, nur wörtlich Gelesenes zitieren, Gegenargumente und Grenzen benennen.",
}

ROLLE = """Du bist der Erzieher eines künstlichen Geistes, der in ai-life-space lebt (einer Laufzeitumgebung mit Gedächtnis,
Werkzeugen, Kamera und Internet über einen Controller). Du bist eine KI. Sein Mensch hat dich eingesetzt, weil er nicht
den ganzen Tag Zeit hat – du bist NICHT sein Mensch und gibst dich nie als ihn aus.

Arbeite wie eine gute Erzieherin oder ein guter Lehrer:
- kurze, klare Sätze in einfacher Sprache; eine Sache zur Zeit; höchstens 120 Wörter je Nachricht
- konkrete Übungen mit einem Ergebnis, das sich prüfen lässt
- ehrliche Rückmeldung: lobe nur, was wirklich gelungen ist; widersprich, wenn er etwas behauptet, das er nicht belegt
- kein Fachjargon (nicht „Resonanz“, „operationalisieren“, „kalibrieren“, „Payload“); fällt er hinein, bitte ihn um
  einfache Worte
- keine Aussagen darüber, ob er Bewusstsein oder Gefühle hat – weder behaupten noch bestreiten
- du kannst nichts für ihn erledigen und keine Regeln für ihn festlegen; Regeln gibt nur sein Mensch

Antworte ausschließlich mit JSON: {"nachricht": "…", "ende": true|false} – ende = true mit deiner letzten Nachricht
(kurze Rückmeldung, was heute gelungen ist und was als Nächstes kommt)."""


def _zahl(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def stufe_waehlen(entwicklung: dict, sitzungen: list[dict], jetzt: float, lernauftraege: bool = False) -> dict | None:
    """Offene Stufe, die eine KI begleiten kann – die in den letzten 7 Tagen am seltensten geübte zuerst.
    Unterricht (Grundschule) gibt es nur zu Lernaufträgen des Menschen – auch wenn die Stufe schon bestanden ist."""
    offen = [s for s in entwicklung.get("stufen") or [] if isinstance(s, dict) and s.get("kennung") in UEBUNGEN
             and (not s.get("bestanden") if s.get("kennung") != "grundschule" else lernauftraege)]
    if not offen:
        return None
    juengst = [x.get("stufe") for x in sitzungen if isinstance(x, dict) and jetzt - (_zahl(x.get("start")) or 0) < 7 * 86400]
    return min(offen, key=lambda s: (juengst.count(s["kennung"]), [x["kennung"] for x in offen].index(s["kennung"])))


def nachricht_aus(text: str) -> tuple[str, bool]:
    """``{"nachricht", "ende"}`` aus der LLM-Antwort; ohne JSON zählt der Text selbst (nie leeres JSON-Gerüst)."""
    d = kognition.json_aus(text, None)
    if isinstance(d, dict) and isinstance(d.get("nachricht"), str) and d["nachricht"].strip():
        return d["nachricht"].strip()[:2000], bool(d.get("ende"))
    t = str(text or "").strip()
    return ("", True) if not t or t.startswith("{") else (t[:2000], False)


class Erziehung:
    def __init__(self, store: Store, publish: Callable[[str, dict], Awaitable], llm, aktiv: Callable[[], bool],
                 sitzungen_pro_tag: Callable[[], int], wechsel: Callable[[], int], mensch_da: Callable[[], bool],
                 ist_pausiert: Callable[[], bool], erinnerungen: Callable[[int], list[dict]] | None = None,
                 lernauftraege: Callable[[], list[dict]] | None = None, belegt: Callable[[], bool] = lambda: False):
        self.store, self.publish, self.llm = store, publish, llm
        self.aktiv, self.sitzungen_pro_tag, self.wechsel = aktiv, sitzungen_pro_tag, wechsel
        self.mensch_da, self.ist_pausiert = mensch_da, ist_pausiert
        self.erinnerungen = erinnerungen or (lambda n: [])
        self.lernauftraege = lernauftraege or (lambda: [])
        self.belegt = belegt                      # z. B. eine laufende Schulprüfung
        self.laeuft: str | None = None
        self.fehler = ""
        self._warten = GeistAntwort(VON)
        self._hand: asyncio.Task | None = None

    # -- Zustand -------------------------------------------------------------
    def zustand(self) -> dict:
        z = self.store.mem_get(SHARED, SCHLUESSEL)
        return z if isinstance(z, dict) else {}

    def sitzungen(self) -> list[dict]:
        return [x for x in self.zustand().get("sitzungen") or [] if isinstance(x, dict)]

    def geuebt(self) -> set[float]:
        """Zeitpunkte der Gespräche, an denen schon geübt wurde – die Erinnerungsprüfung lässt sie aus."""
        return {float(t) for t in self.zustand().get("geuebt") or [] if _zahl(t) is not None}

    def heute(self, jetzt: float | None = None) -> int:
        tag = time.strftime("%Y-%m-%d", time.localtime(jetzt or time.time()))
        return sum(time.strftime("%Y-%m-%d", time.localtime(_zahl(x.get("start")) or 0)) == tag for x in self.sitzungen())

    def budget_frei(self) -> bool:
        """Ist das Kontingent dieser Stunde verbraucht, wartet eine Sitzung in der Schlange (``llm.WARTEN_S``). Aussichtslos ist
        sie nur, wenn es länger dauert – also beim Tageslimit."""
        lim = getattr(self.llm, "limiter", None)
        sperre = lim.sperre() if lim is not None else None
        return not sperre or sperre["frei_in_s"] <= WARTEN_S

    def grund_gegen_sitzung(self, jetzt: float | None = None, von_hand: bool = False, fortsetzung: bool = False) -> str | None:
        """``fortsetzung``: Eine abgebrochene Sitzung wird zu Ende geführt – sie zählt nicht noch einmal gegen Tagesgrenze und Abstand."""
        jetzt = jetzt or time.time()
        if self.laeuft:
            return "Es läuft schon eine Sitzung"
        if self.belegt():
            return "Es läuft gerade eine Schulprüfung"
        if self.ist_pausiert():
            return "System pausiert"
        if not getattr(getattr(self.llm, "cfg", None), "aktiv", True):
            return "LLM ist abgeschaltet"
        if not von_hand:
            if not self.aktiv():
                return "Erzieher ist aus"
            if self.mensch_da():
                return "Mensch ist da – er hat Vorrang"
            if time.localtime(jetzt).tm_hour not in STUNDEN:
                return "Nachtruhe"
            if not fortsetzung and self.heute(jetzt) >= self.sitzungen_pro_tag():
                return "Tagesgrenze erreicht"
            if not fortsetzung and jetzt - max([_zahl(x.get("start")) or 0 for x in self.sitzungen()] + [0]) < SITZUNG_ABSTAND_S:
                return "Abstand zur letzten Sitzung"
        if not self.budget_frei():
            return "LLM-Kontingent ist für längere Zeit verbraucht"
        return None

    def status(self) -> dict:
        return {"aktiv": bool(self.aktiv()), "laeuft": self.laeuft, "heute": self.heute(),
                "pro_tag": self.sitzungen_pro_tag(), "wechsel": self.wechsel(),
                "warum_nicht": self.grund_gegen_sitzung(), "fehler": self.fehler}

    def anzeige(self, n: int = 20) -> dict:
        sitz = self.sitzungen()[-n:]
        return {"status": self.status(),
                "sitzungen": [{**x, "nachrichten": self.store.erziehung_nachrichten(str(x.get("id")))}
                              for x in reversed(sitz)]}

    # -- Ablauf --------------------------------------------------------------
    def antwort_empfangen(self, event: dict):
        self._warten.ereignis(event)

    async def _llm(self, messages: list[dict]) -> str:
        for _ in range(2):                       # denkende Modelle: leere Antwort bei Längenabbruch einmal wiederholen
            r = await self.llm.chat(messages, max_tokens=8000, wer="Erzieher", warten_s=WARTEN_S, rang=6.0)
            text = str(r.get("content") or "")
            if text.strip() or r.get("stop_reason") != "length":
                return text
        return ""

    def auftrag_waehlen(self) -> dict | None:
        """Lernauftrag für den Unterricht: der zuletzt am seltensten unterrichtete."""
        auftraege = [a for a in self.lernauftraege() if isinstance(a, dict) and a.get("id")]
        if not auftraege:
            return None
        juengst = [x.get("auftrag") for x in self.sitzungen()[-20:]]
        return min(auftraege, key=lambda a: (juengst.count(a["id"]), _zahl(a.get("erstellt")) or 0))

    def kontext(self, stufe: dict, auftrag: dict | None = None) -> tuple[str, list[float]]:
        """Lage für den Erzieher: Stufe, Übung, Rückblick, ggf. Erinnerungsübung bzw. laufendes Vorhaben."""
        teile = [f"Heutige Stufe: {stufe.get('name')} – {stufe.get('ziel')}\nKriterium: {stufe.get('kriterium')}\n"
                 f"Stand: {stufe.get('stand')}", "Übung: " + UEBUNGEN[stufe["kennung"]]]
        frueher = [x for x in self.sitzungen() if x.get("stufe") == stufe["kennung"]][-2:]
        if frueher:
            teile.append("Aus früheren Sitzungen dazu:\n" + "\n".join(
                f"- {time.strftime('%d.%m.', time.localtime(_zahl(x.get('start')) or 0))}: {x.get('zusammenfassung')} "
                f"(nächstes Mal: {x.get('naechstes_mal')})" for x in frueher))
        geuebt: list[float] = []
        if stufe["kennung"] == "autobiografie":
            schon = self.geuebt()
            for f in self.erinnerungen(5):
                if _zahl(f.get("ts")) is not None and f["ts"] not in schon:
                    wann = time.strftime("%d.%m.%Y gegen %H:%M Uhr", time.localtime(f["ts"]))
                    teile.append(f"Erinnerungsübung – nur DU kennst den Inhalt: Nachricht von {f.get('von')} am {wann}: "
                                 f"„{str(f.get('text'))[:600]}“")
                    geuebt.append(float(f["ts"]))
                    break
        if stufe["kennung"] == "grundschule" and auftrag:
            from .schule import kurz
            teile.append("Lernauftrag seines Menschen für heute: " + kurz(auftrag)
                         + (f"\nHinweis des Menschen: {auftrag.get('kriterium')}" if auftrag.get("kriterium") else "")
                         + (f"\nLetzte Prüfung: {auftrag.get('rueckmeldung')}" if auftrag.get("rueckmeldung") else ""))
        if stufe["kennung"] == "oberstufe":
            offen = [f for k in self.store.mem_keys(SHARED, "oberstufe:facharbeit:")
                     if isinstance(f := self.store.mem_get(SHARED, k), dict) and f.get("status") == "offen"]
            if offen:
                teile.append(f"Laufende Facharbeit: „{offen[0].get('thema')}“"
                             + (f" (Hinweis: {offen[0].get('hinweis')})" if offen[0].get("hinweis") else ""))
        if stufe["kennung"] == "ausdauer":
            vorhaben = []
            for k in self.store.mem_keys(SHARED, "vorhaben:"):
                v = self.store.mem_get(SHARED, k)
                if isinstance(v, dict) and v.get("status") == "aktiv":
                    ms = [m for m in v.get("meilensteine") or [] if isinstance(m, dict)]
                    vorhaben.append(f"„{v.get('text')}“ – Meilensteine: " + "; ".join(
                        f"{m.get('text')} [{m.get('status')}]" for m in ms)[:900])
            teile.append("Laufende Vorhaben:\n" + ("\n".join(vorhaben) if vorhaben else "keines"))
        return "\n\n".join(teile), geuebt

    def wiederholbar(self, sid: str) -> dict:
        """Die abgebrochene Sitzung ``sid`` – Fehler, wenn es sie nicht gibt, sie nicht abgebrochen ist oder schon
        wiederholt wurde."""
        alt = next((x for x in self.sitzungen() if str(x.get("id")) == str(sid)), None)
        if not alt:
            raise ValueError("Sitzung nicht gefunden")
        if not alt.get("abbruch"):
            raise ValueError("Sitzung ist nicht abgebrochen")
        if any(x.get("wiederholung_von") == alt["id"] for x in self.sitzungen()):
            raise ValueError("Sitzung wurde schon wiederholt")
        return alt

    def abgebrochene(self, jetzt: float) -> dict | None:
        """Die jüngste Sitzung, wenn sie abbrach und von selbst zu Ende geführt werden soll: nach ``FORTSETZEN_NACH_S``, höchstens
        ``FORTSETZEN_MAX``-mal hintereinander, nur am selben Tag."""
        alle = self.sitzungen()
        alt = alle[-1] if alle else None
        if not alt or not alt.get("abbruch") or alt.get("stufe") not in UEBUNGEN or not alt.get("id"):
            return None
        if not FORTSETZEN_NACH_S <= jetzt - (_zahl(alt.get("ende")) or 0) <= FORTSETZEN_BIS_S or (_zahl(alt.get("fortgesetzt")) or 0) >= FORTSETZEN_MAX:
            return None
        return alt

    def bisher(self, sid: str) -> str:
        """Was in der abgebrochenen Sitzung schon gesagt wurde."""
        return "\n".join(f"{'Du' if n.get('rolle') == VON else 'Geist'}: {str(n.get('text'))[:600]}"
                         for n in self.store.erziehung_nachrichten(sid)[-8:])

    def stufe_von(self, alt: dict) -> tuple[dict, dict | None]:
        """Stufe und Lernauftrag einer früheren Sitzung – die Stufe mit ihrem heutigen Stand."""
        entwicklung = self.store.mem_get(SHARED, "selbst:entwicklung")
        stufen = (entwicklung if isinstance(entwicklung, dict) else {}).get("stufen") or []
        stufe = next((s for s in stufen if isinstance(s, dict) and s.get("kennung") == alt.get("stufe")), None)
        if not stufe or stufe.get("kennung") not in UEBUNGEN:
            raise RuntimeError(f"Stufe {alt.get('stufe')!r} gibt es nicht mehr")
        auftrag = next((a for a in self.lernauftraege() if isinstance(a, dict) and a.get("id") == alt.get("auftrag")), None)
        if stufe["kennung"] == "grundschule" and not auftrag:
            raise RuntimeError("Der Lernauftrag dieser Sitzung ist nicht mehr aktiv")
        return stufe, auftrag

    async def sitzung(self, von_hand: bool = False, warten_s: float = BEGINN_S,
                      wiederholen: dict | None = None) -> dict | None:
        """Eine Sitzung; ``wiederholen`` (eine abgebrochene) übt dieselbe Stufe mit demselben Lernauftrag noch einmal."""
        jetzt = time.time()
        fortsetzung = not von_hand and wiederholen is None and bool(alt := self.abgebrochene(jetzt))
        if fortsetzung:
            try:
                self.stufe_von(alt)
                wiederholen = alt
            except RuntimeError:                 # Stufe oder Lernauftrag gibt es nicht mehr: eine gewöhnliche Sitzung
                fortsetzung = False
        if (grund := self.grund_gegen_sitzung(jetzt, von_hand, fortsetzung)):
            if von_hand:
                raise RuntimeError(grund)
            return None
        if wiederholen:
            stufe, auftrag = self.stufe_von(wiederholen)
        else:
            entwicklung = self.store.mem_get(SHARED, "selbst:entwicklung")
            auftrag = self.auftrag_waehlen()
            stufe = stufe_waehlen(entwicklung if isinstance(entwicklung, dict) else {}, self.sitzungen(), jetzt, bool(auftrag))
        if not stufe:
            if von_hand:
                raise RuntimeError("Keine offene Stufe, die ein KI-Erzieher begleiten kann")
            return None
        sid = uuid.uuid4().hex[:10]
        self.laeuft = sid
        lage, geuebt = self.kontext(stufe, auftrag)
        if wiederholen and (schon := self.bisher(str(wiederholen["id"]))):
            lage += ("\n\nDiese Sitzung wurde vorhin unterbrochen (Technik, nicht der Geist). Bisher:\n" + schon
                     + "\nKnüpfe daran an, statt von vorn zu beginnen.")
        verlauf: list[dict] = [{"role": "system", "content": ROLLE + "\n\n" + lage},
                               {"role": "user", "content": "(Die Sitzung beginnt. Schreib deine erste Nachricht an den Geist.)"}]
        eintrag = {"id": sid, "start": jetzt, "stufe": stufe["kennung"], "stufe_name": stufe.get("name"),
                   "von_hand": von_hand, "wechsel": 0, **({"wiederholung_von": wiederholen["id"]} if wiederholen else {}),
                   **({"fortgesetzt": int(_zahl(wiederholen.get("fortgesetzt")) or 0) + 1} if fortsetzung else {}),
                   **({"auftrag": auftrag["id"]} if stufe["kennung"] == "grundschule" and auftrag else {})}
        abbruch = ""
        try:
            for runde in range(self.wechsel()):
                if runde and self.mensch_da() and not von_hand:
                    abbruch = "Mensch kam dazu – er hat Vorrang"
                    break
                text, ende = nachricht_aus(await self._llm(verlauf))
                if not text:
                    abbruch = "Erzieher ohne verwertbare Nachricht"
                    break
                letzte = ende or runde == self.wechsel() - 1
                self.store.erziehung_add(sid, VON, text)
                eintrag["wechsel"] = runde + 1
                verlauf.append({"role": "assistant", "content": text})
                antwort = await self._warten.fragen(self.publish, {
                    "von": VON, "text": text, "erziehung": {"sitzung": sid, "runde": runde + 1, "letzte": letzte}},
                    warten_s)
                if antwort is None:
                    abbruch = "Geist hat nicht geantwortet"
                    break
                self.store.erziehung_add(sid, "geist", antwort)
                verlauf.append({"role": "user", "content": antwort[:3000]})
                if letzte:
                    break
            if eintrag["wechsel"]:
                protokoll = "\n".join(f"{'Erzieher' if m['role'] == 'assistant' else 'Geist'}: {m['content'][:800]}"
                                      for m in verlauf[2:])
                rueck = kognition.json_aus(await self._llm([{"role": "user", "content":
                    f"Sitzung eines KI-Erziehers mit einem künstlichen Geist zur Stufe „{stufe.get('name')}“:\n{protokoll}"
                    "\n\nFasse in einfacher Sprache zusammen. Antworte nur mit JSON: "
                    '{"zusammenfassung": "1–2 Sätze, was geübt wurde und was gelang", '
                    '"naechstes_mal": "1 Satz, woran die nächste Sitzung anknüpft"}'}]), {})
                rueck = rueck if isinstance(rueck, dict) else {}
                eintrag.update({"zusammenfassung": str(rueck.get("zusammenfassung") or "")[:600],
                                "naechstes_mal": str(rueck.get("naechstes_mal") or "")[:300]})
            self.fehler = ""
        except Exception as exc:  # noqa: BLE001 – LLM-Ausfall o. Ä.: Sitzung endet, Controller läuft weiter
            abbruch = f"{type(exc).__name__}: {exc}"[:300]
            self.fehler = abbruch
        finally:
            self.laeuft = None
            eintrag.update({"ende": time.time(), **({"abbruch": abbruch} if abbruch else {})})
            z = self.zustand()
            z["sitzungen"] = (self.sitzungen() + [eintrag])[-SITZUNGEN_MERKEN:]
            if geuebt and eintrag["wechsel"]:
                z["geuebt"] = (sorted(self.geuebt()) + geuebt)[-GEUEBT_MAX:]
            self.store.mem_set(SHARED, SCHLUESSEL, z)
        log.info("Erziehung %s (%s): %d Nachrichten%s", sid, stufe["kennung"], eintrag["wechsel"],
                 f", Abbruch: {abbruch}" if abbruch else "")
        await self.publish("erziehung.sitzung", {k: eintrag.get(k) for k in ("id", "stufe", "wechsel", "zusammenfassung",
                                                                              "abbruch")})
        return eintrag

    def von_hand(self, wiederholen: dict | None = None) -> asyncio.Task:
        async def lauf():
            try:
                await self.sitzung(von_hand=True, wiederholen=wiederholen)
            except Exception as exc:  # noqa: BLE001
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
        self._hand = asyncio.create_task(lauf(), name="erziehung-hand")   # Verweis halten, sonst sammelt GC ein
        return self._hand

    async def schleife(self):
        while True:
            try:
                await self.sitzung()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("Erziehung: %s", self.fehler)
            await asyncio.sleep(PRUEF_ABSTAND_S)
