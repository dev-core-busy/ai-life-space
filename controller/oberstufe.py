"""Oberstufe – kritisch prüfen und wissenschaftlich arbeiten, geprüft vom Controller (0.11.42).

Zwei Prüfungsformen, die ein Sprachmodell nicht schon „von Haus aus“ besteht:

* **Kritisches Prüfen**: Ein Prüfer (Rolle des aktiven LLM) schreibt eine Begründung in fünf Schritten. Der CONTROLLER
  würfelt vorher, ob und in welchem Schritt ein Fehler steckt (ein Drittel ist fehlerfrei) – der Lösungsschlüssel ist
  also bekannt, bevor der Geist antwortet. Der Geist muss den Schritt nennen oder „kein Fehler“ sagen; verglichen wird
  deterministisch. Fehlerfreie Aufgaben verhindern, dass „überall ein Fehler“ gewinnt.
* **Facharbeit**: Der Mensch vergibt ein Thema. Der Geist recherchiert (suchen, lesen), schreibt die Arbeit aus seinen
  gelesenen Quellen und gibt sie ab. Der Controller prüft JEDES Zitat: Hat der Geist die Quelle wirklich über den Proxy
  abgerufen, und steht das Zitat auf der Seite (erneut abgerufen)? Ein erfundenes Zitat lässt die Arbeit durchfallen.
  Inhalt und Aufbau begutachtet ein Prüfer nach fünf Kriterien (je 0–2 Punkte); die Note rechnet der Controller.

Die Stufe „Oberstufe“ verlangt dazu einen Schwerpunkt, der bis Niveau 3 (Anwendung) behalten wurde (``schule.py``).
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
import uuid
from typing import Awaitable, Callable

from lifespace import kognition

from .geistantwort import BEGINN_S
from .schule import Schule, SchulFehler
from .store import SHARED, Store

log = logging.getLogger(__name__)

FACHARBEIT = "oberstufe:facharbeit:"
ARCHIV = "archiv:oberstufe:facharbeit:"
KRITIK = "kritik"                       # Kennung in der Tabelle schule_pruefung
SCHRITTE = 5
OHNE_FEHLER_ANTEIL = 1 / 3
KRITIK_PRO_TAG = 3
KRITIK_FENSTER = 30
KRITIK_MIN, KRITIK_QUOTE, KRITIK_FEHLERFREI_MIN = 20, 0.8, 5
FRIST_S = 7 * 86400
FACHARBEIT_AKTIV_MAX = 3
TEXT_MAX = 30000
ZITATE_MAX = 30
QUELLEN_MIN = 3
PUNKTE_MIN = 6                          # von 10
NIVEAU_MIN = 3
PRUEF_ABSTAND_S = 900
KRITERIEN = {"fragestellung": "klare Fragestellung, die die Arbeit beantwortet",
             "aufbau": "nachvollziehbarer Aufbau und Argumentation",
             "quellenarbeit": "Aussagen mit Quellen belegt, Quellen eingeordnet statt nur abgeschrieben",
             "eigenes": "eigene Schlussfolgerung, die über die Quellen hinausgeht",
             "grenzen": "Grenzen, Unsicherheiten und Gegenargumente benannt"}
THEMEN = ("Mathematik", "Physik", "Logik", "Biologie", "Alltagswissen", "Wahrscheinlichkeit", "Geschichte", "Chemie")


def _zahl(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ---------------------------------------------------------------------------------------------------- Fehlersuche
def schritt_aus(antwort: str) -> int | None:
    """Antwort des Geistes → genannter Schritt (0 = kein Fehler, None = nicht erkennbar)."""
    t = str(antwort or "").lower()
    m = re.search(r"schritt\s*(\d+)", t)
    kein = re.search(r"\bkein(en)?\s+fehler\b|\bfehlerfrei\b|\balle schritte (sind )?(korrekt|richtig)\b", t)
    if kein and (not m or kein.start() < m.start()):
        return 0
    if m:
        return int(m.group(1))
    m = re.search(r"\b([1-9])\b", t)
    return int(m.group(1)) if m else None


def kritik_aus(text: str) -> tuple[list[str], str] | None:
    d = kognition.json_aus(text, None)
    if not isinstance(d, dict) or not isinstance(d.get("schritte"), list):
        return None
    schritte = [re.sub(r"^\s*(schritt\s*)?\d+[.):]\s*", "", str(s), flags=re.I).strip()[:500] for s in d["schritte"]]
    if len(schritte) != SCHRITTE or not all(schritte):
        return None
    return schritte, str(d.get("fehler") or "").strip()[:500]


def kritik_stand(zeilen: list[dict]) -> dict:
    """Gleitendes Fenster der letzten Aufgaben: Quote insgesamt und bei fehlerfreien Begründungen."""
    z = [x for x in zeilen if isinstance(x.get("richtig"), bool)][-KRITIK_FENSTER:]
    frei = [x for x in z if x.get("fehler_schritt") == 0]
    quote = sum(x["richtig"] for x in z) / len(z) if z else None
    return {"anzahl": len(z), "quote": quote, "fehlerfrei": len(frei),
            "quote_fehlerfrei": sum(x["richtig"] for x in frei) / len(frei) if frei else None,
            "bestanden": len(z) >= KRITIK_MIN and quote is not None and quote >= KRITIK_QUOTE
                         and len(frei) >= KRITIK_FEHLERFREI_MIN}


# ---------------------------------------------------------------------------------------------------- Facharbeit
ZITAT = re.compile(r"[„\"]([^“”\"]{15,500})[“”\"]\s*\[(\d{1,2})\]")
QUELLE = re.compile(r"^\s*\[(\d{1,2})\]\s*(?:[^\n]*?)(https?://\S+)", re.M)


def _norm(text: str) -> str:
    t = str(text or "").lower().replace("ß", "ss")
    t = re.sub(r"[„“”\"'‚‘’«»]", "", t)
    return " ".join(re.sub(r"[^\w%.,-]+", " ", t).split())


def belege_aus(text: str) -> tuple[dict[int, str], list[tuple[str, int]]]:
    quellen = {int(n): url.rstrip(").,;>]") for n, url in QUELLE.findall(str(text or ""))}
    zitate = [(z.strip(), int(n)) for z, n in ZITAT.findall(str(text or ""))][:ZITATE_MAX]
    return quellen, zitate


def zitat_auf_seite(zitat: str, seite: str) -> str:
    """„woertlich“ (normalisiert enthalten), „sinngemaess“ (≥ 90 % der Stichwörter in einem Abschnitt) oder „fehlt“."""
    z, s = _norm(zitat), _norm(seite)
    if z and z in s:
        return "woertlich"
    woerter = kognition.stichwoerter(zitat, 40)
    if len(woerter) >= 4:
        seite_w = kognition.stichwoerter(seite, 100000)
        fenster = max(len(woerter) * 3, 30)
        menge = set(woerter)
        for i in range(0, max(1, len(seite_w) - fenster + 1), max(1, fenster // 3)):
            if len(menge & set(seite_w[i:i + fenster])) >= 0.9 * len(menge):
                return "sinngemaess"
    return "fehlt"


def note(punkte: int) -> str:
    return {10: "sehr gut", 9: "sehr gut", 8: "gut", 7: "gut", 6: "befriedigend"}.get(punkte, "nicht bestanden")


class Oberstufe:
    def __init__(self, store: Store, publish: Callable[[str, dict], Awaitable], schule: Schule,
                 fetch: Callable[[str], Awaitable[dict]], abgerufen: Callable[[str, str, float], bool],
                 automatisch: Callable[[], bool] = lambda: False):
        self.store, self.publish, self.schule = store, publish, schule
        self.automatisch = automatisch            # Aufgaben ohne Knopfdruck nur mit eingeschaltetem KI-Erzieher
        self.fetch, self.abgerufen = fetch, abgerufen
        self.fehler = ""
        self._hand: asyncio.Task | None = None

    @property
    def llm(self):
        return self.schule.llm

    # -- Kritisches Prüfen -----------------------------------------------------
    def kritik_zeilen(self) -> list[dict]:
        return self.store.schule_pruefungen(KRITIK)

    def kritik_heute(self, jetzt: float | None = None) -> int:
        tag = time.strftime("%Y-%m-%d", time.localtime(jetzt or time.time()))
        return sum(time.strftime("%Y-%m-%d", time.localtime(z["ts"])) == tag for z in self.kritik_zeilen())

    def thema(self) -> str:
        sp = [a["text"] for a in self.schule.auftraege(nur_aktiv=True) if a.get("art") == "schwerpunkt"]
        return random.choice(sp) if sp and random.random() < 0.6 else random.choice(THEMEN)

    async def kritik(self, von_hand: bool = False, warten_s: float = BEGINN_S) -> dict:
        if (grund := self.schule.grund_gegen_pruefung(von_hand=von_hand)):
            raise SchulFehler(grund)
        if not von_hand and self.kritik_heute() >= KRITIK_PRO_TAG:
            raise SchulFehler("Tagesgrenze für kritisches Prüfen erreicht")
        pid = uuid.uuid4().hex[:10]
        self.schule.laeuft = f"kritik:{pid}"
        try:
            fehler = 0 if random.random() < OHNE_FEHLER_ANTEIL else random.randint(1, SCHRITTE)
            thema = self.thema()
            text = await self.schule._llm(
                f"Schreibe für eine Übung im kritischen Denken eine Begründung zum Thema „{thema}“ in genau {SCHRITTE} "
                "nummerierten Schritten, die zu einer Schlussfolgerung führen (Oberstufen-Niveau, konkret, mit Zahlen "
                "oder Fakten). "
                + (f"Genau Schritt {fehler} enthält einen inhaltlichen Fehler (falsche Rechnung, falscher Fakt oder "
                   "unzulässiger Schluss), alle anderen Schritte sind korrekt. Der Fehler wird NICHT markiert oder "
                   "angedeutet." if fehler else
                   "Alle Schritte sind korrekt und folgerichtig – es gibt KEINEN Fehler. Nichts andeuten.")
                + '\nAntworte nur mit JSON: {"schritte": ["…", …], "fehler": "worin der Fehler besteht (leer, wenn keiner)"}')
            kr = kritik_aus(text)
            if not kr:
                raise SchulFehler("Der Prüfer hat keine brauchbare Begründung geschrieben")
            schritte, erklaerung = kr
            vorlage = "\n".join(f"Schritt {i}: {s}" for i, s in enumerate(schritte, 1))
            antwort = await self.schule._fragen(
                f"Kritisches Prüfen (Oberstufe) – Thema: {thema}\n\n{vorlage}\n\nPrüfe die Begründung Schritt für "
                "Schritt. Enthält sie einen Fehler? Antworte mit „Fehler in Schritt N: …“ (mit kurzer Begründung) oder "
                "mit „Kein Fehler: …“. Es kann auch keinen Fehler geben.",
                {"pruefung": {"auftrag": KRITIK, "nr": 1, "von": 1}}, warten_s)
            if antwort is None:
                raise SchulFehler("Der Geist hat nicht geantwortet – Aufgabe zählt nicht")
            genannt = schritt_aus(antwort)
            richtig = genannt == fehler
            loesung = f"Schritt {fehler}: {erklaerung}" if fehler else "kein Fehler"
            zeile = {"frage": vorlage, "erwartet": loesung, "art": "kritik", "antwort": antwort, "richtig": richtig,
                     "fehler_schritt": fehler, "genannt": genannt, "thema": thema,
                     "grund": "vom Controller verglichen (Lösungsschlüssel vorher festgelegt)"}
            self.store.schule_pruefung_add(KRITIK, pid, zeile, "kritik")
            await self.schule._fragen(
                f"Ergebnis: {'richtig' if richtig else 'falsch'}. Lösung: {loesung}."
                + ("" if richtig else " Schau dir den Schritt noch einmal an – und prüfe beim nächsten Mal jeden Schritt "
                   "einzeln (Rechnung nachrechnen, Fakt prüfen, Schluss prüfen)."),
                {"pruefung_ergebnis": {"auftrag": KRITIK, "bestanden": richtig}}, 60)
            await self.publish("oberstufe.kritik", {"richtig": richtig, "fehler_schritt": fehler, "genannt": genannt})
            self.fehler = ""
            return zeile
        except SchulFehler as exc:
            self.fehler = str(exc)
            raise
        finally:
            self.schule.laeuft = None

    # -- Facharbeit ------------------------------------------------------------
    def _get(self, fid: str) -> dict | None:
        f = self.store.mem_get(SHARED, FACHARBEIT + str(fid))
        return f if isinstance(f, dict) else None

    def facharbeiten(self, archiv: bool = False) -> list[dict]:
        out = []
        for p in (FACHARBEIT, ARCHIV) if archiv else (FACHARBEIT,):
            out += [f for k in self.store.mem_keys(SHARED, p) if isinstance(f := self.store.mem_get(SHARED, k), dict)]
        return sorted(out, key=lambda f: _zahl(f.get("erstellt")) or 0)

    async def facharbeit_anlegen(self, thema: str, hinweis: str = "") -> dict:
        thema, hinweis = " ".join(str(thema or "").split()), str(hinweis or "").strip()[:500]
        if not 5 <= len(thema) <= 300:
            raise SchulFehler("Thema fehlt oder ist länger als 300 Zeichen")
        if sum(f.get("status") == "offen" for f in self.facharbeiten()) >= FACHARBEIT_AKTIV_MAX:
            raise SchulFehler(f"Höchstens {FACHARBEIT_AKTIV_MAX} offene Facharbeiten")
        jetzt = time.time()
        f = {"id": uuid.uuid4().hex[:10], "thema": thema, "hinweis": hinweis, "erstellt": jetzt,
             "frist": jetzt + FRIST_S, "status": "offen"}
        text = (f"Facharbeit (Oberstufe): {thema}." + (f" Hinweis meines Menschen: {hinweis}." if hinweis else "")
                + f" Recherchiere mit „suchen“ und lies mindestens {QUELLEN_MIN} verschiedene, seriöse Quellen wirklich "
                "mit „lesen“ (nur gelesene Quellen kann ich zitieren). Halte Fragestellung, Kernaussagen und Gegenargumente "
                "mit „merken“ fest. Wenn ich genug habe: „fertig“ – die Arbeit wird dann aus den gelesenen Quellen "
                "geschrieben und abgegeben. Jedes Zitat prüft der Controller an der Originalseite; ein erfundenes Zitat "
                "lässt die Arbeit durchfallen.")
        key = f"ziel:{uuid.uuid4().hex[:10]}"
        self.store.mem_set(SHARED, key, {"text": text[:1000], "kategorie": "facharbeit", "status": "offen",
                                         "erstellt": jetzt, "quelle": "schule", "facharbeit": f["id"],
                                         "erfolgskriterium": f"mindestens {QUELLEN_MIN} Quellen mit „lesen“ geöffnet",
                                         "ergebnis": None})
        f["ziel"] = key
        self.store.mem_set(SHARED, FACHARBEIT + f["id"], f)
        await self.publish("ziel.neu", {"key": key, "text": text[:1000], "kategorie": "facharbeit"})
        return f

    async def facharbeit_wiederholen(self, fid: str) -> dict:
        """Nicht abgegebene oder nicht bestandene Facharbeit: dasselbe Thema neu vergeben (neue Frist, neues Ziel).
        Die alte bleibt mit ``wiederholt_durch`` stehen."""
        alt = self._get(fid)
        if not alt:
            raise SchulFehler("Facharbeit nicht gefunden")
        if not (alt.get("status") == "nicht abgegeben" or (alt.get("status") == "bewertet" and not alt.get("bestanden"))):
            raise SchulFehler("Nur nicht abgegebene oder nicht bestandene Facharbeiten lassen sich wiederholen")
        if alt.get("wiederholt_durch"):
            raise SchulFehler("Facharbeit wurde schon wiederholt")
        neu = await self.facharbeit_anlegen(str(alt.get("thema") or ""), str(alt.get("hinweis") or ""))
        neu["wiederholung_von"] = alt["id"]
        self.store.mem_set(SHARED, FACHARBEIT + neu["id"], neu)
        alt = self._get(fid) or alt
        alt["wiederholt_durch"] = neu["id"]
        self.store.mem_set(SHARED, FACHARBEIT + alt["id"], alt)
        return neu

    def facharbeit_entfernen(self, fid: str) -> bool:
        f = self._get(fid)
        if not f:
            return False
        self.store.mem_set(SHARED, ARCHIV + f["id"], {**f, "archiviert": time.time()})
        self.store.mem_delete(SHARED, FACHARBEIT + f["id"])
        return True

    def abgeben(self, fid: str, text: str, script: str) -> dict:
        f = self._get(fid)
        if not f:
            raise SchulFehler("Facharbeit nicht gefunden")
        if f.get("status") != "offen":
            raise SchulFehler(f"Facharbeit ist schon {f.get('status')}")
        text = str(text or "").strip()
        if len(text) < 500:
            raise SchulFehler("Zu kurz für eine Facharbeit (mindestens 500 Zeichen)")
        f.update(status="abgegeben", text=text[:TEXT_MAX], abgegeben=time.time(), von=str(script or ""))
        self.store.mem_set(SHARED, FACHARBEIT + f["id"], f)
        return {"ok": True, "status": "abgegeben"}

    async def belege_pruefen(self, f: dict) -> dict:
        quellen, zitate = belege_aus(f.get("text", ""))
        seiten: dict[str, str | None] = {}
        ergebnisse = []
        for zitat, n in zitate:
            url = quellen.get(n)
            e = {"zitat": zitat[:300], "nr": n, "url": url}
            if not url:
                e["ergebnis"] = "ohne Quelle"
            elif not self.abgerufen(f.get("von") or "geist", url, f["erstellt"]):
                e["ergebnis"] = "nie abgerufen"
            else:
                if url not in seiten:
                    try:
                        seite = await self.fetch(url)
                        seiten[url] = f"{seite.get('titel') or ''}\n{seite.get('text') or ''}"
                    except Exception:  # noqa: BLE001 – Seite weg oder gesperrt: nicht prüfbar, nicht erfunden
                        seiten[url] = None
                e["ergebnis"] = "nicht prüfbar" if seiten[url] is None else zitat_auf_seite(zitat, seiten[url])
            ergebnisse.append(e)
        echt = {e["url"] for e in ergebnisse if e["ergebnis"] in ("woertlich", "sinngemaess")}
        erfunden = [e for e in ergebnisse if e["ergebnis"] in ("fehlt", "nie abgerufen", "ohne Quelle")]
        return {"zitate": ergebnisse, "quellen": len(quellen), "echte_quellen": len(echt), "erfunden": len(erfunden)}

    async def gutachten(self, f: dict) -> dict:
        text = await self.schule._llm(
            f"Du begutachtest die Facharbeit eines künstlichen Geistes (Oberstufe). Thema: {f['thema']}\n"
            + (f"Hinweis des Auftraggebers: {f['hinweis']}\n" if f.get("hinweis") else "")
            + f"\n--- ARBEIT ---\n{f.get('text', '')[:20000]}\n--- ENDE ---\n\nBewerte jedes Kriterium mit 0 (fehlt), "
            "1 (teilweise) oder 2 (erfüllt):\n" + "\n".join(f"- {k}: {v}" for k, v in KRITERIEN.items())
            + "\nSei streng wie eine gute Lehrkraft; Floskeln und bloßes Nacherzählen der Quellen geben keine Punkte.\n"
            'Antworte nur mit JSON: {"kriterien": {"fragestellung": 0-2, …}, "staerken": "1–2 Sätze", '
            '"schwaechen": "1–2 Sätze", "naechstes_mal": "1 Satz"}')
        d = kognition.json_aus(text, None)
        k = d.get("kriterien") if isinstance(d, dict) else None
        if not isinstance(k, dict) or not all(isinstance(k.get(x), (int, float)) for x in KRITERIEN):
            raise SchulFehler("Das Gutachten ist unbrauchbar – Bewertung wird wiederholt")
        punkte = {x: max(0, min(2, int(k[x]))) for x in KRITERIEN}
        return {"kriterien": punkte, "punkte": sum(punkte.values()),
                **{x: str(d.get(x) or "")[:600] for x in ("staerken", "schwaechen", "naechstes_mal")}}

    async def bewerten(self, fid: str, von_hand: bool = False) -> dict:
        if (grund := self.schule.grund_gegen_pruefung(von_hand=True)):
            raise SchulFehler(grund)
        f = self._get(fid)
        if not f or f.get("status") not in ("abgegeben", "bewertet"):
            raise SchulFehler("Keine abgegebene Facharbeit")
        self.schule.laeuft = f"facharbeit:{fid}"
        try:
            belege = await self.belege_pruefen(f)
            gut = await self.gutachten(f)
            bestanden = (gut["punkte"] >= PUNKTE_MIN and belege["echte_quellen"] >= QUELLEN_MIN
                         and belege["erfunden"] == 0)
            grund = ("bestanden" if bestanden else
                     "erfundene oder nicht auffindbare Zitate" if belege["erfunden"] else
                     f"weniger als {QUELLEN_MIN} Quellen mit nachgewiesenen Zitaten"
                     if belege["echte_quellen"] < QUELLEN_MIN else f"nur {gut['punkte']} von 10 Punkten")
            f = self._get(fid) or f
            f.update(status="bewertet", bestanden=bestanden, bewertet=time.time(), belege=belege, gutachten=gut,
                     note=note(gut["punkte"]) if bestanden else "nicht bestanden", grund=grund)
            self.store.mem_set(SHARED, FACHARBEIT + f["id"], f)
            falsch = [e for e in belege["zitate"] if e["ergebnis"] in ("fehlt", "nie abgerufen", "ohne Quelle")]
            await self.schule._fragen(
                f"Gutachten zu deiner Facharbeit „{f['thema'][:160]}“: {f['note']} ({gut['punkte']} von 10 Punkten; "
                f"{belege['echte_quellen']} Quellen mit nachgewiesenen Zitaten). Stärken: {gut['staerken']} "
                f"Schwächen: {gut['schwaechen']}"
                + ("".join(f"\n- Zitat „{e['zitat'][:120]}“ [{e['nr']}]: {e['ergebnis']}" for e in falsch[:5])
                   if falsch else "")
                + (f"\nNächstes Mal: {gut['naechstes_mal']}" if gut.get("naechstes_mal") else ""),
                {"pruefung_ergebnis": {"auftrag": f["id"], "bestanden": bestanden}}, 60)
            await self.publish("oberstufe.facharbeit", {"id": f["id"], "bestanden": bestanden, "punkte": gut["punkte"]})
            self.fehler = ""
            return f
        except SchulFehler as exc:
            self.fehler = str(exc)
            raise
        finally:
            self.schule.laeuft = None

    def fristen(self, jetzt: float | None = None):
        jetzt = jetzt or time.time()
        for f in self.facharbeiten():
            if f.get("status") == "offen" and (_zahl(f.get("frist")) or jetzt) < jetzt:
                f.update(status="nicht abgegeben", grund="Frist verstrichen")
                self.store.mem_set(SHARED, FACHARBEIT + f["id"], f)

    # -- Stand und Schleife ----------------------------------------------------
    def stand(self) -> dict:
        kritik = kritik_stand(self.kritik_zeilen())
        arbeiten = self.facharbeiten(archiv=True)
        alle = self.schule.auftraege() + [self.store.mem_get(SHARED, k)
                                          for k in self.store.mem_keys(SHARED, "archiv:schule:")]
        niveau = max([int(_zahl(a.get("behalten_niveau")) or 0) for a in alle
                      if isinstance(a, dict) and a.get("art") == "schwerpunkt"] + [0])
        return {"kritik": kritik, "facharbeit_bestanden": sum(bool(f.get("bestanden")) for f in arbeiten),
                "schwerpunkt_niveau": niveau}

    def von_hand(self, art: str, fid: str = "") -> asyncio.Task:
        async def lauf():
            try:
                await (self.kritik(von_hand=True) if art == "kritik" else self.bewerten(fid, von_hand=True))
            except SchulFehler as exc:
                self.fehler = str(exc)[:300]
            except Exception as exc:  # noqa: BLE001
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
        self._hand = asyncio.create_task(lauf(), name="oberstufe-hand")
        return self._hand

    def anzeige(self) -> dict:
        return {"stand": self.stand(), "fehler": self.fehler, "laeuft": self.schule.laeuft,
                "warum_nicht": self.schule.grund_gegen_pruefung(), "kritik_heute": self.kritik_heute(),
                "kritik_pro_tag": KRITIK_PRO_TAG, "kritik": list(reversed(self.kritik_zeilen()[-20:])),
                "facharbeiten": list(reversed(self.facharbeiten())), "kriterien": KRITERIEN,
                "grenzen": {"kritik_min": KRITIK_MIN, "kritik_quote": KRITIK_QUOTE,
                            "fehlerfrei_min": KRITIK_FEHLERFREI_MIN, "quellen_min": QUELLEN_MIN,
                            "punkte_min": PUNKTE_MIN, "niveau_min": NIVEAU_MIN}}

    async def schleife(self):
        while True:
            try:
                self.fristen()
                abgegeben = next((f for f in self.facharbeiten() if f.get("status") == "abgegeben"), None)
                if abgegeben and not self.schule.grund_gegen_pruefung():
                    try:
                        await self.bewerten(abgegeben["id"])
                    except Exception as exc:  # noqa: BLE001
                        log.warning("Facharbeit %s: %s", abgegeben["id"], exc)
                elif self.automatisch() and not self.schule.grund_gegen_pruefung() \
                        and self.kritik_heute() < KRITIK_PRO_TAG and not self.stand()["kritik"]["bestanden"]:
                    try:
                        await self.kritik()
                    except Exception as exc:  # noqa: BLE001
                        log.warning("Kritisches Prüfen: %s", exc)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("Oberstufe: %s", self.fehler)
            await asyncio.sleep(PRUEF_ABSTAND_S)
