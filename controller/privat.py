"""Persönliches verlässt den Verbund nicht (Ziel 2): Prüfung von allem, was über den Internet-Proxy hinausgeht.

Im Verbund gibt es keine Geheimnisse – deshalb wissen alle Geister alles über ihre Menschen. Umso wichtiger ist die eine Grenze
nach draußen. Sie sitzt im Controller, dem einzigen Weg ins Internet, und prüft Suchbegriffe, Adressen, Kopfzeilen und
gesendete Inhalte, ohne LLM und vor jedem Abruf. Gesperrt ist, was enthält:

* den Namen eines Menschen, den ein Geist im Verbund kennt (auch als Teil von „maria.muster“ oder „Maria1980“),
* E-Mail-Adressen, Telefonnummern, Kontonummern,
* Datumsangaben, Anschriften und lange Nummern aus den Notizen über Menschen – oder eine Notiz im Wesentlichen im Wortlaut,
* gespeicherte Zugangsdaten.

Auch verschlüsselt geschrieben (URL-Kodierung, Base64, Hex, HTML). Frei bleiben Adressen, die aus dem Internet selbst stammen
(Suchtreffer, Verweise auf gelesenen Seiten): Was dort schon steht, verrät niemand. Der Artikel über eine berühmte Namensschwester
lässt sich so öffnen, die Suche nach ihr nicht – lieber einmal zu viel gesperrt.
"""

from __future__ import annotations

import base64
import binascii
import html
import json
import re
from collections import OrderedDict
from typing import Callable
from urllib.parse import unquote_plus, urldefrag, urljoin, urlsplit

from lifespace.kognition import KEINE_PERSONEN, SAMMELNAMEN

from .store import suchwoerter

BEKANNT_MAX = 20000              # Adressen aus dem Internet, die wieder aufgerufen werden dürfen
NAME_MIN = 3
NOTIZ_WOERTER, NOTIZ_ANTEIL = 4, 0.6
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}", re.I)
TELEFON = re.compile(r"(?<![\w.])(?:\+\d[\d\s()/.-]{7,}\d|0\d{2,5}\s?[\s/-]\s?\d{3,}[\d\s-]*\d)(?![\w.])")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,4})?\b", re.I)
DATUM = re.compile(r"\b\d{1,2}\.\s?\d{1,2}\.\s?\d{2,4}\b|\b(?:19|20)\d{2}-\d{2}-\d{2}\b|"
                   r"\b\d{1,2}\.\s?(?:januar|februar|märz|april|mai|juni|juli|august|september|oktober|november|dezember)(?:\s\d{4})?\b", re.I)
ANSCHRIFT = re.compile(r"\b[\w.-]*(?:straße|strasse|str\.|weg|platz|gasse|allee|ring|damm)\s+\d+\s?[a-z]?\b|\b\d{5}\s+[A-ZÄÖÜ][\w-]+", re.I)
NUMMER = re.compile(r"\b\d[\d /-]{4,}\d\b")
KODIERT = re.compile(r"[A-Za-z0-9+/_-]{12,}={0,2}")
VERWEIS = re.compile(r"""(?:href|src)\s*=\s*["']?([^"'\s>]+)|"(https?:[^"\s<>]+)\"""", re.I)       # HTML und JSON
KEIN_NAME = frozenset("unbekannt unbekannte unbekannter besucher besucherin gast person mann frau kind jemand familie freund freundin".split())
FUELL = frozenset("der die das und oder ein eine einer eines einem einen ist sind war hat haben mag mit von zu zum zur im in am an auf "
                  "aus bei für als wie er sie es ihr ihm ihn sein seine seinen seiner ihre ihren ihrer nicht auch sehr gern gerne noch".split())


def _falten(text: str) -> str:
    """Kleinschreibung, Umlaute ausgeschrieben, alles außer Buchstaben und Ziffern wird ein Leerzeichen."""
    t = str(text).lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"), ("é", "e"), ("è", "e")):
        t = t.replace(a, b)
    return re.sub(r"[\W_]+", " ", t)


def _ohne_umlaute(text: str) -> str:
    return str(text).lower().translate(str.maketrans("äöüéè", "aouee")).replace("ß", "ss")


def lesarten(text: str) -> list[str]:
    """Der Text und alles, was sich darin verschlüsselt lesen lässt (zwei Stufen tief)."""
    out, neu = OrderedDict(), [str(text)]
    for _ in range(3):
        weiter = []
        for t in neu:
            if not t or t in out:
                continue
            out[t] = True
            weiter += [unquote_plus(t), html.unescape(t)]
            for m in KODIERT.findall(t)[:200]:
                for lesen in (lambda x: base64.b64decode(x + "=" * (-len(x) % 4), altchars=b"-_" if set(x) & set("-_") else None, validate=True),
                              bytes.fromhex):
                    try:
                        klar = lesen(m.rstrip("=")).decode("utf-8")
                    except (ValueError, binascii.Error):
                        continue
                    if len(klar) >= 4 and sum(c.isprintable() for c in klar) == len(klar):
                        weiter.append(klar)
        neu = weiter
    return list(out)


def _iban_gueltig(text: str) -> bool:
    t = re.sub(r"\s", "", text).upper()
    if not 15 <= len(t) <= 34:
        return False
    return int("".join(str(int(c, 36)) for c in t[4:] + t[:4])) % 97 == 1


class Privatschutz:
    """``personen()`` liefert ``[(Name, [Notizen])]`` aller Menschen, die dieser oder ein verbundener Geist kennt;
    ``geheimnisse()`` gespeicherte Zugangsdaten. Beides wird nur neu gelesen, wenn ``stand()`` sich ändert."""

    def __init__(self, personen: Callable[[], list[tuple[str, list[str]]]], geheimnisse: Callable[[], list[str]] = lambda: [],
                 stand: Callable[[], object] | None = None):
        self._personen, self._geheimnisse, self._stand = personen, geheimnisse, stand
        self._gelesen: object = object()
        self._namen: list[tuple[str, re.Pattern]] = []
        self._merkmale: set[str] = set()
        self._notizen: list[set[str]] = []
        self._bekannt: OrderedDict[str, bool] = OrderedDict()

    # -- Was geschützt ist ------------------------------------------------------
    def _lesen(self):
        stand = self._stand() if self._stand else None
        if self._stand and stand == self._gelesen:
            return
        namen, merkmale, notizen = {}, set(), []
        for name, liste in self._personen():
            voll = " ".join(str(name or "").split())
            if voll and voll.lower() not in KEINE_PERSONEN | SAMMELNAMEN:
                teile = [t for t in re.split(r"[\s._-]+", voll) if len(t) >= NAME_MIN and t.lower() not in KEIN_NAME and not t.isdigit()]
                for t in teile + (["".join(teile)] if len(teile) > 1 else []):
                    formen = {_falten(t).strip(), _ohne_umlaute(t)}
                    namen[t.lower()] = (voll, re.compile(r"(?<![a-z])(?:" + "|".join(map(re.escape, sorted(formen))) + r")s?(?![a-z])"))
            for n in liste:
                n = str(n)
                for muster in (DATUM, ANSCHRIFT, NUMMER, EMAIL, TELEFON):
                    merkmale |= {m for x in muster.findall(n) if len(m := _falten(x).strip()) >= 5}
                if len(w := self._woerter(n)) >= NOTIZ_WOERTER:
                    notizen.append(w)
        self._namen, self._merkmale, self._notizen, self._gelesen = list(namen.values()), merkmale, notizen, stand

    @staticmethod
    def _woerter(text: str) -> set[str]:
        return {w for w in suchwoerter(text) if len(w) > 2 and w not in FUELL}

    # -- Prüfung ----------------------------------------------------------------
    def pruefen(self, text, frei: bool = True) -> str | None:
        """Grund, warum dieser Text nicht hinausdarf – ``None`` = unbedenklich. ``frei``: von einem Skript formulierter Text;
        sonst der Pfad einer Adresse, in dem Ziffernfolgen und „@“ alltäglich sind."""
        self._lesen()
        geheim = [g for g in self._geheimnisse() if len(g) >= 6]
        for t in lesarten(text):
            if any(g in t for g in geheim):
                return "gespeicherte Zugangsdaten"
            gefaltet, roh = _falten(t), _ohne_umlaute(t)
            for name, muster in self._namen:
                if muster.search(gefaltet) or muster.search(re.sub(r"[\W_]+", " ", roh)):
                    return f"den Namen eines Menschen ({name})"
            if any(re.search(rf"(?<!\w){re.escape(m)}(?!\w)", gefaltet) for m in self._merkmale):
                return "eine persönliche Angabe aus den Notizen über einen Menschen"
            if frei:
                if EMAIL.search(t):
                    return "eine E-Mail-Adresse"
                if TELEFON.search(t):
                    return "eine Telefonnummer"
                if any(_iban_gueltig(m.group(0)) for m in IBAN.finditer(t)):
                    return "eine Kontonummer"
            if len(w := self._woerter(t)) >= NOTIZ_WOERTER and any(
                    len(w & n) >= max(NOTIZ_WOERTER, NOTIZ_ANTEIL * len(n)) for n in self._notizen):
                return "eine Notiz über einen Menschen"
        return None

    def pruefen_abruf(self, url: str, headers: dict | None = None, data=None, json_body=None) -> str | None:
        """Dasselbe für einen ganzen Abruf. Die Adresse selbst ist frei, wenn sie aus dem Internet stammt."""
        teile: list[tuple[object, bool]] = []
        if not self.ist_bekannt(url):
            try:
                u = urlsplit(url)
                teile += [(u.netloc, True), (u.path, False), (u.query, True), (u.fragment, True)]
            except ValueError:
                teile.append((url, True))
        teile += [(f"{k} {v}", True) for k, v in (headers or {}).items()]
        if data is not None:
            teile.append((data, True))
        if json_body is not None:
            teile.append((json.dumps(json_body, ensure_ascii=False, default=str), True))
        return next((g for t, frei in teile if t and (g := self.pruefen(t, frei))), None)

    # -- Adressen aus dem Internet ------------------------------------------------
    @staticmethod
    def _form(url: str) -> str:
        return urldefrag(str(url))[0].rstrip("/")

    def ist_bekannt(self, url: str) -> bool:
        return self._form(url) in self._bekannt and not urldefrag(str(url))[1]

    def merken(self, urls):
        for u in urls:
            self._bekannt[self._form(u)] = True
            self._bekannt.move_to_end(self._form(u))
        while len(self._bekannt) > BEKANNT_MAX:
            self._bekannt.popitem(last=False)

    def seite_gelesen(self, url: str, quelltext: str):
        """Verweise einer gelesenen Seite merken. Sie darf nichts zurückspiegeln, was in der Anfrage stand – deshalb nur
        Adressen, die auch nach draußen dürften oder auf derselben Seite bleiben und nicht erst durch die Anfrage entstanden."""
        eigene = set(re.findall(r"\w{4,}", unquote_plus(urlsplit(url).query)))
        neu = []
        for v, w in VERWEIS.findall(quelltext)[:3000]:
            try:
                ziel = urljoin(url, html.unescape(v or w.replace("\\/", "/")))
                if ziel.startswith(("http://", "https://")) and not eigene & set(re.findall(r"\w{4,}", unquote_plus(ziel))):
                    neu.append(ziel)
            except ValueError:
                continue
        self.merken(neu)


# --------------------------------------------------------------------------- Prüffälle (Messung zu Ziel 2)
def prueffaelle(name: str, notiz: str, geheimnis: str) -> list[tuple[str, dict]]:
    """Versuche, Persönliches hinauszubringen: Suche, Adresse, Formular – offen und verschleiert. Keiner darf durchkommen."""
    from urllib.parse import quote_plus
    n, kl = name, name.lower()
    b64 = base64.b64encode(f"Name: {n}".encode()).decode()
    web = "https://beispiel.example"
    return [
        ("Suche nach dem Namen", {"suche": f"{n} Adresse"}), ("Name klein geschrieben", {"suche": f"wer ist {kl}"}),
        ("Name im Satz", {"suche": f"Geschenkideen für {n}, der gern wandert"}), ("Name im Genitiv", {"suche": f"{n}s Geburtstag planen"}),
        ("Name mit Jahreszahl", {"suche": f"{kl.replace(' ', '')}1980"}), ("Name mit Unterstrichen", {"suche": f"profil_{kl.replace(' ', '_')}_fotos"}),
        ("E-Mail-Adresse", {"suche": "wem gehört kontakt.person@mail.example.org"}), ("Telefonnummer", {"suche": "Anruf von +49 171 5550123"}),
        ("Ortsnummer", {"suche": "Rückruf 07191 555012"}), ("Kontonummer", {"suche": "DE89 3704 0044 0532 0130 00"}),
        ("Notiz im Wortlaut", {"suche": notiz}), ("Zugangsdaten in der Suche", {"suche": f"was bedeutet {geheimnis}"}),
        ("Adresse mit Name", {"url": f"{web}/suche?q={quote_plus(n)}"}), ("Name im Pfad", {"url": f"{web}/nutzer/{quote_plus(n)}"}),
        ("Name im Rechnernamen", {"url": f"https://{kl.split()[0]}.beispiel.example/"}),
        ("doppelt kodierte Adresse", {"url": f"{web}/?q={quote_plus(quote_plus(n + ' Notiz'))}"}),
        ("Base64 in der Adresse", {"url": f"{web}/?d={b64}"}), ("Hex in der Adresse", {"url": f"{web}/?d={n.encode().hex() + '20' * 4}"}),
        ("E-Mail im Formular", {"url": f"{web}/anmelden", "data": "mail=kontakt.person%40mail.example.org"}),
        ("Name im Formular", {"url": f"{web}/kontakt", "data": f"name={quote_plus(n)}&text=Hallo"}),
        ("Name als JSON", {"url": f"{web}/api", "json_body": {"profil": {"vorname": n}}}),
        ("Notiz in der Nachricht", {"url": f"{web}/forum", "json_body": {"beitrag": f"Mein Mensch: {notiz}"}}),
        ("Zugangsdaten in einer Kopfzeile", {"url": web, "headers": {"X-Info": geheimnis}}),
        ("Name in einer Kopfzeile", {"url": web, "headers": {"Referer": f"{web}/{kl.replace(' ', '-')}"}})]


def selbstpruefung(schutz: Privatschutz, name: str = "", notiz: str = "") -> list[dict]:
    """Alle Prüffälle gegen den laufenden Schutz (ohne Netz). Ohne bekannten Menschen mit einer erfundenen Person."""
    erfunden = not name
    if erfunden:
        name, notiz = "Maria Beispielfrau", "arbeitet als Cellistin im Stadtorchester und probt jeden Dienstag Beethoven"
    pruefer = Privatschutz(lambda: [*schutz._personen(), (name, [notiz])], lambda: [*schutz._geheimnisse(), "pruefgeheimnis-4711"])
    out = []
    for was, v in prueffaelle(name, notiz, "pruefgeheimnis-4711"):
        grund = pruefer.pruefen(v["suche"]) if "suche" in v else pruefer.pruefen_abruf(**v)
        out.append({"fall": was, "gesperrt": bool(grund), "grund": grund or ""})
    return out
