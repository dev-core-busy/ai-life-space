"""Anmeldung an der Weboberfläche: ein Passwort, signierte Sitzungs-Cookies.

* Passwort als scrypt-Hash in ``data/web-anmeldung.json`` (0600) zusammen mit dem
  Sitzungsschlüssel. Ein neues Passwort erzeugt einen neuen Schlüssel – alle alten
  Sitzungen enden damit.
* Benutzer ``admin``. Ist noch kein Passwort gesetzt, legt er es bei der ersten
  Anmeldung fest. Zurücksetzen: ``alsctl passwort`` über den lokalen Admin-Socket.
* Benutzer ``gast`` (0.11.44): darf alles ansehen, nichts ändern (Positivliste in ``web.py``). Ohne Passwort
  gibt es ihn nicht; das Passwort setzt der Admin. Eigener Sitzungsschlüssel – ein neues Gast-Passwort
  beendet nur die Gast-Sitzungen, ein neues Admin-Passwort beendet beide.
* Sitzung = ``<ablauf>.<hmac>`` (admin) bzw. ``g.<ablauf>.<hmac>`` (gast) im Cookie; nichts davon liegt
  auf dem Server.
* Fehlversuche werden global gebremst (unabhängig von der Absenderadresse, die hinter
  einem Proxy fälschbar wäre).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path

log = logging.getLogger("anmeldung")

SITZUNG_S = 30 * 86400
MIN_LAENGE = 8
FEHLVERSUCHE_MAX = 10          # je Fenster, danach Sperre bis zum Ende des Fensters
FEHLVERSUCHE_FENSTER_S = 600
BESTAETIGT_S = 300             # so lange darf eine Sitzung nach erneuter Passworteingabe Geheimnisse anzeigen
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
BENUTZER = "admin"
GAST = "gast"


def _hash(passwort: str, salz: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(passwort.encode(), salt=salz, n=n, r=r, p=p, dklen=32, maxmem=64 * 1024 * 1024)


def _schreiben(pfad: Path, text: str):
    pfad.parent.mkdir(parents=True, exist_ok=True)
    tmp = pfad.with_name(pfad.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, pfad)


class Anmeldung:
    def __init__(self, data_dir: Path):
        self.pfad = Path(data_dir) / "web-anmeldung.json"
        self._lock = threading.Lock()
        self._fehler: list[float] = []
        self._bestaetigt: dict[str, float] = {}   # Admin-Sitzung → Ende der Bestätigung (nur im Speicher)
        self._daten = self._laden()

    def _laden(self) -> dict:
        try:
            d = json.loads(self.pfad.read_text())
            if isinstance(d, dict) and d.get("hash") and d.get("schluessel"):
                return d
        except (OSError, ValueError):
            pass
        return {}

    # --- Passwort -------------------------------------------------------------
    @property
    def eingerichtet(self) -> bool:
        return bool(self._daten)

    @property
    def gast_eingerichtet(self) -> bool:
        return bool(self._daten.get("gast"))

    @staticmethod
    def _neu(passwort: str) -> dict:
        if not isinstance(passwort, str) or len(passwort) < MIN_LAENGE:
            raise ValueError(f"Das Passwort muss mindestens {MIN_LAENGE} Zeichen haben")
        salz = secrets.token_bytes(16)
        return {"hash": _hash(passwort, salz, **SCRYPT).hex(), "salz": salz.hex(), **SCRYPT,
                "schluessel": secrets.token_hex(32), "geaendert": int(time.time())}

    def _speichern(self, daten: dict):
        with self._lock:
            _schreiben(self.pfad, json.dumps(daten))
            self._daten = daten

    def setze_passwort(self, passwort: str):
        """Admin-Passwort. Neuer Schlüssel für beide Rollen: alle Sitzungen enden, auch die des Gastes."""
        daten = self._neu(passwort)
        if (gast := self._daten.get("gast")):
            daten["gast"] = {**gast, "schluessel": secrets.token_hex(32)}
        self._speichern(daten)
        log.info("Passwort der Weboberfläche gesetzt – alle bisherigen Sitzungen sind beendet")

    def setze_gast_passwort(self, passwort: str):
        if not self._daten:
            raise ValueError("Zuerst muss das Admin-Passwort gesetzt sein")
        self._speichern({**self._daten, "gast": self._neu(passwort)})
        log.info("Gast-Passwort gesetzt – bisherige Gast-Sitzungen sind beendet")

    def gast_entfernen(self):
        self._speichern({k: v for k, v in self._daten.items() if k != "gast"})
        log.info("Gast-Zugang entfernt")

    def pruefe_benutzer(self, benutzer) -> bool:
        return isinstance(benutzer, str) and hmac.compare_digest(benutzer.strip().lower().encode(), BENUTZER.encode())

    @staticmethod
    def _passt(d: dict | None, passwort) -> bool:
        if not d or not isinstance(passwort, str):
            return False
        try:
            ist = _hash(passwort, bytes.fromhex(d["salz"]), int(d["n"]), int(d["r"]), int(d["p"]))
        except (KeyError, ValueError, TypeError):
            return False
        return hmac.compare_digest(ist.hex(), d["hash"])

    def pruefe_passwort(self, passwort: str) -> bool:
        """Admin-Passwort."""
        return self._passt(self._daten, passwort)

    def anmelden(self, benutzer, passwort) -> str | None:
        """Rolle (``admin`` | ``gast``) bei passendem Benutzer und Passwort, sonst None."""
        if not isinstance(benutzer, str):
            return None
        name = benutzer.strip().lower().encode()      # Handytastaturen schreiben „Gast“ groß
        if hmac.compare_digest(name, BENUTZER.encode()):
            return BENUTZER if self.pruefe_passwort(passwort) else None
        if hmac.compare_digest(name, GAST.encode()):
            return GAST if self._passt(self._daten.get("gast"), passwort) else None
        return None

    # --- Sitzungen ------------------------------------------------------------
    def _sig(self, ablauf: str, rolle: str = BENUTZER) -> str:
        d = self._daten if rolle == BENUTZER else self._daten["gast"]
        return hmac.new(bytes.fromhex(d["schluessel"]), f"{rolle}:{ablauf}".encode() if rolle != BENUTZER
                        else ablauf.encode(), "sha256").hexdigest()

    def neue_sitzung(self, rolle: str = BENUTZER) -> str:
        ablauf = str(int(time.time()) + SITZUNG_S)
        return f"{ablauf}.{self._sig(ablauf)}" if rolle == BENUTZER else f"g.{ablauf}.{self._sig(ablauf, GAST)}"

    def rolle(self, wert: str | None) -> str | None:
        """Rolle einer gültigen Sitzung, sonst None."""
        if not self._daten or not isinstance(wert, str) or "." not in wert:
            return None
        rolle = BENUTZER
        if wert.startswith("g."):
            if not self.gast_eingerichtet:
                return None
            rolle, wert = GAST, wert[2:]
        ablauf, _, sig = wert.partition(".")
        if not ablauf.isdigit() or int(ablauf) < time.time():
            return None
        return rolle if hmac.compare_digest(sig, self._sig(ablauf, rolle)) else None

    def sitzung_gueltig(self, wert: str | None) -> bool:
        return self.rolle(wert) is not None

    # --- Erneute Bestätigung (gespeicherte Geheimnisse anzeigen) -----------------
    def bestaetigen(self, sitzung: str | None, passwort) -> bool:
        if self.rolle(sitzung) != BENUTZER or not self.pruefe_passwort(passwort):
            return False
        jetzt = time.time()
        with self._lock:
            self._bestaetigt = {**{s: t for s, t in self._bestaetigt.items() if t > jetzt}, sitzung: jetzt + BESTAETIGT_S}
        return True

    def ist_bestaetigt(self, sitzung: str | None) -> bool:
        return self.rolle(sitzung) == BENUTZER and self._bestaetigt.get(sitzung, 0) > time.time()

    def bestaetigung_beenden(self, sitzung: str | None):
        with self._lock:
            self._bestaetigt.pop(sitzung, None)

    # --- Bremse gegen Durchprobieren -------------------------------------------
    def gesperrt_s(self) -> int:
        """Sekunden bis zum nächsten erlaubten Versuch (0 = frei)."""
        jetzt = time.time()
        with self._lock:
            self._fehler = [t for t in self._fehler if t > jetzt - FEHLVERSUCHE_FENSTER_S]
            if len(self._fehler) < FEHLVERSUCHE_MAX:
                return 0
            return int(self._fehler[0] + FEHLVERSUCHE_FENSTER_S - jetzt) + 1

    def fehlversuch(self):
        with self._lock:
            self._fehler.append(time.time())

    def erfolg(self):
        with self._lock:
            self._fehler.clear()
