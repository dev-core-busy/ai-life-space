"""Prioritätenliste: alles, was der Geist zu erledigen hat, in der Reihenfolge, in der er es angeht.

Die Liste entsteht aus dem geteilten Gedächtnis (Ziele, Vorhaben, Lernaufträge); eigene Daten sind nur die Gewichte, die
jemand von Hand gesetzt hat, und was angehalten ist (``data/prioritaeten.json``). Ohne Eingriff ergibt sich das Gewicht
aus der Herkunft: Aufträge des Menschen vor Schule, vor eigenen Vorhaben, vor loser Neugier.

Dieselbe Zahl (0–10) entscheidet auch, wer bei erschöpftem Kontingent zuerst an das LLM kommt (``rang``, siehe
``llm.LLMService._zulassen``). Verschieben heißt: ein Gewicht zwischen die beiden Nachbarn legen – neue Aufgaben ordnen
sich dadurch von selbst ein, ohne dass die ganze Reihenfolge gespeichert werden muss.

Alles im geteilten Gedächtnis ist fremdbeschreibbar: jeder Wert wird auf Typ geprüft.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .llm import RANG_STANDARD
from .store import SHARED

ZIEL, VORHABEN, LERNAUFTRAG = "ziel:", "vorhaben:", "lernauftrag:"
OFFEN = ("offen", "unterbrochen", "in_arbeit")
GEWICHT = {"mensch": 8.0, "admin": 8.0, "schule": 6.5, "vertretung": 6.0, "verbund": 5.5, "vorhaben": 5.0}
GEWICHT_EIGENE, GEWICHT_LERNAUFTRAG = 4.0, 4.5
GEWICHT_MAX = 10.0
ALTER_BONUS, ALTER_VOLL_S = 0.9, 7 * 86400          # Liegengebliebenes rückt langsam nach oben, aber nie in die nächste Klasse
# Rang am LLM für Aufrufe ohne Aufgabe: was andere aufhält oder das Selbst trägt, vor dem, was nur nebenherläuft
RANG_SKRIPT = {"geist": 5.5, "neugier": 4.5, "reflexion": 4.5, "metakognition": 4.5, "faehigkeiten": 4.0, "selbstmodell": 4.0,
               "schlaf": 3.5, "strom": 3.0, "wahrnehmung": 3.0, "evolution": 2.0, "pruefstand": 4.0}
RANG_ZWECK = {"gespraech": 8.5, "verbund": 6.5, "einordnen": 5.5}   # Angabe des Skripts, siehe lifespace.llm.zweck
RANG_ENTWICKELT = 3.0                              # selbst entwickelte Skripte
RANG_MAX = 9.5
MERKEN_MAX = 500


def _zahl(v, sonst: float = 0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else sonst


def _text(v, n: int = 300) -> str:
    return " ".join(v.split())[:n] if isinstance(v, str) else ""


class PrioritaetFehler(ValueError):
    pass


class Prioritaeten:
    def __init__(self, store, data_dir: Path):
        self.store = store
        self.pfad = Path(data_dir) / "prioritaeten.json"
        self._lock = threading.RLock()
        self._cache: tuple[float, list[dict]] = (0.0, [])
        self._werte: dict[str, dict] = {}
        try:
            roh = json.loads(self.pfad.read_text())
            self._werte = {str(k): v for k, v in roh.items() if isinstance(v, dict)} if isinstance(roh, dict) else {}
        except (OSError, ValueError):
            pass

    # -- Speicher -------------------------------------------------------------
    def _schreiben(self):
        if len(self._werte) > MERKEN_MAX:                    # Erledigtes vergessen
            offen = {a["key"] for a in self.liste(frisch=True)}
            self._werte = {k: v for k, v in self._werte.items() if k in offen}
        tmp = self.pfad.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._werte, ensure_ascii=False))
        os.replace(tmp, self.pfad)
        self._cache = (0.0, [])

    # -- Liste ----------------------------------------------------------------
    def _eintrag(self, key: str, art: str, d: dict, grund: float, jetzt: float) -> dict:
        w = self._werte.get(key, {})
        alter = min(1.0, max(0.0, jetzt - _zahl(d.get("erstellt"), jetzt)) / ALTER_VOLL_S)
        gesetzt = isinstance(w.get("gewicht"), (int, float))
        wartet = d.get("wartet") if isinstance(d.get("wartet"), dict) else {}
        return {"key": key, "art": art, "text": _text(d.get("text")), "quelle": _text(d.get("quelle"), 40),
                "status": _text(d.get("status"), 30), "gewicht": round(_zahl(w.get("gewicht"), grund + ALTER_BONUS * alter), 4),
                "gesetzt": _text(w.get("von"), 40) if gesetzt else "", "grund": _text(w.get("grund"), 200) if gesetzt else "",
                "pausiert": w.get("pausiert") is True, "erstellt": _zahl(d.get("erstellt")), "zuletzt": _zahl(d.get("zuletzt")),
                "stand": _text(d.get("ergebnis"), 240),
                "wartet": {"art": _text(wartet.get("art"), 20), "grund": _text(wartet.get("grund"), 200),
                           "bis": _zahl(wartet.get("bis"))} if wartet.get("art") else None}

    def liste(self, frisch: bool = False) -> list[dict]:
        """Offene Aufgaben, wichtigste zuerst; Angehaltenes am Ende. Ein Meilenstein steht unter seinem Vorhaben."""
        with self._lock:
            if not frisch and time.monotonic() - self._cache[0] < 2.0 and self._cache[0]:
                return [dict(a) for a in self._cache[1]]
            jetzt = time.time()
            ziele = {k: z for k, z in self.store.mem_eintraege(SHARED, ZIEL) if isinstance(z, dict) and z.get("status") in OFFEN}
            vorhaben = {k: v for k, v in self.store.mem_eintraege(SHARED, VORHABEN)
                        if isinstance(v, dict) and v.get("status") == "aktiv" and isinstance(v.get("meilensteine"), list)}
            out = []
            je_vorhaben: dict[str, tuple[str, dict]] = {}
            for k, z in ziele.items():
                vk = z.get("vorhaben")
                if isinstance(vk, str) and vk in vorhaben:
                    je_vorhaben[vk] = (k, z)
                else:
                    out.append(self._eintrag(k, "ziel", z, GEWICHT.get(z.get("quelle"), GEWICHT_EIGENE), jetzt))
            for k, v in vorhaben.items():
                ms = [m for m in v["meilensteine"] if isinstance(m, dict)]
                e = self._eintrag(k, "vorhaben", v, GEWICHT["mensch"] if v.get("quelle") in ("mensch", "admin") else GEWICHT["vorhaben"], jetzt)
                fertig = sum(m.get("status") == "erreicht" for m in ms)
                naechster = next((m for m in ms if m.get("status") != "erreicht"), {})
                e.update(fertig=fertig, gesamt=len(ms), naechstes=_text(naechster.get("text"), 200), stand="")
                if k in je_vorhaben:
                    zk, z = je_vorhaben[k]
                    unten = self._eintrag(zk, "ziel", z, 0, jetzt)
                    e.update(ziel=zk, zuletzt=unten["zuletzt"], stand=unten["stand"], wartet=unten["wartet"], status=unten["status"])
                out.append(e)
            for k, a in self.store.mem_eintraege(SHARED, LERNAUFTRAG):
                if isinstance(a, dict) and a.get("status") in OFFEN:
                    out.append(self._eintrag(k, "lernauftrag", a, self._lern_gewicht(a, out), jetzt))
            out.sort(key=lambda a: (a["pausiert"], -a["gewicht"], a["erstellt"], a["key"]))
            for i, a in enumerate(out, 1):
                a["platz"] = i
            self._cache = (time.monotonic(), out)
            return [dict(a) for a in out]

    @staticmethod
    def _lern_gewicht(a: dict, bisher: list[dict]) -> float:
        """Wird etwas für eine Aufgabe gelernt, ist es so wichtig wie sie (etwas mehr: Sie wartet darauf)."""
        fuer = a.get("fuer")
        for b in bisher:
            if fuer and fuer in (b["key"], b.get("ziel")):
                return min(GEWICHT_MAX, b["gewicht"] + 0.1)
        return GEWICHT_LERNAUFTRAG

    def finde(self, key: str) -> dict | None:
        """Eintrag zu einem Schlüssel; das Ziel eines Meilensteins findet sein Vorhaben. Was gerade erst
        entstand, steht noch nicht in der zwischengespeicherten Liste – dann frisch nachsehen (sonst erfuhr der Geist von einem neuen
        Auftrag nichts und begann ihn erst mit der nächsten Zielrunde, bis zu 10 min später)."""
        for frisch in (False, True) if key else ():
            if a := next((a for a in self.liste(frisch) if key in (a["key"], a.get("ziel"))), None):
                return a
        return None

    # -- Rang am LLM ----------------------------------------------------------
    def rang(self, skript: str | None, aufgabe=None, zweck=None, entwickelt: bool = False) -> float:
        """0–10 für die Schlange vor dem Kontingent. Eine Aufgabe zählt mit ihrem Gewicht, sonst der Zweck, sonst das Skript."""
        if isinstance(aufgabe, str) and (a := self.finde(aufgabe)):
            return 0.5 if a["pausiert"] else max(0.5, min(RANG_MAX, a["gewicht"]))
        if isinstance(zweck, str) and zweck in RANG_ZWECK:
            return RANG_ZWECK[zweck]
        name = str(skript or "").split("@")[0]
        return RANG_SKRIPT.get(name, RANG_ENTWICKELT if entwickelt else RANG_STANDARD)

    # -- Ändern ---------------------------------------------------------------
    def setzen(self, key: str, *, gewicht=None, zuerst: bool = False, vor: str | None = None, nach: str | None = None,
               automatisch: bool = False, pausiert: bool | None = None, von: str = "mensch", grund: str = "") -> dict:
        """``zuerst``: an die Spitze. ``nach``/``vor``: hinter bzw. vor diese Aufgabe (beide: dazwischen). ``automatisch``:
        von Hand gesetztes Gewicht verwerfen. ``pausiert``: anhalten bzw. weitermachen."""
        with self._lock:
            alle = self.liste(frisch=True)
            aufgabe = next((a for a in alle if key in (a["key"], a.get("ziel"))), None)
            if aufgabe is None:
                raise PrioritaetFehler("Diese Aufgabe gibt es nicht (mehr)")
            key = aufgabe["key"]
            w = dict(self._werte.get(key, {}))
            if automatisch:
                for k in ("gewicht", "von", "grund"):
                    w.pop(k, None)
            if pausiert is not None:
                w["pausiert"] = bool(pausiert)
            andere = [a for a in alle if a["key"] != key and not a["pausiert"]]
            if zuerst:
                gewicht = min(GEWICHT_MAX, max([a["gewicht"] for a in andere] + [GEWICHT["mensch"]]) + 0.2)
                self._platz_oben(andere, gewicht)
            elif vor is not None or nach is not None:
                gewicht = self._zwischen(andere, nach, vor)
            if gewicht is not None:
                if isinstance(gewicht, bool) or not isinstance(gewicht, (int, float)) or not 0 <= gewicht <= GEWICHT_MAX:
                    raise PrioritaetFehler(f"gewicht muss zwischen 0 und {GEWICHT_MAX:g} liegen")
                w.update(gewicht=round(float(gewicht), 4), von=von[:40], grund=_text(grund, 200))
            if w.get("pausiert") is not True:
                w.pop("pausiert", None)
            if w:
                self._werte[key] = {**w, "geaendert": time.time()}
            else:
                self._werte.pop(key, None)
            self._schreiben()
            return next(a for a in self.liste(frisch=True) if a["key"] == key)

    def _platz_oben(self, andere: list[dict], gewicht: float):
        """Ist oben kein Platz mehr, rückt alles Vordere ein kleines Stück nach unten."""
        if any(a["gewicht"] >= gewicht for a in andere):
            for i, a in enumerate([a for a in andere if a["gewicht"] > gewicht - 0.2]):
                self._werte[a["key"]] = {**self._werte.get(a["key"], {}), "gewicht": round(gewicht - 0.2 - 0.02 * i, 4),
                                         "von": a["gesetzt"] or "mensch"}

    def _zwischen(self, andere: list[dict], nach: str | None, vor: str | None) -> float:
        plaetze = {a["key"]: i for i, a in enumerate(andere)}
        if (nach is not None and nach not in plaetze) or (vor is not None and vor not in plaetze):
            raise PrioritaetFehler("Der Nachbar in der Liste ist nicht mehr da – bitte neu laden")
        i = plaetze[nach] + 1 if nach is not None else plaetze[vor]            # an diese Stelle
        oben = andere[i - 1]["gewicht"] if i > 0 else min(GEWICHT_MAX, andere[0]["gewicht"] + 0.4)
        unten = andere[i]["gewicht"] if i < len(andere) else max(0.0, andere[-1]["gewicht"] - 0.4)
        if oben - unten > 0.001:
            return (oben + unten) / 2
        # Gleichauf: das Untere rückt mitsamt allem, was genauso schwer ist, ein kleines Stück nach unten
        for j, a in enumerate([a for a in andere[i:] if a["gewicht"] > oben - 0.02]):
            self._werte[a["key"]] = {**self._werte.get(a["key"], {}), "gewicht": round(max(0.0, oben - 0.02 - 0.0005 * j), 4),
                                     "von": a["gesetzt"] or "mensch"}
        return max(0.0, oben - 0.01)

    def streichen(self, key: str, von: str = "mensch") -> dict:
        """Aufgabe aufgeben: nichts wird gelöscht – ein Ziel bzw. Lernauftrag geht ins Archiv, ein Vorhaben gilt als aufgegeben
        (dort lässt es sich wiederholen)."""
        with self._lock:
            a = next((a for a in self.liste(frisch=True) if a["key"] == key), None)
            if a is None:
                raise PrioritaetFehler("Diese Aufgabe gibt es nicht (mehr)")
            jetzt = time.time()
            if a["art"] == "vorhaben":
                v = self.store.mem_get(SHARED, key)
                v.update(status="aufgegeben", grund="von meinem Menschen gestrichen" if von == "mensch" else f"gestrichen ({von})",
                         erledigt=jetzt)
                self.store.mem_set(SHARED, key, v)
                if zk := a.get("ziel"):
                    self._archiv(zk, jetzt, von)
            else:
                self._archiv(key, jetzt, von)
            self._werte.pop(key, None)
            self._schreiben()
            return {"key": key, "text": a["text"], "gestrichen": True}

    def _archiv(self, key: str, jetzt: float, von: str):
        z = self.store.mem_get(SHARED, key)
        if isinstance(z, dict):
            self.store.mem_set(SHARED, f"archiv:{key}", {**z, "status": "gestrichen", "erledigt": jetzt, "gestrichen_von": von})
        self.store.mem_delete(SHARED, key)
