"""Anmeldung an der Weboberfläche: ein Passwort, signierte Sitzungs-Cookies.

* Passwort als scrypt-Hash in ``data/web-anmeldung.json`` (0600) zusammen mit dem
  Sitzungsschlüssel. Ein neues Passwort erzeugt einen neuen Schlüssel – alle alten
  Sitzungen enden damit.
* Ist noch kein Passwort gesetzt, legt der Controller einen Einrichtungscode in
  ``data/web-einrichtungscode`` ab (und schreibt ihn ins Log). Nur wer ihn kennt – also
  Zugriff auf den Rechner hat –, kann im Browser das erste Passwort festlegen. Alternativ
  ``alsctl passwort`` über den lokalen Admin-Socket.
* Sitzung = ``<ablauf>.<hmac>`` im Cookie; nichts davon liegt auf dem Server.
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
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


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
        self.code_pfad = Path(data_dir) / "web-einrichtungscode"
        self._lock = threading.Lock()
        self._fehler: list[float] = []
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

    def setze_passwort(self, passwort: str):
        if not isinstance(passwort, str) or len(passwort) < MIN_LAENGE:
            raise ValueError(f"Das Passwort muss mindestens {MIN_LAENGE} Zeichen haben")
        salz = secrets.token_bytes(16)
        daten = {"hash": _hash(passwort, salz, **SCRYPT).hex(), "salz": salz.hex(), **SCRYPT,
                 "schluessel": secrets.token_hex(32), "geaendert": int(time.time())}
        with self._lock:
            _schreiben(self.pfad, json.dumps(daten))
            self._daten = daten
        self.code_pfad.unlink(missing_ok=True)
        log.info("Passwort der Weboberfläche gesetzt – alle bisherigen Sitzungen sind beendet")

    def pruefe_passwort(self, passwort: str) -> bool:
        d = self._daten
        if not d or not isinstance(passwort, str):
            return False
        try:
            ist = _hash(passwort, bytes.fromhex(d["salz"]), int(d["n"]), int(d["r"]), int(d["p"]))
        except (KeyError, ValueError):
            return False
        return hmac.compare_digest(ist.hex(), d["hash"])

    # --- Einrichtung ----------------------------------------------------------
    def einrichtungscode(self) -> str:
        """Code für das erste Passwort (nur solange keins gesetzt ist)."""
        if self.eingerichtet:
            return ""
        try:
            code = self.code_pfad.read_text().strip()
            if len(code) >= 16:
                return code
        except OSError:
            pass
        code = secrets.token_urlsafe(18)
        _schreiben(self.code_pfad, code + "\n")
        return code

    def pruefe_code(self, code: str) -> bool:
        soll = self.einrichtungscode()
        return bool(soll) and isinstance(code, str) and hmac.compare_digest(code.strip().encode(), soll.encode())

    # --- Sitzungen ------------------------------------------------------------
    def _sig(self, ablauf: str) -> str:
        return hmac.new(bytes.fromhex(self._daten["schluessel"]), ablauf.encode(), "sha256").hexdigest()

    def neue_sitzung(self) -> str:
        ablauf = str(int(time.time()) + SITZUNG_S)
        return f"{ablauf}.{self._sig(ablauf)}"

    def sitzung_gueltig(self, wert: str | None) -> bool:
        if not self._daten or not wert or "." not in wert:
            return False
        ablauf, sig = wert.split(".", 1)
        if not ablauf.isdigit() or int(ablauf) < time.time():
            return False
        return hmac.compare_digest(sig, self._sig(ablauf))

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
