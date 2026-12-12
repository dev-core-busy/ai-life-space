"""Human-in-the-Loop: kritische Aktionen warten auf eine Freigabe in der Oberfläche.

Freigabepflichtig (einzeln abschaltbar, global per ``[freigabe] aktiv``):
  * ``selbstaenderung`` – Übernahme einer bestandenen Selbständerung eines Skripts
  * ``neue_domain``     – erstmaliger Aufruf einer Domain, die noch kein Urteil hat

Ohne Entscheidung innerhalb von ``timeout_s`` gilt die Anfrage als abgelehnt.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from dataclasses import dataclass, field


@dataclass
class FreigabeConfig:
    aktiv: bool = False
    selbstaenderung: bool = True
    neue_domain: bool = True
    timeout_s: int = 600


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

    def view(self) -> dict:
        return {k: getattr(self, k) for k in ("id", "art", "skript", "titel", "details", "ts", "status",
                                              "notiz", "entschieden")}


class ApprovalManager:
    def __init__(self, cfg: FreigabeConfig, publish=None):
        self.cfg = cfg
        self.publish = publish            # async (topic, data)
        self._ids = itertools.count(1)
        self.items: dict[int, Approval] = {}

    def required(self, art: str) -> bool:
        return self.cfg.aktiv and bool(getattr(self.cfg, art, False))

    async def _emit(self, topic, data):
        if self.publish:
            await self.publish(topic, data)

    async def request(self, art: str, skript: str | None, titel: str, details: dict) -> str:
        """Wartet auf die Entscheidung. Rückgabe: Notiz; ApprovalDenied bei Ablehnung/Ablauf."""
        a = Approval(next(self._ids), art, skript, titel, details,
                     future=asyncio.get_running_loop().create_future())
        self.items[a.id] = a
        self._trim()
        await self._emit("freigabe.angefragt", {"id": a.id, "art": art, "skript": skript, "titel": titel})
        try:
            erlaubt, notiz = await asyncio.wait_for(asyncio.shield(a.future), self.cfg.timeout_s)
        except asyncio.TimeoutError:
            a.status, a.entschieden = "abgelaufen", time.time()
            await self._emit("freigabe.entschieden", {"id": a.id, "status": a.status})
            raise ApprovalDenied(f"Keine Freigabe innerhalb von {self.cfg.timeout_s} s")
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
