"""Anwesenheit – wer ist da? Personen und Gesichter vor der Kamera, ohne LLM.

Dauerläufer. Fragt die Bildanalyse des Controllers (``lifespace.vision``: Personen mit YOLOX, Gesichter
mit YuNet, Gesichtsmerkmale mit SFace) im Takt von 1–3 s ab – gerechnet wird nur, wenn sich im Bild etwas
verändert hat, und die teure Personensuche nur, wenn kein Gesicht zu sehen ist (``Abfrage``). Es ordnet Gesichter bekannten Personen zu,
legt Unbekannte an, sobald sie mehrfach stabil zu sehen sind, und hält den Zustand aktuell.

Geteiltes Gedächtnis:
  gesicht:<id>   {name, merkmale: [Proben], bild (Gesicht, JPEG base64), erstellt, zuletzt, gesehen, tage, benannt}
                 Namen vergibt der Mensch (Oberfläche) oder der Geist im Gespräch – hier nie.
                 Gesichter der verbundenen Geister zählen mit: Wen ein anderer kennt, den erkennt auch dieser. Ein eigener
                 Eintrag entsteht erst, wenn die Person hier wirklich zu sehen ist (unter derselben Kennung).
  anwesenheit    {anwesend, seit, koerper, gesichter, personen: [{id, name, seit, zuletzt}], aktualisiert}
  metrik:anwesenheit  Zähler (Analysen, Gesichter, zugeordnet, mehrdeutig, neu)

Ereignisse: person.kommt {id, name, bekannt}, person.geht {id, name, dauer_s}, person.neu {id},
person.da {personen, anzahl} (höchstens minütlich, solange jemand da ist).

Dieses Skript darf sich selbst verbessern (Schwellen, Zeiten, Zuordnung). Bewertet wird eine Änderung
mit ``test.py`` (für Selbständerungen gesperrt): Zuordnung simulierter Gesichter.
"""

import time
import uuid

import lifespace
from lifespace.vision import aehnlichkeit

# ------------------------------------------------------------------ Einstellungen (selbst verbesserbar)
SCHWELLE = 0.40                 # ab dieser Ähnlichkeit: dieselbe Person (OpenCV empfiehlt 0,363)
UNBEKANNT_UNTER = 0.28          # darunter: sicher jemand anderes; dazwischen mehrdeutig → nichts lernen
MIN_GESICHT_PX = 50             # kleinere Gesichter sind zu ungenau
MIN_SCHAERFE = 25.0             # Laplace-Varianz des Gesichtsausschnitts (unscharf = Bewegung)
NEU_NACH_FUNDEN = 4             # so oft muss ein Unbekannter gesehen werden, bevor er angelegt wird
KANDIDAT_FENSTER_S = 30
PROBEN_MAX = 30                 # Merkmalsproben je Person (verschiedene Blickwinkel, Licht)
PROBE_VIELFALT = 0.80           # neue Probe nur, wenn sie sich von den vorhandenen unterscheidet
ABWESEND_S = 60                 # so lange niemand zu sehen → niemand mehr da
PERSON_WEG_S = 90               # so lange eine erkannte Person nicht zu sehen → gegangen
WIEDERKEHR_STILL_S = 300        # kommt jemand so kurz nach dem Gehen wieder: keine neue Meldung
TAKT_AKTIV_S = 1.0
TAKT_RUHIG_S = 3.0
SPAETESTENS_S = 15              # so oft wird auch ein unverändertes Bild analysiert
KOERPER_S = 10                  # Gesicht zu sehen: Personensuche (etwa zehnmal so teuer) nur so oft
DA_MELDUNG_S = 60
GLEICHES_GESICHT = 0.60         # so ähnliche Proben zweier Geister zeigen denselben Menschen, auch bei anderem Namen
UNBENANNT_VERGESSEN_TAGE = 30   # nie benannte, lange nicht gesehene Gesichter löschen (Datensparsamkeit)


def zahl(x) -> float:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else 0.0


class Zuordnung:
    """Gesichtsmerkmale → Personen. Rein rechnerisch, ohne Controller testbar."""

    def __init__(self, personen: dict | None = None):
        self.personen: dict[str, dict] = personen or {}
        self.fremde: dict[str, dict] = {}         # benannte Gesichter der verbundenen Geister: Kennung → Eintrag mit „von“
        self.gehoert_zu: dict[str, str] = {}      # Kennung eines fremden Gesichts → derselbe Mensch hier
        self._verknuepft = None
        self.kandidaten: list[dict] = []          # Unbekannte, die noch nicht angelegt sind
        self.geaendert: set[str] = set()
        self.zaehler = {"gesichter": 0, "brauchbar": 0, "zugeordnet": 0, "mehrdeutig": 0, "neu": 0}

    def _aehnlichkeit(self, merkmale: list, pid: str) -> float:
        return max((aehnlichkeit(merkmale, p) for p in self.personen[pid].get("merkmale") or []), default=-1.0)

    def uebernehmen(self, fremde: dict[str, dict]) -> dict[str, dict]:
        """Gesichter der verbundenen Geister aufnehmen. Rückgabe: Namen, die dort vergeben wurden und hier fehlen oder älter
        sind: ``{Kennung hier: {name, benannt_von, benannt}}``."""
        stand = (sorted((k, p.get("von"), p.get("name"), p.get("benannt"), len(p["merkmale"])) for k, p in fremde.items()),
                 sorted((k, p.get("name"), len(p.get("merkmale") or [])) for k, p in self.personen.items()))
        if stand == self._verknuepft:
            return {}
        self.fremde, self.gehoert_zu, namen = fremde, {}, {}
        for fid, f in fremde.items():
            name, benannt = str(f.get("name") or ""), zahl(f.get("benannt"))
            pid = fid if fid in self.personen else None
            if pid is None:
                naehe = {p: max((self._aehnlichkeit(m, p) for m in f["merkmale"]), default=-1.0) for p in self.personen}
                gleich = [p for p, s in naehe.items() if s >= SCHWELLE and self.personen[p].get("name")
                          and str(self.personen[p]["name"]).casefold() == name.casefold()]
                pid = max(gleich or [p for p, s in naehe.items() if s >= GLEICHES_GESICHT], key=naehe.get, default=None)
            if pid is None:
                continue
            self.gehoert_zu[fid] = pid
            eigen = self.personen[pid]
            if name and name != eigen.get("name") and (not eigen.get("name") or (pid == fid and benannt > zahl(eigen.get("benannt")))):
                namen[pid] = {"name": name, "benannt_von": str(f.get("von") or ""), "benannt": benannt}
                eigen.update(namen[pid])
        self._verknuepft = stand
        return namen

    def _kennenlernen(self, fid: str, jetzt: float) -> str:
        """Jemand, den bisher nur ein anderer Geist kannte, ist hier zu sehen."""
        f = self.fremde[fid]
        self.personen[fid] = {"name": str(f.get("name") or ""), "merkmale": [list(m) for m in f["merkmale"]], "bild": f.get("bild") or "",
                              "bild_guete": zahl(f.get("bild_guete")), "benannt": zahl(f.get("benannt")),
                              "benannt_von": str(f.get("von") or ""), "erstellt": jetzt, "zuletzt": jetzt, "gesehen": 0}
        self.gehoert_zu[fid] = fid
        self.geaendert.add(fid)
        return fid

    @staticmethod
    def brauchbar(g: dict) -> bool:
        return (isinstance(g.get("merkmale"), list) and len(g["merkmale"]) >= 16
                and g.get("groesse", 0) >= MIN_GESICHT_PX and g.get("schaerfe", 0) >= MIN_SCHAERFE)

    def zuordnen(self, gesichter: list[dict], jetzt: float) -> tuple[list[str], list[str]]:
        """Gibt (erkannte Personen, davon neu angelegte) zurück. Jede Person höchstens einmal je Bild."""
        self.zaehler["gesichter"] += len(gesichter)
        gut = [g for g in gesichter if self.brauchbar(g)]
        self.zaehler["brauchbar"] += len(gut)
        eigene = {(i, pid): self._aehnlichkeit(g["merkmale"], pid) for i, g in enumerate(gut) for pid in self.personen}
        werte = dict(eigene)
        for i, g in enumerate(gut):
            for fid, f in self.fremde.items():
                pid = self.gehoert_zu.get(fid, fid)
                if pid not in self.personen:          # das eigene Gegenstück wurde eben gelöscht
                    pid = fid
                werte[i, pid] = max(werte.get((i, pid), -1.0), max((aehnlichkeit(g["merkmale"], m) for m in f["merkmale"]), default=-1.0))
        vergeben_g, vergeben_p, erkannt = set(), set(), []
        for (i, pid), s in sorted(werte.items(), key=lambda kv: -kv[1]):
            if s < SCHWELLE:
                break
            if i in vergeben_g or pid in vergeben_p:
                continue
            vergeben_g.add(i)
            vergeben_p.add(pid)
            erkannt.append(pid)
            if pid not in self.personen:
                self._kennenlernen(pid, jetzt)
            self._lernen(pid, gut[i], eigene.get((i, pid), s), jetzt)
        neu = []
        self.kandidaten = [k for k in self.kandidaten if jetzt - k["letzte"] <= KANDIDAT_FENSTER_S]
        for i, g in enumerate(gut):
            if i in vergeben_g:
                continue
            naechste = max((werte[(i, pid)] if (i, pid) in werte else self._aehnlichkeit(g["merkmale"], pid)
                            for pid in {*self.personen, *(p for j, p in werte if j == i)}), default=-1.0)
            if naechste >= UNBEKANNT_UNTER:
                self.zaehler["mehrdeutig"] += 1
                continue
            if pid := self._kandidat(g, jetzt):
                neu.append(pid)
                erkannt.append(pid)
        self.zaehler["zugeordnet"] += len(vergeben_g)
        return erkannt, neu

    def _lernen(self, pid: str, g: dict, s: float, jetzt: float):
        p = self.personen[pid]
        p["zuletzt"] = jetzt
        p["gesehen"] = int(p.get("gesehen") or 0) + 1
        tag = time.strftime("%Y-%m-%d", time.localtime(jetzt))
        tage = [t for t in p.get("tage") or [] if isinstance(t, str)] if isinstance(p.get("tage"), list) else []
        if tag not in tage:                     # an welchen Tagen erkannt (Entwicklungsstufe „Wiedererkennen“)
            p["tage"] = (tage + [tag])[-60:]
            self.geaendert.add(pid)
        proben = p.setdefault("merkmale", [])
        if s < PROBE_VIELFALT and len(proben) < PROBEN_MAX:
            proben.append(g["merkmale"])
            self.geaendert.add(pid)
        if g.get("bild_base64") and g.get("groesse", 0) * g.get("schaerfe", 0) > p.get("bild_guete", 0) * 1.5:
            p["bild"], p["bild_guete"] = g["bild_base64"], g.get("groesse", 0) * g.get("schaerfe", 0)
            self.geaendert.add(pid)

    def _kandidat(self, g: dict, jetzt: float) -> str | None:
        best, beste_s = None, SCHWELLE
        for k in self.kandidaten:
            s = max(aehnlichkeit(g["merkmale"], p) for p in k["merkmale"])
            if s >= beste_s:
                best, beste_s = k, s
        if best is None:
            self.kandidaten.append({"merkmale": [g["merkmale"]], "funde": 1, "letzte": jetzt, "bild": g.get("bild_base64", ""),
                                    "guete": g.get("groesse", 0) * g.get("schaerfe", 0)})
            return None
        best["funde"] += 1
        best["letzte"] = jetzt
        if len(best["merkmale"]) < 5 and beste_s < PROBE_VIELFALT:
            best["merkmale"].append(g["merkmale"])
        if g.get("groesse", 0) * g.get("schaerfe", 0) > best["guete"] and g.get("bild_base64"):
            best["bild"], best["guete"] = g["bild_base64"], g.get("groesse", 0) * g.get("schaerfe", 0)
        if best["funde"] < NEU_NACH_FUNDEN:
            return None
        self.kandidaten.remove(best)
        pid = "p" + uuid.uuid4().hex[:8]
        self.personen[pid] = {"name": "", "merkmale": best["merkmale"], "bild": best["bild"], "bild_guete": best["guete"],
                              "erstellt": jetzt, "zuletzt": jetzt, "gesehen": best["funde"]}
        self.geaendert.add(pid)
        self.zaehler["neu"] += 1
        return pid


class Anwesenheit:
    """Kommen und Gehen mit Entprellung – rein rechnerisch, ohne Controller testbar."""

    def __init__(self):
        self.anwesend = False
        self.seit: float | None = None
        self.zuletzt_jemand = 0.0
        self.positiv = 0
        self.da: dict[str, dict] = {}          # id → {seit, zuletzt}
        self.gegangen: dict[str, float] = {}   # id → Zeitpunkt

    def schritt(self, jemand: bool, erkannt: list[str], jetzt: float) -> list[tuple[str, dict]]:
        ereignisse = []
        self.positiv = self.positiv + 1 if jemand else 0
        if jemand:
            self.zuletzt_jemand = jetzt
        if not self.anwesend and (self.positiv >= 2 or erkannt):
            self.anwesend, self.seit = True, jetzt
            if not erkannt:
                ereignisse.append(("person.kommt", {"id": None, "bekannt": False}))
        for pid in erkannt:
            if pid not in self.da:
                self.da[pid] = {"seit": jetzt, "zuletzt": jetzt}
                if pid not in self.gegangen or jetzt - self.gegangen[pid] > WIEDERKEHR_STILL_S:
                    ereignisse.append(("person.kommt", {"id": pid, "bekannt": True}))
            self.da[pid]["zuletzt"] = jetzt
        niemand = self.anwesend and jetzt - self.zuletzt_jemand > ABWESEND_S
        for pid, d in list(self.da.items()):
            if niemand or jetzt - d["zuletzt"] > PERSON_WEG_S:
                del self.da[pid]
                self.gegangen[pid] = jetzt
                ereignisse.append(("person.geht", {"id": pid, "dauer_s": int(d["zuletzt"] - d["seit"])}))
        if niemand:
            ereignisse.append(("person.geht", {"id": None, "dauer_s": int(self.zuletzt_jemand - (self.seit or jetzt))}))
            self.anwesend, self.seit = False, None
        return ereignisse


class Abfrage:
    """Was die nächste Bildanalyse leisten muss und was vom letzten Ergebnis weiter gilt – ohne Controller testbar."""

    def __init__(self):
        self.koerper = self.gesichter = 0
        self.erkannt: list[str] = []
        self.analysiert = self.koerper_ts = float("-inf")
        self.koerper_offen = True              # seit der letzten Personensuche hat sich das Bild verändert

    def parameter(self, dringend: bool, jetzt: float) -> dict:
        """``dringend``: Es ist etwas zu bestätigen (jemand taucht auf, ein Unbekannter wird gerade kennengelernt)."""
        personen = not self.gesichter or jetzt - self.koerper_ts >= KOERPER_S
        sofort = dringend or jetzt - self.analysiert >= SPAETESTENS_S or (personen and self.koerper_offen)
        return {"personen": personen, "nur_bei_aenderung": not sofort}

    def ergebnis(self, r: dict, personen: bool, erkannt: list[str], jetzt: float):
        self.analysiert, self.gesichter, self.erkannt = jetzt, len(r.get("gesichter") or []), erkannt
        if personen:
            self.koerper, self.koerper_ts = len(r.get("personen") or []), jetzt
        self.koerper_offen = not personen

    @property
    def jemand(self) -> bool:
        return bool(self.koerper or self.gesichter)


# ------------------------------------------------------------------ Gedächtnis
def laden() -> dict[str, dict]:
    out = {}
    for k in lifespace.memory.keys("gesicht:", geteilt=True):
        p = lifespace.memory.get(k, None, geteilt=True)
        if isinstance(p, dict) and isinstance(p.get("merkmale"), list):
            out[k.split(":", 1)[1]] = p
    return out


def vom_verbund() -> dict[str, dict]:
    """Benannte Gesichter der verbundenen Geister (der Controller hat sie geprüft). Unbenannte helfen hier nicht weiter."""
    try:
        liste = lifespace.verbund.gemeinsam("gesichter")
    except lifespace.LifespaceError:
        return {}
    return {str(p["id"]): p for p in liste if p.get("name") and p.get("merkmale")}


def abgleichen(zu: Zuordnung, jetzt: float):
    """Namen und Löschungen von außen (Oberfläche, Geist) übernehmen, Neue von außen aufnehmen."""
    gespeichert = laden()
    for pid in list(zu.personen):
        if pid not in gespeichert and pid not in zu.geaendert:
            del zu.personen[pid]                       # von außen gelöscht
    for pid, p in gespeichert.items():
        if pid in zu.personen:
            name_uebernehmen(zu.personen[pid], p)
        else:
            zu.personen[pid] = p
    for pid, name in zu.uebernehmen(vom_verbund()).items():
        if pid in gespeichert:
            lifespace.memory.set(f"gesicht:{pid}", {**gespeichert[pid], **name}, geteilt=True)
    grenze = jetzt - UNBENANNT_VERGESSEN_TAGE * 86400
    for pid, p in list(zu.personen.items()):
        if not p.get("name") and float(p.get("zuletzt") or 0) < grenze:
            lifespace.memory.delete(f"gesicht:{pid}", geteilt=True)
            del zu.personen[pid]


def name_uebernehmen(p: dict, von: dict):
    p["name"] = str(von.get("name") or "")
    for feld in ("benannt", "benannt_von"):
        if feld in von:
            p[feld] = von[feld]


def speichern(zu: Zuordnung, gespeichert: dict[str, float], jetzt: float):
    """Geänderte Personen schreiben; reine Sichtungen höchstens minütlich. Den Namen nie überschreiben."""
    for pid, p in list(zu.personen.items()):
        if pid not in zu.geaendert and jetzt - gespeichert.get(pid, 0) < 60:
            continue
        if pid not in zu.geaendert and float(p.get("zuletzt") or 0) <= gespeichert.get(pid, 0):
            continue
        key = f"gesicht:{pid}"
        vorhanden = lifespace.memory.get(key, None, geteilt=True)
        if vorhanden is None and pid in gespeichert:         # eine von einem anderen Geist übernommene Kennung ist hier noch neu
            del zu.personen[pid]                       # inzwischen gelöscht
            zu.fremde.pop(pid, None)
            zu.geaendert.discard(pid)
            continue
        if isinstance(vorhanden, dict):
            name_uebernehmen(p, vorhanden)
        lifespace.memory.set(key, p, geteilt=True)
        gespeichert[pid] = jetzt
        zu.geaendert.discard(pid)


def name(zu: Zuordnung, pid) -> str:
    return str((zu.personen.get(pid) or {}).get("name") or "") if pid else ""


def main():
    zu = Zuordnung(laden())
    an, ab = Anwesenheit(), Abfrage()
    gespeichert = {pid: time.time() for pid in zu.personen}
    letzte_ladung = letzte_da = letzter_zustand = letzte_metrik = 0.0
    zustand_alt = None
    pause, fehler_alt = 5.0, ""
    print(f"Anwesenheit bereit – {len(zu.personen)} bekannte Gesichter.", flush=True)
    while True:
        frage = ab.parameter(bool(zu.kandidaten) or (an.positiv > 0 and not an.anwesend), time.time())
        try:
            r = lifespace.vision.analysieren(**frage)
        except lifespace.LifespaceError as exc:
            ab = Abfrage()                             # nach einer Lücke gilt das letzte Ergebnis nicht weiter
            if exc.message != fehler_alt:
                print(f"Bildanalyse nicht verfügbar: {exc.message}", flush=True)
                fehler_alt = exc.message
            time.sleep(pause)
            pause = min(pause * 2, 300)
            continue
        if fehler_alt:
            print("Bildanalyse läuft wieder.", flush=True)
        pause, fehler_alt = 5.0, ""
        jetzt = time.time()
        try:
            if jetzt - letzte_ladung > 30:
                abgleichen(zu, jetzt)
                letzte_ladung = jetzt
            neu = []
            if not r.get("unveraendert"):
                erkannt, neu = zu.zuordnen(r.get("gesichter") or [], jetzt)
                ab.ergebnis(r, frage["personen"], erkannt, jetzt)
            speichern(zu, gespeichert, jetzt)
            for pid in neu:
                lifespace.events.publish("person.neu", {"id": pid})
            for topic, daten in an.schritt(ab.jemand, ab.erkannt, jetzt):
                lifespace.events.publish(topic, {**daten, "name": name(zu, daten.get("id"))})
            personen = [{"id": pid, "name": name(zu, pid), "seit": d["seit"], "zuletzt": d["zuletzt"]}
                        for pid, d in an.da.items()]
            zustand = {"anwesend": an.anwesend, "seit": an.seit, "koerper": ab.koerper, "gesichter": ab.gesichter,
                       "personen": personen}
            vergleich = {**zustand, "personen": [(p["id"], p["name"]) for p in personen]}
            if vergleich != zustand_alt or jetzt - letzter_zustand > 10:
                lifespace.memory.set("anwesenheit", {**zustand, "aktualisiert": jetzt}, geteilt=True)
                zustand_alt, letzter_zustand = vergleich, jetzt
            if an.anwesend and jetzt - letzte_da > DA_MELDUNG_S:
                lifespace.events.publish("person.da", {"personen": personen, "anzahl": max(ab.koerper, ab.gesichter)})
                letzte_da = jetzt
            if jetzt - letzte_metrik > 60:
                lifespace.memory.set("metrik:anwesenheit", {**zu.zaehler, "bekannt": len(zu.personen),
                                                            "geaendert": jetzt}, geteilt=True)
                letzte_metrik = jetzt
        except lifespace.LifespaceError as exc:
            print(f"Fehler: {exc.message}", flush=True)
        time.sleep(TAKT_AKTIV_S if an.anwesend else TAKT_RUHIG_S)


if __name__ == "__main__":
    main()
