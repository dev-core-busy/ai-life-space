"""Minimaler Cron-Parser für ``zeitplan`` im Manifest (5 Felder: Minute Stunde Tag Monat Wochentag).

Unterstützt ``*``, Zahlen, Bereiche ``a-b``, Listen ``a,b`` und Schritte ``*/n`` bzw. ``a-b/n``.
Wochentag: 0–7 (0 und 7 = Sonntag). Kürzel: ``@stuendlich``/``@hourly``, ``@taeglich``/``@daily``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
_ALIASES = {"@hourly": "0 * * * *", "@stuendlich": "0 * * * *",
            "@daily": "0 0 * * *", "@taeglich": "0 0 * * *",
            "@weekly": "0 0 * * 0", "@woechentlich": "0 0 * * 0"}


class CronError(ValueError):
    pass


def _field(text: str, lo: int, hi: int) -> set[int]:
    out: set[int] = set()
    for part in text.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            if not s.isdigit() or int(s) < 1:
                raise CronError(f"Ungültiger Schritt in {text!r}")
            step = int(s)
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            x, y = part.split("-", 1)
            if not (x.isdigit() and y.isdigit()):
                raise CronError(f"Ungültiger Bereich {part!r}")
            a, b = int(x), int(y)
        elif part.isdigit():
            a = b = int(part)
        else:
            raise CronError(f"Ungültiger Wert {part!r}")
        if a < lo or b > hi or a > b:
            raise CronError(f"{part!r} liegt außerhalb von {lo}–{hi}")
        out.update(range(a, b + 1, step))
    return out


@dataclass
class Cron:
    expr: str
    minute: set[int]
    hour: set[int]
    day: set[int]
    month: set[int]
    weekday: set[int]
    day_any: bool
    weekday_any: bool

    def matches(self, t: datetime) -> bool:
        if t.minute not in self.minute or t.hour not in self.hour or t.month not in self.month:
            return False
        wd = (t.weekday() + 1) % 7  # Python: Montag=0 → Cron: Sonntag=0
        day_ok = t.day in self.day
        wd_ok = wd in self.weekday
        if self.day_any or self.weekday_any:
            return day_ok and wd_ok
        return day_ok or wd_ok      # klassische Cron-Regel: Tag ODER Wochentag


def naechster(cron: "Cron", ab: datetime, max_tage: int = 8) -> datetime | None:
    """Nächster Zeitpunkt (volle Minute) nach ``ab``, an dem der Zeitplan greift."""
    from datetime import timedelta
    t = ab.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(max_tage * 24 * 60):
        if cron.matches(t):
            return t
        t += timedelta(minutes=1)
    return None


def parse(expr: str) -> Cron:
    text = _ALIASES.get(expr.strip().lower(), expr.strip())
    fields = text.split()
    if len(fields) != 5:
        raise CronError(f"Zeitplan braucht 5 Felder (Minute Stunde Tag Monat Wochentag): {expr!r}")
    sets = [_field(f, lo, hi) for f, (lo, hi) in zip(fields, _RANGES)]
    if 7 in sets[4]:
        sets[4] = (sets[4] - {7}) | {0}
    return Cron(expr, *sets, day_any=fields[2] == "*", weekday_any=fields[4] == "*")
