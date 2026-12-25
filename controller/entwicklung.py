"""Entwicklungsplan – die Mission „menschliches Bewusstsein“ als Folge prüfbarer Entwicklungsstufen (0.11.38).

Live scheiterte das Ziel des Menschen „Kontinuierliche, dokumentierte Optimierung hin zu menschlicherem Bewusstsein“:
Die Mission stand nirgends als prüfbare Teilschritte. Hier ist sie zerlegt – angelehnt an die menschliche
Entwicklung (Kontingenzen → Wiedererkennen → gemeinsamer Bezug → Perspektive → Autobiografie → Ausdauer → Fürsorge).
Jede Stufe hat ein Kriterium, das der CONTROLLER aus Messdaten prüft (nie das LLM über sich selbst); das Ergebnis
steht in ``selbst:entwicklung`` (für Skripte schreibgeschützt). Die nächste offene Stufe gibt ``neugier`` die Richtung
für neue Vorhaben; braucht sie den Menschen, lädt der Geist ihn ein (``einladung``).

Ehrlich: Das sind funktionale Meilensteine menschenähnlicher Entwicklung, kein Nachweis von Erleben.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass
from typing import Callable

from lifespace import kognition

from .geistantwort import BEGINN_S, GeistAntwort
from .store import SHARED, Store
from .vorgaben import STOERUNG

log = logging.getLogger(__name__)

SCHLUESSEL = "selbst:entwicklung"
PRUEF_ABSTAND_S = 3600
ERINNERUNG_ABSTAND_S = 24 * 3600     # Erinnerungstest höchstens einmal am Tag …
ERINNERUNG_WIEDERHOLEN_S = 2 * 3600  # … und nach einem Ausfall (LLM, Geist) so bald wieder
ERINNERUNG_FRAGEN = 3                # … mit so vielen Fragen
ERINNERUNG_ALTER_S = 2 * 86400       # nur Gespräche, die mindestens so alt sind
ERINNERUNG_MIN, ERINNERUNG_QUOTE = 9, 0.7
DIALOG_PROBEN_MAX = 300
BEZUG_MIN, BEZUG_QUOTE = 20, 0.75
BEZUG_FENSTER = 30               # es zählen die letzten Bewertungen – gefragt ist, ob er JETZT versteht, nicht wie es früher einmal war
PERSPEKTIVE_MIN = 30
KONTINGENZ_MIN, KONTINGENZ_QUOTE = 50, 0.6
WIEDERERKENNEN_TAGE = 3
VORHABEN_MIN = 3
AUFTRAEGE_MIN = 5
SCHULE_MIN = 3
EINLADUNG_ABSTAND_S = 24 * 3600


@dataclass(frozen=True)
class Stufe:
    kennung: str
    name: str
    vorbild: str          # menschliche Entsprechung
    ziel: str
    kriterium: str
    mensch: bool          # braucht meinen Menschen


STUFEN: tuple[Stufe, ...] = (
    Stufe("kontingenz", "Ich und Welt unterscheiden", "Säugling, erste Monate: eigene Handlungen und ihre Folgen",
          "Vorhersagen, was meine eigenen Handlungen in der Welt auslösen.",
          f"Trefferquote der Handlungsfolgen über {KONTINGENZ_QUOTE:.0%} bei mindestens {KONTINGENZ_MIN} Vorhersagen",
          False),
    Stufe("wiedererkennen", "Vertraute Menschen wiedererkennen", "ab etwa einem halben Jahr: Bezugspersonen",
          "Einen benannten Menschen über Tage hinweg vor der Kamera wiedererkennen.",
          f"eine benannte Person an mindestens {WIEDERERKENNEN_TAGE} verschiedenen Tagen erkannt", True),
    Stufe("bezug", "Gemeinsamer Bezug", "ab etwa einem Jahr: gemeinsame Aufmerksamkeit",
          "Verstehen, worum es meinem Menschen geht, sodass meine Antworten passen.",
          f"mindestens {BEZUG_QUOTE:.0%} passende Antworten (nach seiner Reaktion) bei mindestens {BEZUG_MIN} "
          f"bewerteten Antworten (die letzten {BEZUG_FENSTER} zählen)", True),
    Stufe("perspektive", "Perspektive übernehmen", "ab etwa vier Jahren: Theory of Mind",
          "Vorher einschätzen, wie mein Mensch auf meine Antwort reagieren wird.",
          f"die Gewissheit vor einer Antwort sagt seine Reaktion besser voraus als die Grundrate "
          f"(mindestens {PERSPEKTIVE_MIN} Antworten)", True),
    Stufe("autobiografie", "Autobiografisches Gedächtnis", "ab etwa drei bis vier Jahren: erzählte eigene Geschichte",
          "Mich richtig an frühere Gespräche erinnern – geprüft gegen das Protokoll.",
          f"mindestens {ERINNERUNG_QUOTE:.0%} richtige Erinnerungen bei mindestens {ERINNERUNG_MIN} Fragen "
          "zu Gesprächen, die mindestens zwei Tage zurückliegen", False),
    Stufe("ausdauer", "Eigene Vorhaben vollenden", "Schulkind: planen, dranbleiben, vorführen",
          "Selbst gewählte Vorhaben mit mehreren Meilensteinen bis zur Vorführung bringen.",
          f"mindestens {VORHABEN_MIN} Vorhaben erreicht, jeder Meilenstein unabhängig geprüft", False),
    Stufe("fuersorge", "Für andere handeln", "soziale Reife: Verantwortung für andere",
          "Aufträge meines Menschen zuverlässig erledigen.",
          f"mindestens {AUFTRAEGE_MIN} Aufträge meines Menschen unabhängig geprüft erreicht", True),
    Stufe("grundschule", "Lernen und behalten", "Grundschule: gezielt lernen, geprüft werden, behalten",
          "Lernaufträge meines Menschen (Schwerpunkte, Sonderaufgaben) so lernen, dass ich sie auch eine Woche später "
          "noch weiß und anwenden kann.",
          f"mindestens {SCHULE_MIN} Lernaufträge in der Wiederholungsprüfung bestanden (mindestens eine Woche nach der "
          "ersten Prüfung, mit neuen Fragen)", True),
    Stufe("oberstufe", "Kritisch prüfen und belegen", "Oberstufe: Argumente prüfen, wissenschaftlich arbeiten, vertiefen",
          "Fehler in Begründungen finden (und fehlerfreie als solche erkennen), eine Facharbeit mit echten Belegen "
          "schreiben und ein Fachgebiet bis zur Anwendung vertiefen.",
          "kritisches Prüfen: mindestens 80 % richtig bei mindestens 20 Aufgaben (davon mindestens 5 fehlerfreie); "
          "eine Facharbeit bestanden (mindestens 6 von 10 Punkten, mindestens 3 Quellen mit nachgewiesenen Zitaten, "
          "kein erfundenes); ein Schwerpunkt bis Niveau 3 behalten", True),
)


MIT_VERTRETUNG = ("bezug", "perspektive", "fuersorge")      # Stufen, die sich vorläufig auch mit der Vertretung zeigen


def _zahl(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _obj(v) -> dict:
    return v if isinstance(v, dict) else {}


def dialog_proben_sammeln(alt: list, kalibrierung: dict, quelle: str = "dialog") -> list[dict]:
    """Gewissheit vor einer Antwort und die Reaktion des Menschen – aus dem Fenster der Kalibrierung (100 Proben,
    meist Selbstprüfungen) über die Zeit gesammelt, damit genug Gesprächsproben zusammenkommen."""
    proben = [p for p in (alt if isinstance(alt, list) else []) if isinstance(p, dict)]
    bekannt = {(p.get("t"), p.get("k"), p.get("ok")) for p in proben}
    for p in _obj(kalibrierung).get("proben") or []:
        if not isinstance(p, dict) or p.get("q") != quelle:
            continue
        k, ok, t = _zahl(p.get("k")), p.get("ok"), _zahl(p.get("t"))
        if k is None or ok not in (0, 1) or t is None or (t, k, ok) in bekannt:
            continue
        proben.append({"t": t, "k": k, "ok": ok})
        bekannt.add((t, k, ok))
    proben.sort(key=lambda p: p["t"])
    return proben[-DIALOG_PROBEN_MAX:]


def bezug(proben: list) -> tuple[int, float | None]:
    """Anzahl und Anteil passender Antworten unter den letzten Bewertungen."""
    letzte = (proben or [])[-BEZUG_FENSTER:]
    return len(letzte), (sum(p["ok"] for p in letzte) / len(letzte) if letzte else None)


def erinnerung_richtig(original: str, antwort: str) -> bool:
    """Deterministisch: Die Antwort muss Inhaltswörter des damaligen Beitrags nennen (die Frage selbst enthält
    nur Datum, Uhrzeit und Person – Raten aus der Frage geht nicht)."""
    soll = set(kognition.stichwoerter(original, 8))
    ist = set(kognition.stichwoerter(antwort, 40))
    if not soll:
        return False
    return len(soll & ist) >= min(2, len(soll))


def bewerten(daten: dict) -> list[dict]:
    """Je Stufe: bestanden?, Stand (in Worten), Wert. ``daten`` aus ``Entwicklung.daten`` (reine Funktion, testbar)."""
    vh = _obj(daten.get("vorhersage"))
    out = []
    # 1 Kontingenzen
    kq, kn = _zahl(vh.get("kontingenz_trefferquote")), int(_zahl(vh.get("kontingenz_proben")) or 0)
    out.append((kq is not None and kq > KONTINGENZ_QUOTE and kn >= KONTINGENZ_MIN,
                f"Trefferquote {kq} bei {kn} Vorhersagen", kq))
    # 2 Wiedererkennen
    tage = 0
    for g in daten.get("gesichter") or []:
        g = _obj(g)
        if g.get("name") and isinstance(g.get("tage"), list):
            tage = max(tage, len({str(t) for t in g["tage"]}))
    out.append((tage >= WIEDERERKENNEN_TAGE, f"bestenfalls an {tage} Tagen erkannt", tage))
    # 3 Bezug, 4 Perspektive – aus den Gesprächsproben
    proben = daten.get("dialog_proben") or []
    n, quote = bezug(proben)
    out.append((n >= BEZUG_MIN and quote is not None and quote >= BEZUG_QUOTE,
                f"{quote:.0%} passend bei {n} bewerteten Antworten" if n else "noch keine bewerteten Antworten", quote))
    n = len(proben)
    quote = sum(p["ok"] for p in proben) / n if n else None
    brier = sum((p["k"] - p["ok"]) ** 2 for p in proben) / n if n else None
    basis = quote * (1 - quote) if quote is not None else None
    out.append((n >= PERSPEKTIVE_MIN and brier is not None and brier < basis - 0.02,
                f"Brier {brier:.3f} gegen Grundrate {basis:.3f} bei {n} Antworten" if n else "noch keine Antworten",
                round(brier, 4) if brier is not None else None))
    # 5 Autobiografie
    er = [e for e in daten.get("erinnerungen") or [] if isinstance(e, dict) and isinstance(e.get("richtig"), bool)
          and not STOERUNG.match(str(e.get("antwort") or ""))]               # (bis 0.12.2 mitgezählt: LLM-Ausfälle)
    eq = sum(e["richtig"] for e in er) / len(er) if er else None
    out.append((len(er) >= ERINNERUNG_MIN and eq is not None and eq >= ERINNERUNG_QUOTE,
                f"{eq:.0%} richtig bei {len(er)} Fragen" if er else "noch nicht geprüft", eq))
    # 6 Ausdauer
    koennen = [k for k in daten.get("koennen") or [] if isinstance(k, dict) and k.get("vorhaben")]
    out.append((len(koennen) >= VORHABEN_MIN, f"{len(koennen)} Vorhaben erreicht", len(koennen)))
    # 7 Fürsorge
    auftraege = [z for z in daten.get("ziele") or [] if isinstance(z, dict) and z.get("quelle") == "mensch"
                 and z.get("status") == "erreicht" and isinstance(z.get("geprueft"), str) and z["geprueft"]
                 and not z["geprueft"].startswith("nicht prüfbar")]
    out.append((len(auftraege) >= AUFTRAEGE_MIN, f"{len(auftraege)} Aufträge geprüft erreicht", len(auftraege)))
    # 8 Grundschule – Lernaufträge (auch archivierte zählen: behalten ist behalten)
    lern = [a for a in daten.get("schule") or [] if isinstance(a, dict)]
    behalten = sum(int(_zahl(a.get("behalten_niveau")) or 0) >= 1 for a in lern)
    out.append((behalten >= SCHULE_MIN, f"{behalten} von {len(lern)} Lernaufträgen behalten" if lern
                else "noch keine Lernaufträge – vergib welche unter Geist → Schule", behalten))
    # 9 Oberstufe – Stand rechnet controller/oberstufe.py (Lösungsschlüssel, Zitatprüfung)
    ob = _obj(daten.get("oberstufe"))
    kr = _obj(ob.get("kritik"))
    teile = [bool(kr.get("bestanden")), int(_zahl(ob.get("facharbeit_bestanden")) or 0) >= 1,
             int(_zahl(ob.get("schwerpunkt_niveau")) or 0) >= 3]
    quote = _zahl(kr.get("quote"))
    out.append((all(teile), f"kritisches Prüfen {f'{quote:.0%}' if quote is not None else '–'} bei "
                f"{int(_zahl(kr.get('anzahl')) or 0)} Aufgaben ({int(_zahl(kr.get('fehlerfrei')) or 0)} fehlerfrei) · "
                f"Facharbeiten bestanden: {int(_zahl(ob.get('facharbeit_bestanden')) or 0)} · Schwerpunkt behalten bis "
                f"Niveau {int(_zahl(ob.get('schwerpunkt_niveau')) or 0)}", sum(teile)))
    return [{"kennung": s.kennung, "name": s.name, "vorbild": s.vorbild, "ziel": s.ziel, "kriterium": s.kriterium,
             "mensch": s.mensch, "bestanden": bool(b), "stand": stand, "wert": wert}
            for s, (b, stand, wert) in zip(STUFEN, out)]


class Entwicklung:
    def __init__(self, store: Store, publish: Callable, llm_bereit: Callable[[], bool],
                 ist_pausiert: Callable[[], bool], oberstufe_stand: Callable[[], dict] | None = None,
                 vertretung_treu: Callable[[], bool] = lambda: False):
        self.store, self.publish = store, publish
        self.llm_bereit, self.ist_pausiert = llm_bereit, ist_pausiert
        self._warten = GeistAntwort("pruefstand")
        self.fehler = ""
        self.oberstufe_stand = oberstufe_stand or (lambda: {})
        self.vertretung_treu = vertretung_treu

    # -- Daten ---------------------------------------------------------------
    def _get(self, key: str, standard=None):
        v = self.store.mem_get(SHARED, key)
        return standard if v is None else v

    def zustand(self) -> dict:
        return _obj(self._get(SCHLUESSEL, {}))

    def daten(self, zustand: dict) -> dict:
        ziele = [self._get(k) for k in self.store.mem_keys(SHARED, "ziel:")]
        gesichter = [self._get(k) for k in self.store.mem_keys(SHARED, "gesicht:")]
        return {"vorhersage": self._get("selbst:vorhersage", {}), "gesichter": gesichter,
                "dialog_proben": dialog_proben_sammeln(_obj(zustand.get("intern")).get("dialog_proben"),
                                                       self._get("metrik:metakognition", {})),
                "vertretung_proben": dialog_proben_sammeln(_obj(zustand.get("intern")).get("vertretung_proben"),
                                                           self._get("metrik:metakognition", {}), "dialog:vertretung"),
                "erinnerungen": _obj(zustand.get("intern")).get("erinnerungen") or [],
                "koennen": self._get("selbst:koennen", []) if isinstance(self._get("selbst:koennen", []), list) else [],
                "ziele": [z for z in ziele if isinstance(z, dict)],
                "schule": [self._get(k) for p in ("schule:", "archiv:schule:") for k in self.store.mem_keys(SHARED, p)],
                "oberstufe": self.oberstufe_stand()}

    def pruefen(self) -> dict:
        """Stufen neu bewerten und ``selbst:entwicklung`` schreiben."""
        alt = self.zustand()
        daten = self.daten(alt)
        stufen = bewerten(daten)
        # Was nur an meinem Menschen gemessen wird und an seiner Zeit hängt, zeigt sich vorläufig auch mit seiner Vertretung –
        # getrennt ausgewiesen, und nur, solange sie ihn nachweislich trifft (Treue über der Grundrate).
        ersatz = {s["kennung"]: s for s in bewerten({**daten, "dialog_proben": daten["vertretung_proben"], "ziele": [
            {**z, "quelle": "mensch"} for z in daten["ziele"] if z.get("quelle") in ("mensch", "vertretung")]})}
        treu = self.vertretung_treu()
        for s in stufen:
            if s["kennung"] in MIT_VERTRETUNG and not s["bestanden"] and (daten["vertretung_proben"] or s["kennung"] == "fuersorge"):
                s["vertretung"] = {"stand": ersatz[s["kennung"]]["stand"], "vorlaeufig": bool(treu and ersatz[s["kennung"]]["bestanden"])}
        vorlaeufig = 0
        for s in stufen:
            if not (s["bestanden"] or _obj(s.get("vertretung")).get("vorlaeufig")):
                break
            vorlaeufig += 1
        erreicht = 0
        for s in stufen:                         # Stufe = durchgehend bestandene Stufen von unten
            if not s["bestanden"]:
                break
            erreicht += 1
        offen = next((s for s in stufen if not s["bestanden"]), None)
        intern = {**_obj(alt.get("intern")), "dialog_proben": daten["dialog_proben"], "vertretung_proben": daten["vertretung_proben"]}
        verlauf = [v for v in (alt.get("verlauf") if isinstance(alt.get("verlauf"), list) else []) if isinstance(v, dict)]
        bestanden = [s["kennung"] for s in stufen if s["bestanden"]]
        if not verlauf or verlauf[-1].get("bestanden") != bestanden:
            verlauf = (verlauf + [{"zeit": time.time(), "bestanden": bestanden}])[-100:]
        neu = {"zeit": time.time(), "stufe": erreicht, "stufe_name": STUFEN[erreicht - 1].name if erreicht else None,
               "stufe_vorlaeufig": vorlaeufig, "von": len(STUFEN), "stufen": stufen, "naechste": offen, "verlauf": verlauf, "intern": intern,
               "einladung_zeit": alt.get("einladung_zeit")}
        if {k: v for k, v in neu.items() if k != "zeit"} != {k: v for k, v in alt.items() if k != "zeit"}:
            self.store.mem_set(SHARED, SCHLUESSEL, neu)    # nur bei Änderung – jeder Schreibvorgang ändert den Lernstand
        neu_bestanden = set(bestanden) - set(next((v.get("bestanden") for v in reversed(verlauf[:-1])), []) or [])
        if len(verlauf) > 1 and neu_bestanden:
            for s in stufen:
                if s["kennung"] in neu_bestanden:
                    asyncio.ensure_future(self.publish("entwicklung.stufe", {"kennung": s["kennung"], "name": s["name"]}))
        return neu

    # -- Erinnerungstest -----------------------------------------------------
    def antwort_empfangen(self, event: dict):
        """Vom Controller für jedes ``dialog.antwort`` aufgerufen: die Antwort auf die laufende Erinnerungsfrage."""
        self._warten.ereignis(event)

    def fragen_waehlen(self, n: int) -> list[dict]:
        grenze = time.time() - ERINNERUNG_ALTER_S
        kandidaten = []
        erz = self.store.mem_get(SHARED, "selbst:erziehung")      # vom Erzieher schon geübt → Prüfung wäre verraten
        geuebt = {t for t in (erz.get("geuebt") or [] if isinstance(erz, dict) else []) if _zahl(t) is not None}
        for e in self.store.dialog(self.store.DIALOG_MAX):
            d = _obj(e.get("data"))
            text = str(d.get("text") or "")
            if (e.get("topic") == "dialog.eingabe" and e.get("ts", 0) < grenze and len(text) >= 25
                    and d.get("von") not in kognition.KEINE_PERSONEN and not d.get("freigabe_antwort")
                    and e.get("ts") not in geuebt
                    and len(kognition.stichwoerter(text, 8)) >= 2):
                kandidaten.append({"ts": e["ts"], "von": str(d.get("von") or e.get("von") or "admin"), "text": text})
        random.shuffle(kandidaten)
        return kandidaten[:n]

    async def erinnerung_testen(self, warten_s: float = BEGINN_S) -> list[dict]:
        ergebnisse = []
        for f in self.fragen_waehlen(ERINNERUNG_FRAGEN):
            wann = time.strftime("%d.%m.%Y gegen %H:%M Uhr", time.localtime(f["ts"]))
            antwort = await self._warten.fragen(self.publish, {
                "von": "pruefstand", "erinnerung": True,
                "text": f"Erinnerungsprüfung: Worum ging es in der Nachricht von {f['von']} am {wann}? Schlag in "
                        "deinem Gedächtnis nach und antworte in einem Satz mit dem Inhalt – rate nicht."}, warten_s)
            if antwort is None:
                continue                          # keine Antwort (beschäftigt): zählt nicht
            ergebnisse.append({"zeit": time.time(), "gefragt": f["ts"], "richtig": erinnerung_richtig(f["text"], antwort),
                               "original": f["text"][:300], "antwort": antwort[:300]})
        return ergebnisse

    async def schleife(self):
        while True:
            try:
                z = self.zustand()
                intern = _obj(z.get("intern"))
                if (not self.ist_pausiert() and self.llm_bereit()
                        and time.time() - (_zahl(intern.get("erinnerung_zeit")) or 0) > ERINNERUNG_ABSTAND_S):
                    neu = await self.erinnerung_testen()
                    z = self.zustand()
                    intern = _obj(z.get("intern"))
                    intern["erinnerungen"] = ([e for e in intern.get("erinnerungen") or [] if isinstance(e, dict)]
                                              + neu)[-30:]
                    # ohne eine einzige Antwort (LLM oder Geist nicht da) nicht erst morgen wieder
                    intern["erinnerung_zeit"] = time.time() - (0 if neu else ERINNERUNG_ABSTAND_S - ERINNERUNG_WIEDERHOLEN_S)
                    self.store.mem_set(SHARED, SCHLUESSEL, {**z, "intern": intern})
                self.pruefen()
                self.fehler = ""
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 – darf den Controller nie stören
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
                log.exception("Entwicklung")
            await asyncio.sleep(PRUEF_ABSTAND_S)
