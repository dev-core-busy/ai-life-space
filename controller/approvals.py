"""Human-in-the-Loop: kritische Aktionen warten auf eine Freigabe in der Oberfläche.

Freigabepflichtig (einzeln abschaltbar, global per ``[freigabe] aktiv``):
  * ``selbstaenderung`` – Übernahme einer bestandenen Selbständerung eines Skripts
  * ``neue_domain``     – erstmaliger Aufruf einer Domain, die noch kein Urteil hat

Ist ein Mensch in Reichweite (Chat oder Mikrofon in den letzten ``anwesend_s``), fragt der Controller
aktiv im Chat; „ja“/„nein“ im Chat oder per Sprache entscheidet (``antwort_aus_text``). Solange jemand
anwesend ist, läuft keine Frist ab. Ohne Anwesenheit gilt eine Anfrage nach ``timeout_s`` als abgelehnt –
außer wichtige Arten (``OHNE_ABLAUF``, Selbständerungen): die warten immer auf eine Entscheidung – wer sie
nicht abwarten will, schaltet ihre Freigabepflicht ab.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import time
from dataclasses import dataclass, field, fields


@dataclass
class FreigabeConfig:
    aktiv: bool = False
    selbstaenderung: bool = True
    neue_domain: bool = True
    timeout_s: int = 600
    anwesend_s: int = 600                 # so lange nach dem letzten Chat/Sprachkontakt gilt ein Mensch als da
    max_warten_h: int = 72                # Obergrenze auch für Anfragen ohne Ablauf

    @classmethod
    def aus_raw(cls, raw: dict) -> "FreigabeConfig":
        """Unbekannte Schlüssel (z. B. das frühere ``selbstaenderung_ohne_ablauf``) werden ignoriert."""
        namen = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (raw or {}).items() if k in namen})


# Wichtige Fragen: laufen ohne Anwesenheit nicht nach ``timeout_s`` ab, sondern warten (bis ``max_warten_h``).
OHNE_ABLAUF = frozenset({"selbstaenderung"})


JA = re.compile(r"^\s*(ja|jawohl|jo|ok(ay)?|klar|gerne?|erlaub\w*|genehmig\w*|einverstanden|mach( das)?|freigeben)\b"
                r"(?:\D*(\d+))?", re.IGNORECASE)
NEIN = re.compile(r"^\s*(nein|ne|nö|nicht|ablehn\w*|verbiet\w*|stopp?|lieber nicht)\b(?:\D*(\d+))?", re.IGNORECASE)


class ApprovalDenied(Exception):
    pass


@dataclass
class Approval:
    id: int
    art: str
    skript: str | None
    titel: str
    details: dict
    ts: float = field(default_factory=time.time)
    status: str = "offen"            # offen | erlaubt | abgelehnt | abgelaufen
    notiz: str = ""
    entschieden: float | None = None
    future: asyncio.Future | None = None
    gefragt: bool = False            # aktiv im Chat nachgefragt

    def view(self) -> dict:
        return {k: getattr(self, k) for k in ("id", "art", "skript", "titel", "details", "ts", "status",
                                              "notiz", "entschieden")}


class ApprovalManager:
    def __init__(self, cfg: FreigabeConfig, publish=None):
        self.cfg = cfg
        self.publish = publish            # async (topic, data)
        self.letzter_kontakt = 0.0        # Zeit des letzten Chat-/Sprachkontakts eines Menschen
        self._ids = itertools.count(1)
        self.items: dict[int, Approval] = {}

    def required(self, art: str) -> bool:
        return self.cfg.aktiv and bool(getattr(self.cfg, art, False))

    async def _emit(self, topic, data):
        if self.publish:
            await self.publish(topic, data)

    def kontakt(self):
        """Ein Mensch hat gerade geschrieben oder gesprochen."""
        self.letzter_kontakt = time.time()

    def anwesend(self) -> bool:
        return time.time() - self.letzter_kontakt < self.cfg.anwesend_s

    def ohne_ablauf(self, art: str) -> bool:
        return art in OHNE_ABLAUF

    async def _nachfragen(self, a: Approval):
        a.gefragt = True
        await self._emit("dialog.antwort", {
            "text": f"Ich brauche deine Freigabe (Nr. {a.id}): {a.titel}. Darf ich? Antworte mit „ja“ oder „nein“.",
            "an": "mensch", "freigabe": a.id, "anteil_geist": None})

    async def request(self, art: str, skript: str | None, titel: str, details: dict) -> str:
        """Wartet auf die Entscheidung. Rückgabe: Notiz; ApprovalDenied bei Ablehnung/Ablauf."""
        a = Approval(next(self._ids), art, skript, titel, details,
                     future=asyncio.get_running_loop().create_future())
        self.items[a.id] = a
        self._trim()
        await self._emit("freigabe.angefragt", {"id": a.id, "art": art, "skript": skript, "titel": titel})
        if self.anwesend():
            await self._nachfragen(a)
        ende_max = time.time() + self.cfg.max_warten_h * 3600
        frist = time.time() + self.cfg.timeout_s
        while True:
            warte = max(0.1, min(frist, ende_max) - time.time())
            try:
                erlaubt, notiz = await asyncio.wait_for(asyncio.shield(a.future), warte)
                break
            except asyncio.TimeoutError:
                pass
            jetzt = time.time()
            if jetzt < ende_max and (self.ohne_ablauf(art) or self.anwesend()):
                if self.anwesend() and not a.gefragt:
                    await self._nachfragen(a)          # jemand ist inzwischen da: jetzt aktiv fragen
                frist = jetzt + min(self.cfg.timeout_s, 60)   # weiter warten, regelmäßig neu prüfen
                continue
            a.status, a.entschieden = "abgelaufen", jetzt
            await self._emit("freigabe.entschieden", {"id": a.id, "status": a.status})
            raise ApprovalDenied(f"Keine Freigabe innerhalb von {self.cfg.timeout_s} s"
                                 if jetzt < ende_max else f"Keine Freigabe innerhalb von {self.cfg.max_warten_h} h")
        if not erlaubt:
            raise ApprovalDenied("Von Hand abgelehnt" + (f": {notiz}" if notiz else ""))
        return notiz

    async def decide(self, approval_id: int, erlaubt: bool, notiz: str = "") -> dict:
        a = self.items.get(int(approval_id))
        if a is None:
            raise KeyError(f"Freigabe {approval_id} gibt es nicht")
        if a.status != "offen":
            raise ValueError(f"Freigabe {approval_id} ist bereits {a.status}")
        a.status = "erlaubt" if erlaubt else "abgelehnt"
        a.notiz, a.entschieden = notiz, time.time()
        if a.future and not a.future.done():
            a.future.set_result((erlaubt, notiz))
        await self._emit("freigabe.entschieden", {"id": a.id, "status": a.status})
        return a.view()

    async def antwort_aus_text(self, text: str, quelle: str) -> dict | None:
        """„ja“/„nein“ (optional mit Nummer) auf eine im Chat gestellte Freigabefrage. Ohne Nummer gilt
        die zuletzt gestellte. None, wenn der Text keine solche Antwort ist."""
        offen = [a for a in self.items.values() if a.status == "offen" and a.gefragt]
        if not offen:
            return None
        for muster, erlaubt in ((JA, True), (NEIN, False)):
            m = muster.match(text or "")
            if not m:
                continue
            nr = m.groups()[-1]
            ziel = next((a for a in offen if str(a.id) == nr), None) if nr else max(offen, key=lambda a: a.id)
            if ziel is None:
                return None
            if len((text or "").split()) > 8 and not nr:
                return None                    # ein langer Satz, der zufällig mit „ja“ beginnt, ist keine Freigabe
            return await self.decide(ziel.id, erlaubt, f"per {quelle}")
        return None

    def pending(self) -> list[dict]:
        return [a.view() for a in self.items.values() if a.status == "offen"]

    def recent(self, limit: int = 100) -> list[dict]:
        return [a.view() for a in sorted(self.items.values(), key=lambda x: -x.id)[:limit]]

    def _trim(self, keep: int = 500):
        done = [i for i, a in self.items.items() if a.status != "offen"]
        for i in sorted(done)[:-keep] if len(done) > keep else []:
            self.items.pop(i, None)

    def cancel_all(self):
        for a in self.items.values():
            if a.status == "offen" and a.future and not a.future.done():
                a.future.set_result((False, "Controller beendet"))
                a.status = "abgelehnt"
