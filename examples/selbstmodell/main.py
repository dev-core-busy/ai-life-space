"""Selbstmodell – Metakognition aus Messdaten (MemGPT-Kernblock, Kalibrierung).

* Fähigkeiten, Zielbilanz und Kalibrierung werden aus Daten berechnet (nicht vom LLM behauptet).
* Die Biografie formuliert das LLM nur auf Grundlage dieser Daten und der Einsichten.
* Der Wertekern (``lifespace.kognition.KERN``) liegt im schreibgeschützten SDK und bleibt unverändert.
"""

import json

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
    daten = {"ziele": bilanz, "gespraeche": gespraeche, "faehigkeiten": [f.get("name") for f in faehigkeiten],
             "kalibrierung": kg.selbst("kalibrierung"), "einsichten": [e["text"] for e in kg.einsichten(8)]}
    bio = kg.frage_json(
        f"{kg.KERN}\n\nDaten über mich (Messwerte, keine Vermutungen):\n{json.dumps(daten, ensure_ascii=False)}\n\n"
        "Schreibe mein Selbstbild in der Ich-Form (höchstens 120 Wörter): wer ich bin, was ich kann, "
        "wo ich mich verbessern will. Nur Aussagen, die durch die Daten gedeckt sind. "
        '{"biografie": "…", "offene_fragen": ["…"]}', {})
    if isinstance(bio, dict) and bio.get("biografie"):
        kg.setze_selbst("biografie", str(bio["biografie"])[:1500])
        fragen = bio.get("offene_fragen")
        kg.setze_selbst("offene_fragen", [str(f)[:200] for f in fragen if isinstance(f, str) and f.strip()][:5]
                        if isinstance(fragen, list) else [])
        kg.merke("Selbstbild aktualisiert: " + str(bio["biografie"])[:500], typ="selbst", quelle="selbstmodell",
                 wichtigkeit=4)


if __name__ == "__main__":
    main()
