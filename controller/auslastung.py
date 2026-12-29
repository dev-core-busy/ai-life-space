"""CPU-Auslastung und wie stark der Geist beschäftigt ist – für die Kachel auf dem Dashboard.

Gemessen alle ``INTERVALL_S`` und nur im Arbeitsspeicher (``FENSTER_S``):

- ``gesamt``: CPU der ganzen Installation in Prozent aller verfügbaren Kerne. Im Container aus der eigenen cgroup
  (``cpu.stat``, enthält Controller, Hilfsprozesse und alle Skripte), sonst aus ``/proc/stat`` (ganzer Rechner).
- ``geist``: davon die Skripte in der Sandbox (Prozessbäume der gestarteten Skripte und Probeläufe), gleiche Einheit.
- ``denkt``: Anteil der Zeit, in der mindestens ein LLM-Aufruf eines Skripts lief. Das Denken selbst rechnet der
  LLM-Server; auf diesem Rechner kostet es kaum CPU – deshalb eine eigene Linie.

Dazu die Belegung (Kachel „Rechner“): Arbeitsspeicher des Rechners – im Container der Docker-VM bzw. des Hosts, deren Grenze
oft unter der des Containers liegt – samt dem Anteil dieser Installation (cgroup ohne wieder freigebbaren Dateicache, wie
``docker stats``) und die Laufwerke mit ``data/`` und ``life-space/``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque
from pathlib import Path

log = logging.getLogger(__name__)

INTERVALL_S = 15
FENSTER_S = 1800
TOP_MAX = 4
REST = "Controller und Übriges"          # was weder Skript noch Hilfsprozess ist: Controller, Tests einer Aktualisierung, ffmpeg …
TICK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


def kerne(cgroup: Path | None = None) -> float:
    """Verfügbare Kerne: Kontingent der cgroup (``cpu.max``), sonst die erlaubten CPUs dieses Prozesses."""
    try:
        n = float(len(os.sched_getaffinity(0)))
    except (AttributeError, OSError):
        n = float(os.cpu_count() or 1)
    if cgroup:
        try:
            quote, periode = (cgroup / "cpu.max").read_text().split()[:2]
            if quote != "max":
                n = min(n, int(quote) / int(periode))
        except (OSError, ValueError):
            pass
    return max(n, 0.01)


def eigene_cgroup(proc: Path = Path("/proc"), wurzel: Path = Path("/sys/fs/cgroup")) -> Path | None:
    """Die cgroup des Containers – nur wenn sie dem Controller allein gehört (eigener cgroup-Namensraum: Pfad „/“).
    Außerhalb eines Containers wäre es die Sitzung des Benutzers mit allem, was er sonst laufen hat."""
    try:
        for zeile in (proc / "self" / "cgroup").read_text().splitlines():
            if zeile.startswith("0::") and zeile[3:].strip() == "/" and (wurzel / "cpu.stat").is_file():
                return wurzel
    except OSError:
        pass
    return None


def cpu_zeit(cgroup: Path | None, proc: Path = Path("/proc")) -> tuple[float, float | None]:
    """(belegte CPU-Sekunden, Kapazität in CPU-Sekunden oder None = aus der Uhrzeit rechnen)."""
    if cgroup:
        for zeile in (cgroup / "cpu.stat").read_text().splitlines():
            if zeile.startswith("usage_usec "):
                return int(zeile.split()[1]) / 1e6, None
    felder = [int(x) for x in (proc / "stat").read_text().splitlines()[0].split()[1:9]]
    leerlauf = felder[3] + felder[4]                        # idle + iowait
    return (sum(felder) - leerlauf) / TICK, sum(felder) / TICK


def prozesse(proc: Path = Path("/proc")) -> dict[int, tuple[int, float]]:
    """PID → (Eltern-PID, CPU-Sekunden einschließlich beendeter, abgewarteter Kinder)."""
    out = {}
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        try:
            rest = (d / "stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue                                        # inzwischen beendet
        out[int(d.name)] = (int(rest[1]), sum(int(x) for x in rest[11:15]) / TICK)
    return out


def speicher(cgroup: Path | None, proc: Path = Path("/proc")) -> dict | None:
    """Arbeitsspeicher in Bytes: ``gesamt``/``belegt`` des Rechners (``MemAvailable`` zählt als frei), mit eigener cgroup
    ``installation`` und – wenn sie enger ist als der Rechner – ``grenze``."""
    try:
        werte = {z.split(":")[0]: int(z.split()[1]) * 1024 for z in (proc / "meminfo").read_text().splitlines()
                 if z.split(":")[0] in ("MemTotal", "MemAvailable")}
        out = {"gesamt": werte["MemTotal"], "belegt": max(0, werte["MemTotal"] - werte["MemAvailable"])}
    except (OSError, KeyError, ValueError, IndexError):
        return None
    if cgroup:
        try:
            cache = next((int(z.split()[1]) for z in (cgroup / "memory.stat").read_text().splitlines()
                          if z.startswith("inactive_file ")), 0)
            out["installation"] = max(0, int((cgroup / "memory.current").read_text()) - cache)
            grenze = (cgroup / "memory.max").read_text().strip()
            if grenze != "max" and int(grenze) < out["gesamt"]:
                out["grenze"] = int(grenze)
        except (OSError, ValueError):
            pass
    return out


def platten(pfade: dict[str, Path]) -> list[dict]:
    """Je Laufwerk (nicht je Pfad) ``name``, ``gesamt``, ``belegt``, ``frei`` in Bytes – ``frei`` wie bei ``df`` ohne die
    für root reservierten Blöcke."""
    out: dict[int, dict] = {}
    for name, pfad in pfade.items():
        try:
            geraet, v = os.stat(pfad).st_dev, os.statvfs(pfad)
        except OSError:
            continue
        if geraet in out:
            out[geraet]["name"] += f", {name}"
            continue
        gesamt = v.f_blocks * v.f_frsize
        out[geraet] = {"name": name, "gesamt": gesamt, "belegt": max(0, gesamt - v.f_bfree * v.f_frsize),
                       "frei": v.f_bavail * v.f_frsize}
    return list(out.values())


def je_wurzel(tabelle: dict[int, tuple[int, float]], wurzeln: dict[int, str]) -> dict[tuple[str, int], float]:
    """CPU-Sekunden je Prozessbaum (Name, Wurzel-PID). Beendete Kinder stecken in den Werten ihrer Eltern."""
    zuordnung: dict[int, int | None] = {}

    def wurzel(pid: int) -> int | None:
        weg = []
        while pid not in zuordnung:
            if pid in wurzeln:
                zuordnung[pid] = pid
                break
            weg.append(pid)
            eltern = tabelle.get(pid)
            if not eltern or eltern[0] <= 1 or len(weg) > 64:
                zuordnung[pid] = None
                break
            pid = eltern[0]
        for p in weg:
            zuordnung[p] = zuordnung[pid]
        return zuordnung[pid]

    summe: dict[tuple[str, int], float] = {}
    for pid, (_, sek) in tabelle.items():
        w = wurzel(pid)
        if w is not None:
            schluessel = (wurzeln[w], w)
            summe[schluessel] = summe.get(schluessel, 0.0) + sek
    return summe


class Auslastung:
    def __init__(self, wurzeln, nutzung, proc: Path = Path("/proc"), cgroup: Path | None | bool = True,
                 pfade=lambda: {}, helfer=lambda: {}):
        """``wurzeln()``: PID → Skriptname der laufenden Skripte; ``nutzung()``: die ``Nutzung`` des LLM-Dienstes
        (als Aufruf, weil der Dienst bei geänderter Konfiguration neu entsteht); ``pfade()``: Name → Verzeichnis, deren
        Laufwerke die Kachel zeigt; ``helfer()``: PID → Name der Hilfsprozesse (Innensicht, Spracherkennung …), die unter
        „am meisten“ stehen, aber nicht zum Geist zählen."""
        self._helfer = helfer
        self._pfade = pfade
        self.belegung: dict = {}
        self._wurzeln = wurzeln
        self._nutzung = nutzung
        self.proc = proc
        self.cgroup = eigene_cgroup(proc) if cgroup is True else (cgroup or None)
        self.kerne = kerne(self.cgroup)
        self.reihe: deque = deque(maxlen=FENSTER_S // INTERVALL_S + 1)
        self.top: list = []
        self._vorher: dict | None = None

    def messen(self, wurzeln: dict | None = None, nutzung=None, helfer: dict | None = None) -> dict | None:
        """Ein Messpunkt gegen den vorigen Stand (der erste setzt nur den Ausgangswert). ``wurzeln``/``nutzung``/``helfer``
        holt ``schleife`` vorab im Ereignis-Thread – die Skriptliste ändert sich dort."""
        helfer = self._helfer() if helfer is None else helfer
        wurzeln = self._wurzeln() if wurzeln is None else wurzeln
        nutzung = self._nutzung() if nutzung is None else nutzung
        jetzt = {"t": time.monotonic(), "cpu": cpu_zeit(self.cgroup, self.proc),
                 "baeume": je_wurzel(prozesse(self.proc), {**helfer, **wurzeln}), "nutzung": nutzung, "denkt": nutzung.belegt_s("geist")}
        vorher = self._vorher
        self._vorher = jetzt
        if not vorher:
            return None
        dt = jetzt["t"] - vorher["t"]
        if dt <= 0:
            return None
        (b1, k1), (b0, k0) = jetzt["cpu"], vorher["cpu"]
        kapazitaet = (k1 - k0) if k1 is not None and k0 is not None else dt * self.kerne
        if kapazitaet <= 0:
            return None
        anteil = lambda sek: max(0.0, min(100.0, sek / kapazitaet * 100))        # noqa: E731
        # nur Bäume, die es in beiden Ständen gibt: Ein beendetes Skript nimmt seine Zeit mit
        je_skript: dict[str, float] = {}
        je_helfer: dict[str, float] = {}
        for k, sek in jetzt["baeume"].items():
            if k in vorher["baeume"]:
                ziel = je_skript if k[1] in wurzeln else je_helfer
                ziel[k[0]] = ziel.get(k[0], 0.0) + max(0.0, sek - vorher["baeume"][k])
        denkt = jetzt["denkt"] - vorher["denkt"] if jetzt["nutzung"] is vorher["nutzung"] else None
        gesamt = anteil(b1 - b0)
        punkt = {"ts": time.time(), "gesamt": gesamt, "geist": min(gesamt, anteil(sum(je_skript.values()))),
                 "denkt": max(0.0, min(100.0, denkt / dt * 100)) if denkt is not None else None}
        self.reihe.append(punkt)
        rest = b1 - b0 - sum(je_skript.values()) - sum(je_helfer.values())
        self.top = sorted(((name, anteil(sek)) for name, sek in [*je_skript.items(), *je_helfer.items(), (REST, rest)]
                           if sek > 0), key=lambda x: -x[1])[:TOP_MAX]
        return punkt

    def stand(self) -> dict:
        """Für den Status: Reihe als [ts, gesamt, geist, denkt] mit einer Nachkommastelle (klein, alle 2 s gesendet)."""
        r1 = lambda v: None if v is None else round(v, 1)          # noqa: E731
        return {"kerne": round(self.kerne, 2), "quelle": "container" if self.cgroup else "rechner",
                "intervall_s": INTERVALL_S,
                "reihe": [[round(p["ts"]), r1(p["gesamt"]), r1(p["geist"]), r1(p["denkt"])] for p in self.reihe],
                "top": [[name, r1(v)] for name, v in self.top], "belegung": self.belegung}

    def belegung_messen(self) -> dict:
        self.belegung = {"ts": round(time.time()), "speicher": speicher(self.cgroup, self.proc),
                         "platten": platten(self._pfade())}
        return self.belegung

    async def schleife(self):
        while True:
            try:
                await asyncio.to_thread(self.messen, dict(self._wurzeln()), self._nutzung(), dict(self._helfer()))
            except Exception:  # noqa: BLE001 – Messung darf den Controller nie stören
                log.exception("CPU-Auslastung")
            try:
                await asyncio.to_thread(self.belegung_messen)       # statvfs eines hängenden Netzlaufwerks blockiert
            except Exception:  # noqa: BLE001
                log.exception("Speicher- und Plattenbelegung")
            await asyncio.sleep(INTERVALL_S)
