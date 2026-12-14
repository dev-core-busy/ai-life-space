"""Zahlen, Zeiten, Beträge und Abkürzungen als deutsche Wörter ausschreiben.

Piper macht das selbst; Pocket TTS liest nur Buchstaben zuverlässig und verstümmelt Ziffern und Zeichen.
"""

from __future__ import annotations

import re

_EINER = ("null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn fünfzehn "
          "sechzehn siebzehn achtzehn neunzehn").split()
_ZEHNER = " zehn zwanzig dreißig vierzig fünfzig sechzig siebzig achtzig neunzig".split(" ")
_MONATE = ("Januar Februar März April Mai Juni Juli August September Oktober November Dezember").split()
_MONAT = "|".join(_MONATE)

_KURZ = [(re.compile(muster), wort) for muster, wort in (
    (r"\bz\.\s?B\.", "zum Beispiel"), (r"\bd\.\s?h\.", "das heißt"), (r"\bu\.\s?a\.", "unter anderem"),
    (r"\bv\.\s?a\.", "vor allem"), (r"\bbzw\.", "beziehungsweise"), (r"\b[cC]a\.", "circa"),
    (r"\bevtl\.", "eventuell"), (r"\bggf\.", "gegebenenfalls"), (r"\binkl\.", "inklusive"), (r"\bNr\.", "Nummer"),
    (r"\bDr\.", "Doktor"), (r"\busw\.(?=\s+[a-zäöü])", "und so weiter"), (r"\busw\.", "und so weiter."),
    (r"\betc\.(?=\s+[a-zäöü])", "et cetera"), (r"\betc\.", "et cetera."), (r"\s&\s", " und "))]
_EINHEIT = {"%": "Prozent", "€": "Euro", "EUR": "Euro", "$": "Dollar", "°C": "Grad Celsius", "°": "Grad",
            "km/h": "Kilometer pro Stunde", "km": "Kilometer", "cm": "Zentimeter", "mm": "Millimeter", "m": "Meter",
            "kg": "Kilogramm", "g": "Gramm", "ms": "Millisekunden", "kWh": "Kilowattstunden", "MB": "Megabyte",
            "GB": "Gigabyte", "TB": "Terabyte", "Uhr": "Uhr"}
# Buchstabiert werden Abkürzungen ohne Vokal („LLM“) und diese; andere Großschreibung ist Betonung („NEIN“).
_BUCHSTABIERT = "AI|API|CPU|EU|GPU|IP|IT|KI|UI|URL|USA|USB"
_LAUT = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", ("A Be Ce De E Eff Ge Ha I Jott Ka Ell Emm Enn O Pe Ku Err Ess Te U "
                                               "Vau We Ix Ypsilon Zett").split()))
_ZAHL = r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?"


def _unter_tausend(n: int) -> str:
    """1 … 999, endet bei einer Eins auf „ein“ (für „eintausend“, „einundzwanzig“)."""
    out = ""
    if n >= 100:
        out, n = _unter_tausend(n // 100) + "hundert", n % 100
    if n == 1:
        return out + "ein"
    if n >= 20:
        zehner, einer = _ZEHNER[n // 10], n % 10
        return out + (_unter_tausend(einer) + "und" if einer else "") + zehner
    return out + (_EINER[n] if n else "")


def zahlwort(n: int) -> str:
    if n == 0:
        return "null"
    if n < 0:
        return "minus " + zahlwort(-n)
    teile = []
    for wert, eins, viele in ((10**9, "eine Milliarde", "Milliarden"), (10**6, "eine Million", "Millionen")):
        if n >= wert:
            anzahl, n = divmod(n, wert)
            teile.append(eins if anzahl == 1 else f"{zahlwort(anzahl)} {viele}")
    rest = ""
    if n >= 1000:
        rest, n = _unter_tausend(n // 1000) + "tausend", n % 1000
    if n:
        rest += _unter_tausend(n)
        if n % 100 == 1:
            rest += "s"
    return " ".join(teile + ([rest] if rest else []))


def _jahr(n: int) -> str:
    if 1100 <= n < 2000:
        return _unter_tausend(n // 100) + "hundert" + (zahlwort(n % 100) if n % 100 else "")
    return zahlwort(n)


def _ordnung(n: int) -> str:
    """Stamm der Ordnungszahl: „dritt“, „vierzehnt“, „zwanzigst“."""
    sonder = {1: "erst", 3: "dritt", 7: "siebt", 8: "acht"}
    return sonder.get(n) or zahlwort(n) + ("t" if n < 20 else "st")


def _einzeln(ziffern: str) -> str:
    return " ".join(_EINER[int(z)] for z in ziffern)


def _zahl(text: str) -> str:
    """Deutsche Schreibweise: Punkt trennt Tausender, Komma die Nachkommastellen."""
    ganz, _, nach = text.partition(",")
    tausender, ganz = "." in ganz, ganz.replace(".", "")
    if len(ganz) > 12 or (len(ganz) > 1 and ganz[0] == "0"):      # Rufnummer, Kennung
        wort = _einzeln(ganz)
    else:
        wort = _jahr(int(ganz)) if len(ganz) == 4 and not tausender and not nach else zahlwort(int(ganz))
    return wort + (f" Komma {_einzeln(nach)}" if nach else "")


def _vor_einheit(wort: str) -> str:
    return "ein" if wort == "eins" else wort


def _uhrzeit(m: re.Match) -> str:
    stunde, minute = int(m[1]), int(m[2])
    return _vor_einheit(zahlwort(stunde)) + " Uhr" + (f" {zahlwort(minute)}" if minute else "")


def _datum(m: re.Match) -> str:
    davor, tag, monat, jahr = m[1] or "", int(m[2]), m[3], m[4]
    if monat.isdigit():
        if not 1 <= int(monat) <= 12:
            return m[0]
        monat = _MONATE[int(monat) - 1]
    if not 1 <= tag <= 31:
        return m[0]
    wort = davor.strip().lower()
    endung = "e" if wort == "der" else "en" if wort else "er"
    if jahr and len(jahr) == 2:
        jahr = "20" + jahr
    satzende = "." if m[0].endswith(".") and m.end() == len(m.string) else ""      # „… am 3.5.“
    return f"{davor}{_ordnung(tag)}{endung} {monat}" + (f" {_jahr(int(jahr))}" if jahr else "") + satzende


def _betrag(m: re.Match) -> str:
    waehrung = _EINHEIT[m[3]]
    cent = int(m[2])
    return f"{_vor_einheit(_zahl(m[1]))} {waehrung}" + (f" {zahlwort(cent)}" if cent else "")


_DAVOR = r"(\b(?:[Aa]m|[Vv]om|[Zz]um|[Bb]is|[Dd]em|[Dd]en|[Dd]er|[Ss]eit|[Aa]b)\s+)?"
_REGELN = (
    (re.compile(_DAVOR + r"\b(\d{1,2})\.\s?(\d{1,2})\.(?:\s?(\d{4}|\d{2})\b)?(?![\d.])"), _datum),
    (re.compile(_DAVOR + rf"\b(\d{{1,2}})\.\s?({_MONAT})\b(?:\s+(\d{{4}})\b)?"), _datum),
    (re.compile(r"\b([01]?\d|2[0-4]):([0-5]\d)\b(?:\s*Uhr\b)?(?!:)"), _uhrzeit),
    (re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d+),(\d{2})\s?(€|EUR\b|\$)"), _betrag),
    # Bereiche: „3–5“, „10-20 %“
    (re.compile(r"(?<=\d)\s?[–-]\s?(?=\d)"), lambda m: " bis "),
    (re.compile(r"(?<![\w)])[-−](?=\d)"), lambda m: "minus "),
    # Versionen und englische Dezimalpunkte: „0.11.3“, „0.9“ (nicht „1.000“)
    (re.compile(r"(?<![\d.,])(?!\d{1,3}(?:\.\d{3})+(?![\d.]))\d+(?:\.\d+)+(?![\d])"),
     lambda m: " Punkt ".join(_zahl(t) for t in m[0].split("."))),
    (re.compile(rf"({_ZAHL})\s?({'|'.join(sorted(map(re.escape, _EINHEIT), key=len, reverse=True))})(?!\w)"),
     lambda m: f"{_vor_einheit(_zahl(m[1]))} {_EINHEIT[m[2]]}"),
    (re.compile(rf"(?<=[A-Za-zÄÖÜäöüß])(?:{_ZAHL})"), lambda m: " " + _zahl(m[0])),          # „MP3“
    (re.compile(_ZAHL), lambda m: _zahl(m[0])),
    (re.compile(rf"\b(?:{_BUCHSTABIERT}|[B-DF-HJ-NP-TV-XZ]{{2,5}})\b"), lambda m: "-".join(_LAUT[b] for b in m[0])),
    (re.compile(r"\s?%"), lambda m: " Prozent"),
    (re.compile(r"\s?€"), lambda m: " Euro"),
)


def ausschreiben(text: str) -> str:
    for muster, wort in _KURZ:
        text = muster.sub(wort, text)
    for muster, ersatz in _REGELN:
        text = muster.sub(ersatz, text)
    return text
