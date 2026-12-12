BESCHREIBUNG = "Zählt Wörter, Sätze und Zeichen eines Textes."


def ausfuehren(text: str = "") -> dict:
    import re
    return {"woerter": len(re.findall(r"\w+", text)), "saetze": len(re.findall(r"[.!?]+", text)),
            "zeichen": len(text)}


def test():
    r = ausfuehren(text="Hallo Welt. Wie geht es?")
    assert r["woerter"] == 5
    assert r["saetze"] == 2
