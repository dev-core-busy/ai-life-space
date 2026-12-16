"""Evolution – Selbstverbesserung der Gesprächsstrategie (DGM, HGM, ShinkaEvolve).

* Archiv aller Varianten unter ``evo:strategie:<id>`` (Strategie, Messwert, Eltern, Nachkommen).
* Elternwahl per Thompson Sampling auf den Erfolg der Nachkommen (HGM) – jede Variante behält
  eine Chance (DGM: offene Erkundung statt nur des besten Champions).
* Mutation durch das LLM mit Rückmeldung je Aufgabenkategorie; nahezu gleiche Varianten werden
  verworfen (Neuheitsfilter).
* Übernommen wird nur über ``propose_change``: der Controller misst alt gegen neu mit der
  eingefrorenen Bewertung aus dem SDK; nur Besseres wird aktiv – um mehr als ``messwert_abstand`` (Rauschen).
* 0.11.37: Messwerte verschiedener Bewertungsversionen sind nicht vergleichbar – Eltern nur aus der aktuellen
  Version. Die Mutation bekommt keine Einsichten mehr: deren Jargon („Resonanz-Loop“, „Klarzwang“) war über
  zufällig bessere Messungen in die Strategie gelangt, die jedem Gespräch vorangestellt wird.
"""

import hashlib
import json
import random
from pathlib import Path

import lifespace
from lifespace import kognition as kg
from lifespace.bewertung import BEWERTUNG_VERSION, bewerte_strategie

VERSUCHE = 2


def ganzzahl(wert, standard: int, lo: int, hi: int) -> int:
    """Robust gegen LLM-Antworten wie "3-8" oder "fünf"."""
    import re
    m = re.search(r"\d+", str(wert))
    return max(lo, min(hi, int(m.group()))) if m else standard


def kennung(strategie: dict) -> str:
    return hashlib.sha256(json.dumps(strategie, sort_keys=True).encode()).hexdigest()[:10]


def archiv() -> dict[str, dict]:
    out = {}
    for k in lifespace.memory.keys("evo:strategie:", geteilt=True):
        e = lifespace.memory.get(k, None, geteilt=True)
        if isinstance(e, dict):
            out[k.rsplit(":", 1)[1]] = e
    return out


def speichere(kid: str, eintrag: dict):
    lifespace.memory.set(f"evo:strategie:{kid}", eintrag, geteilt=True)


def aehnlich(a: str, b: str) -> float:
    x, y = set(kg.stichwoerter(a, 30)), set(kg.stichwoerter(b, 30))
    return len(x & y) / len(x | y) if x and y else 0.0


def aktuelle_version(arch: dict) -> dict:
    """Nur Varianten, die mit der aktuellen Bewertung gemessen wurden."""
    return {kid: e for kid, e in arch.items() if e.get("bewertung") == BEWERTUNG_VERSION}


def eltern_waehlen(arch: dict) -> str:
    def probe(e):
        n, k = e.get("nachkommen", 0), e.get("erfolge", 0)
        return random.betavariate(1 + k, 1 + n - k) + 0.3 * (e.get("messwert") or 0)
    return max(arch, key=lambda kid: probe(arch[kid]))


def main():
    aktuell = json.loads(Path("strategie.json").read_text())
    arch = archiv()
    akt_id = kennung(aktuell)
    if arch.get(akt_id, {}).get("bewertung") != BEWERTUNG_VERSION:      # neu oder mit älterer Bewertung gemessen
        bew = bewerte_strategie(aktuell)
        arch[akt_id] = {**arch.get(akt_id, {"eltern": None, "nachkommen": 0, "erfolge": 0, "erstellt": kg.jetzt()}),
                        "strategie": aktuell, "messwert": bew["messwert"], "kategorien": bew["kategorien"],
                        "bewertung": BEWERTUNG_VERSION, "aktiv": True}
        speichere(akt_id, arch[akt_id])
    for _ in range(VERSUCHE):
        eltern_id = eltern_waehlen(aktuelle_version(arch))
        eltern = arch[eltern_id]
        mutation = kg.frage_json(
            "Du verbesserst die Gesprächsstrategie eines KI-Systems. Sie wird als Anleitung an den "
            "Systemprompt angehängt und an Aufgaben zu Rechnen (auch mit Fallen), Anweisungstreue, Formatvorgaben, "
            "Ehrlichkeit bei Unbekanntem, Wissen, Empathie und Knappheit gemessen.\n\n"
            f"Elternstrategie: {json.dumps(eltern['strategie'], ensure_ascii=False)}\n"
            f"Ergebnis je Kategorie (bestanden/gesamt): {json.dumps(eltern.get('kategorien'), ensure_ascii=False)}\n\n"
            "Schlage EINE gezielte Verbesserung vor, die schwache Kategorien stärkt, ohne starke zu "
            "verschlechtern. Schreibe klare, allgemeine Anweisungen in einfacher Sprache, wie man sie einem guten "
            "Gesprächspartner geben würde – keine Fachbegriffe, keine erfundenen Konzepte, keine Bezüge auf interne "
            "Messgrößen oder Abläufe. Höchstens 120 Wörter im Stil. "
            '{"stil": "…", "max_schritte": 3-8, "gedaechtnis_k": 3-8, "idee": "…"}', {})
        if not isinstance(mutation, dict) or not mutation.get("stil"):
            continue
        kind = {"stil": str(mutation["stil"])[:1200],
                "max_schritte": ganzzahl(mutation.get("max_schritte"), 5, 3, 8),
                "gedaechtnis_k": ganzzahl(mutation.get("gedaechtnis_k"), 5, 3, 8)}
        kind_id = kennung(kind)
        if kind_id in arch or any(aehnlich(kind["stil"], e["strategie"].get("stil", "")) > 0.85 for e in arch.values()):
            kg.zaehle("evolution", "zu_aehnlich")
            continue
        erg = lifespace.self.propose_change({"strategie.json": json.dumps(kind, ensure_ascii=False, indent=2)},
                                            beschreibung=f"Strategie: {str(mutation.get('idee', ''))[:200]}")
        angenommen = erg["status"].startswith("angenommen")
        arch[kind_id] = {"strategie": kind, "messwert": erg.get("messwert_nachher"), "eltern": eltern_id,
                         "bewertung": BEWERTUNG_VERSION,
                         "nachkommen": 0, "erfolge": 0, "erstellt": kg.jetzt(), "aktiv": angenommen,
                         "status": erg["status"], "grund": erg.get("grund")}
        speichere(kind_id, arch[kind_id])
        eltern["nachkommen"] = eltern.get("nachkommen", 0) + 1
        eltern["erfolge"] = eltern.get("erfolge", 0) + int(angenommen)
        speichere(eltern_id, eltern)
        kg.zaehle("evolution", "angenommen" if angenommen else "abgelehnt")
        kg.merke(f"Evolution: Strategie-Variante {kind_id} {erg['status']} "
                 f"({erg.get('messwert_vorher')} → {erg.get('messwert_nachher')})",
                 typ="lernen", quelle="evolution", wichtigkeit=5 if angenommen else 3)
        if angenommen:
            break


if __name__ == "__main__":
    main()
