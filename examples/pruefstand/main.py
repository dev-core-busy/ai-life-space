"""Prüfstand – ruft die unveränderliche Prüfung aus dem SDK auf (lifespace.indikatoren)."""

from lifespace import indikatoren

ergebnis = indikatoren.pruefen()
for name, e in ergebnis["indikatoren"].items():
    print(f"{e['stufe']:14s} {name}: {e['beleg']}")
print(f"kausal {ergebnis['kausal']} · nominell {ergebnis['nominell']} · fehlt {ergebnis['fehlt']} von {ergebnis['gesamt']}"
      f" (ausgeschlossen {ergebnis.get('ausgeschlossen', 0)})")
