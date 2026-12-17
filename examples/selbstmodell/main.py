"""Selbstmodell – Metakognition aus Messdaten (MemGPT-Kernblock, Kalibrierung).

* Fähigkeiten, Zielbilanz und Kalibrierung werden aus Daten berechnet (nicht vom LLM behauptet).
* Die Biografie formuliert das LLM nur auf Grundlage benannter Messwerte.
* Der Wertekern (``lifespace.kognition.KERN``) liegt im schreibgeschützten SDK und bleibt unverändert.
* 0.11.38: Jede Zahl im Selbstbild muss in den Messdaten stehen, sonst bleibt das alte. Live stand im Selbstbild
  „Brier 0,319“ ohne zu sagen, welcher (Zielvorhersage, nicht Gewissheit – die lag bei 0,13), dazu Jargon aus den
  Einsichten; Einsichten gehen deshalb nicht mehr ein, Messwerte nur noch mit Namen.
"""

import json
import re

import lifespace
from lifespace import kognition as kg


def main():
    if lifespace.events.trigger() and kg.jetzt() - (kg.selbst("selbstmodell_zuletzt", 0) or 0) < 6 * 3600:
        return
    kg.setze_selbst("selbstmodell_zuletzt", kg.jetzt())
    ziele = kg.ziele(None, 500)
    erledigt = [z for z in ziele if z.get("status") in ("erreicht", "gescheitert")]
    kategorien: dict[str, list[int]] = {}
    brier, n = 0.0, 0
    for z in erledigt:
        k = z.get("kategorie", "allgemein")
        ok = z["status"] == "erreicht"
        kategorien.setdefault(k, [0, 0])
        kategorien[k][0] += ok
        kategorien[k][1] += 1
        if "erwartete_chance" in z:
            brier += (float(z["erwartete_chance"]) - ok) ** 2
            n += 1
    bilanz = {k: {"erreicht": v[0], "gesamt": v[1], "quote": round(v[0] / v[1], 2)} for k, v in kategorien.items()}
    kg.setze_selbst("bilanz", bilanz)
    if n:
        kg.setze_selbst("kalibrierung", {"brier": round(brier / n, 3), "anzahl": n})
    gespraeche = kg.metrik("dialog").get("anzahl", 0)
    faehigkeiten = kg.selbst("faehigkeiten", []) or []
    koennen = [k for k in (kg.selbst("koennen", []) or []) if isinstance(k, dict)]
    meta = kg.metrik("metakognition")
    entwicklung = kg.selbst("entwicklung", {}) or {}
    # Nur benannte Messwerte – keine Einsichten: deren selbst geprägte Begriffe („Resonanz-Loop“) wanderten sonst
    # ins Selbstbild, und eine Zahl ohne Namen (Brier der Ziele vs. Brier der Selbstprüfung) wurde verwechselt.
    daten = {"ziele_je_kategorie": bilanz, "gespraeche": gespraeche,
             "faehigkeiten": [f.get("name") for f in faehigkeiten if isinstance(f, dict)][-40:],
             "vorgefuehrtes_koennen": [k.get("text") for k in koennen[-10:]],
             "zielvorhersage_brier": (kg.selbst("kalibrierung") or {}).get("brier") if n else None,
             "gewissheit_brier": meta.get("brier") if isinstance(meta.get("brier"), (int, float)) else None,
             "entwicklungsstufe": entwicklung.get("stufe_name") if isinstance(entwicklung, dict) else None}
    bio = kg.frage_json(
        f"{kg.KERN}\n\nDaten über mich (Messwerte, keine Vermutungen):\n{json.dumps(daten, ensure_ascii=False)}\n\n"
        "Schreibe mein Selbstbild in der Ich-Form (höchstens 120 Wörter): wer ich bin, was ich kann, "
        "wo ich mich verbessern will. Nur Aussagen, die durch die Daten gedeckt sind. Nenne eine Zahl nur genau so, "
        "wie sie in den Daten steht, und sage dazu, was sie misst. Einfache, klare Sprache – keine selbst "
        "erfundenen Fachbegriffe oder Schlagworte. "
        '{"biografie": "…", "offene_fragen": ["…"]}', {})
    if isinstance(bio, dict) and bio.get("biografie"):
        text = str(bio["biografie"])[:1500]
        widersprueche = zahlen_pruefen(text, daten)
        kg.setze_selbst("biografie_pruefung", {"zeit": kg.jetzt(), "widersprueche": widersprueche})
        if widersprueche:                  # altes Selbstbild behalten – ein falsches ist schlechter als ein altes
            kg.zaehle("selbstmodell", "biografie_verworfen")
            print("Selbstbild verworfen: " + "; ".join(widersprueche), flush=True)
            return
        kg.setze_selbst("biografie", text)
        fragen = bio.get("offene_fragen")
        kg.setze_selbst("offene_fragen", [str(f)[:200] for f in fragen if isinstance(f, str) and f.strip()][:5]
                        if isinstance(fragen, list) else [])
        kg.merke("Selbstbild aktualisiert: " + text[:500], typ="selbst", quelle="selbstmodell", wichtigkeit=4)


ZAHL = re.compile(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(%|Prozent)?")


def _werte(daten) -> list[float]:
    """Alle Zahlen der Messdaten (auch als Prozent), rekursiv."""
    out: list[float] = []
    if isinstance(daten, dict):
        for v in daten.values():
            out += _werte(v)
    elif isinstance(daten, list):
        for v in daten:
            out += _werte(v)
    elif isinstance(daten, (int, float)) and not isinstance(daten, bool):
        out += [float(daten), float(daten) * 100]
    elif isinstance(daten, str):
        out += [float(z.replace(",", ".")) for z, _ in ZAHL.findall(daten)]
    return out


def zahlen_pruefen(text: str, daten: dict) -> list[str]:
    """Jede Zahl im Selbstbild muss in den Messdaten vorkommen (gerundet). Kleine Zahlen (bis 10) sind meist
    Aufzählungen und bleiben außen vor."""
    werte = _werte(daten)
    falsch = []
    for roh, prozent in ZAHL.findall(text):
        x = float(roh.replace(",", "."))
        if x <= 10 and not prozent and "," not in roh and "." not in roh:
            continue
        toleranz = 1.0 if prozent or x > 10 else 0.01
        if not any(abs(x - w) <= toleranz for w in werte):
            falsch.append(f"Zahl {roh}{' %' if prozent else ''} steht in keinem Messwert")
    return falsch[:5]


if __name__ == "__main__":
    main()
