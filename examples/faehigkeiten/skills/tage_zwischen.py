BESCHREIBUNG = "Berechnet die Anzahl Tage zwischen zwei Daten (Format JJJJ-MM-TT)."


def ausfuehren(von: str = "", bis: str = "") -> dict:
    from datetime import date
    a, b = date.fromisoformat(von), date.fromisoformat(bis)
    return {"tage": (b - a).days}


def test():
    assert ausfuehren(von="2026-01-01", bis="2026-12-31")["tage"] == 364
    assert ausfuehren(von="2026-03-01", bis="2026-02-28")["tage"] == -1
