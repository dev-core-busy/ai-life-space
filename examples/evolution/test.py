"""Bewertung der Strategie (für Selbständerungen gesperrt) – Aufgaben und Prüfregeln liegen
unveränderlich im SDK (lifespace.bewertung)."""

import json

from lifespace.bewertung import bewerte_strategie

ergebnis = bewerte_strategie(json.load(open("strategie.json")))
print(json.dumps(ergebnis["kategorien"], ensure_ascii=False))
print(json.dumps({"messwert": ergebnis["messwert"]}))
