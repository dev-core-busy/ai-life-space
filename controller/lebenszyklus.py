"""Lebenszyklus selbst entwickelter Skripte (0.11.36).

Früher galt eine feste Höchstzahl von 12 selbst entwickelten Skripten. Live waren 11 Plätze belegt – meist mit
nach innen gerichteten oder kaputten Skripten –, und gerade neue, nützliche Skripte aus Vorhaben hatten keinen
Platz mehr. Jetzt gilt nur eine hohe Notbremse (``[sandbox] selbst_max``, Standard 100); gepflegt wird über diesen
Lebenszyklus:

Befunde (gemessen vom Controller, nicht von Skripten gemeldet):
  kaputt       ``ABSTURZ_MAX`` Abstürze in 24 h, oder viele fehlgeschlagene Controller-Aufrufe
  unruhig      hochgerechnet mehr als ``UNRUHIG_AUFRUFE`` Controller-Aufrufe am Tag (Schleife ohne Pause)
  leer         die Startdatei enthält kein Programm
  leerlauf     als Dauerläufer eingetragen, beendet sich aber nach jedem Start gleich wieder
  wirkungslos  ``WIRKUNGSLOS_S`` lang nichts bewirkt: kein Ereignis, das ein anderes Skript empfangen hat, keine
               Ausgabe an den Menschen (``dialog.*``), kein Lautsprecher, keine Leinwand, kein Verbund, kein Skript

Ablauf: Ein Befund (frühestens ``MIN_ALTER_S`` nach Anlage, Beobachtungsbeginn oder letzter Änderung) setzt den
Status ``pruefung`` und legt das Skript seinem Entwickler (dem Geist) als Ereignis ``skript.pruefung`` vor – mit
Quelltext, Log und Befund; ohne Entscheidung erneut nach ``VORLAGE_WIEDERHOLEN_S``. Der Entwickler entscheidet
(``process.entscheiden``):
  verbessern   neue Fassung über die Selbstoptimierung (Sicherung, ggf. Test und Freigabe), Neustart,
               Status ``bewaehrung``; ist der Befund nach der Frist weg, gilt das Skript als bewährt
  archivieren  Ordner nach ``data/archiv/selbst/`` – in der Änderungsliste sichtbar und zurücknehmbar
Nach ``VERBESSERUNGEN_MAX`` Verbesserungen, die den Befund nicht beheben, archiviert der Controller selbst
(Schutz vor einer endlosen Verbesserungsschleife).
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import time
from collections import deque
from pathlib import Path

from .manifest import leeres_programm
from .sandbox import SandboxError

log = logging.getLogger(__name__)

ABSTURZ_MAX = 3                    # Abstürze in 24 h
FEHLER_MIN = 20                    # fehlgeschlagene Controller-Aufrufe …
FEHLER_ANTEIL = 0.3                # … und ihr Anteil an allen Aufrufen
UNRUHIG_AUFRUFE = 20000            # Controller-Aufrufe am Tag (hochgerechnet)
UNRUHIG_BEOBACHTET_S = 2 * 3600    # so lange muss beobachtet sein, bevor hochgerechnet wird
WIRKUNGSLOS_S = 72 * 3600
MIN_ALTER_S = 24 * 3600            # Schonfrist nach Anlage, Beobachtungsbeginn oder Verbesserung (= Bewährungsfrist)
VORLAGE_WIEDERHOLEN_S = 24 * 3600
VERBESSERUNGEN_MAX = 3
PRUEFEN_S = 3600
WIRKENDE_METHODEN = ("verbund.senden", "process.spawn")     # (Leinwände zeigt nur der Geist im Dialog – von anderen sieht sie niemand)
CODE_ZEICHEN = 20000
LOG_ZEILEN = 60


class LebenszyklusFehler(Exception):
    pass


class Lebenszyklus:
    def __init__(self, cfg, store, sandbox, optimizer, publish):
        self.cfg, self.store, self.sandbox, self.optimizer, self.publish = cfg, store, sandbox, optimizer, publish
        self.start = time.time()
        self.abstuerze: dict[str, deque] = {}
        self.aufrufe: dict[str, dict[int, list[int]]] = {}       # Skript → Stunde → [gesamt, fehler]
        self.wirkung_neu: dict[str, float] = {}                   # noch nicht gespeichert
        self._aufgaben: set[asyncio.Task] = set()

    # -- Beobachtung (vom Controller bei jedem Aufruf gemeldet) ---------------
    @staticmethod
    def _skript(script) -> str:
        return str(script or "").split("@")[0] if script and "@" not in str(script) else ""

    def aufruf(self, script, method: str, status: str):
        name = self._skript(script)
        if not name:
            return
        stunde = int(time.time() // 3600)
        eimer = self.aufrufe.setdefault(name, {})
        zaehler = eimer.setdefault(stunde, [0, 0])
        zaehler[0] += 1
        zaehler[1] += status != "ok"
        if len(eimer) > 25:
            for alt in sorted(eimer)[:-25]:
                eimer.pop(alt, None)
        if status == "ok" and method.startswith(WIRKENDE_METHODEN):
            self.wirkung(name)

    def wirkung(self, script):
        if (name := self._skript(script)):
            self.wirkung_neu[name] = time.time()

    def absturz(self, name: str):
        self.abstuerze.setdefault(name, deque(maxlen=50)).append(time.time())

    def _sichern(self):
        for name, ts in list(self.wirkung_neu.items()):
            self.store.lz_setzen(name, wirkung=ts)
        self.wirkung_neu.clear()

    # -- Befund ---------------------------------------------------------------
    def befund(self, name: str, bezug: float, wirkung: float | None, jetzt: float | None = None) -> str:
        jetzt = jetzt or time.time()
        if self.sandbox:
            try:
                datei = self.sandbox.manifest(name).einstiegspunkt
                if datei.endswith(".py") and leeres_programm((self.cfg.life_space_dir / name / datei).read_text(errors="replace")):
                    return f"leer: {datei} enthält kein Programm"
            except (OSError, SandboxError):
                pass
            if self.sandbox.leerlauf(name):
                return ("leerlauf: als Dauerläufer (autostart) eingetragen, beendet sich aber nach jedem Start gleich wieder – "
                        "besser per ausloeser auf ein Ereignis starten")
        seit = max(bezug, jetzt - 24 * 3600)
        n = sum(1 for t in self.abstuerze.get(name, ()) if t >= seit)
        if n >= ABSTURZ_MAX:
            return f"kaputt: {n} Abstürze in den letzten 24 Stunden"
        eimer = {s: z for s, z in self.aufrufe.get(name, {}).items() if (s + 1) * 3600 > seit}
        gesamt, fehler = sum(z[0] for z in eimer.values()), sum(z[1] for z in eimer.values())
        if fehler >= FEHLER_MIN and fehler >= FEHLER_ANTEIL * gesamt:
            return f"kaputt: {fehler} von {gesamt} Controller-Aufrufen fehlgeschlagen"
        beobachtet = jetzt - max(seit, self.start)
        if beobachtet >= UNRUHIG_BEOBACHTET_S and gesamt * 86400 / beobachtet > UNRUHIG_AUFRUFE:
            return (f"unruhig: etwa {round(gesamt * 86400 / beobachtet)} Controller-Aufrufe am Tag – "
                    "vermutlich eine Schleife ohne Pause")
        ruhe = jetzt - max(wirkung or 0, bezug)
        if ruhe >= WIRKUNGSLOS_S:
            return (f"wirkungslos: seit {round(ruhe / 3600)} Stunden nichts bewirkt – kein Ereignis, das ein anderes "
                    "Skript empfing, keine Ausgabe an den Menschen, Lautsprecher, Leinwand oder Verbund")
        return ""

    def _eigene(self) -> dict[str, dict]:
        return {s: h for s, h in self.store.herkunft().items()
                if h["art"] == "selbst" and (self.cfg.life_space_dir / s).is_dir()}

    def _vorlage(self, name: str, h: dict, eintrag: dict) -> dict:
        folder = self.cfg.life_space_dir / name
        dateien, rest = {}, CODE_ZEICHEN
        for p in sorted(folder.rglob("*")):
            if rest <= 0 or not p.is_file() or p.suffix not in (".py", ".yaml", ".json") or "abgeschaltet" in p.parts:
                continue
            text = p.read_text(errors="replace")[:rest]
            dateien[str(p.relative_to(folder))] = text
            rest -= len(text)
        return {"name": name, "entwickler": h.get("von"), "ziel": h.get("ziel") or "", "befund": eintrag["befund"],
                "text": f"Mein Skript {name} ist auffällig – {eintrag['befund']}",
                "verbesserungen": int(eintrag.get("verbesserungen") or 0), "verbesserungen_max": VERBESSERUNGEN_MAX,
                "dateien": dateien, "log": "\n".join(self.sandbox.tail_log(name, LOG_ZEILEN).splitlines()[-LOG_ZEILEN:])}

    async def pruefen(self, jetzt: float | None = None) -> list[dict]:
        """Eine Runde: Befunde erheben, Auffälliges vorlegen, Bewährung auswerten. Gibt die Änderungen zurück."""
        jetzt = jetzt or time.time()
        self._sichern()
        eintraege = self.store.lz_alle()
        aenderungen = []
        for name, h in self._eigene().items():
            e = eintraege.get(name) or self.store.lz_setzen(name, beobachtet=jetzt)
            if e["status"] == "archiviert":                     # zurückgeholt: neu beobachten
                e = self.store.lz_setzen(name, status="", beobachtet=jetzt, verbesserungen=0)
            if e["status"] == "pruefung":
                if jetzt - (e.get("vorgelegt") or 0) >= VORLAGE_WIEDERHOLEN_S:
                    e = self.store.lz_setzen(name, vorgelegt=jetzt)
                    await self.publish("skript.pruefung", self._vorlage(name, h, e))
                    aenderungen.append({"name": name, "status": "erneut_vorgelegt"})
                continue
            bezug = max(e["beobachtet"], e.get("geaendert") or 0, h.get("erstellt") or 0)
            if jetzt - bezug < MIN_ALTER_S:
                continue
            befund = self.befund(name, bezug, e.get("wirkung"), jetzt)
            if e["status"] == "bewaehrung":
                if not befund:
                    self.store.lz_setzen(name, status="", befund="")
                    await self.publish("skript.bewaehrt", {"name": name})
                    aenderungen.append({"name": name, "status": "bewaehrt"})
                    continue
                if int(e.get("verbesserungen") or 0) >= VERBESSERUNGEN_MAX:
                    await self.archivieren(name, f"nach {VERBESSERUNGEN_MAX} Verbesserungen weiterhin {befund}",
                                           "controller")
                    aenderungen.append({"name": name, "status": "archiviert"})
                    continue
            if befund:
                e = self.store.lz_setzen(name, status="pruefung", befund=befund, vorgelegt=jetzt)
                log.info("Skript %s zur Prüfung vorgelegt: %s", name, befund)
                await self.publish("skript.pruefung", self._vorlage(name, h, e))
                aenderungen.append({"name": name, "status": "pruefung", "befund": befund})
        return aenderungen

    async def schleife(self):
        await asyncio.sleep(600)
        while True:
            try:
                await self.pruefen()
            except Exception:  # noqa: BLE001 – die Pflege darf nie enden
                log.exception("Lebenszyklus")
            await asyncio.sleep(PRUEFEN_S)

    # -- Entscheidung des Entwicklers ----------------------------------------
    def _pruefe_entwickler(self, name: str, von: str) -> dict:
        h = self.store.herkunft().get(name)
        if not h or h["art"] != "selbst" or not (self.cfg.life_space_dir / name).is_dir():
            raise LebenszyklusFehler(f"{name!r} ist kein selbst entwickeltes Skript")
        if h.get("von") != von:
            raise LebenszyklusFehler(f"Über {name!r} entscheidet sein Entwickler ({h.get('von')})")
        return h

    async def entscheiden(self, name: str, entscheidung: str, begruendung: str, dateien, von: str) -> dict:
        self._pruefe_entwickler(name, von)
        begruendung = str(begruendung or "").strip()[:600]
        if entscheidung == "archivieren":
            return await self.archivieren(name, begruendung or "vom Entwickler archiviert", von)
        if entscheidung != "verbessern":
            raise LebenszyklusFehler("entscheidung muss „verbessern“ oder „archivieren“ sein")
        if not isinstance(dateien, dict) or not dateien:
            raise LebenszyklusFehler("Zum Verbessern fehlen die neuen Dateien")
        e = self.store.lz_alle().get(name) or {}
        beschreibung = f"Verbesserung nach Prüfung ({e.get('befund') or 'vom Entwickler'}): {begruendung}"[:500]
        # Selbstoptimierung mit Test und ggf. Freigabe kann dauern (Freigaben ohne Frist) – nicht darauf warten
        t = asyncio.create_task(self._verbessern(name, dateien, beschreibung))
        self._aufgaben.add(t)
        t.add_done_callback(self._aufgaben.discard)
        return {"name": name, "status": "eingereicht"}

    async def _verbessern(self, name: str, dateien: dict, beschreibung: str):
        from .optimizer import OptimizerError
        try:
            erg = await self.optimizer.propose(name, dateien, None, beschreibung)
        except OptimizerError as exc:
            erg = {"status": "abgelehnt", "grund": str(exc)}
        except Exception as exc:  # noqa: BLE001
            log.exception("Verbesserung von %s", name)
            erg = {"status": "abgelehnt", "grund": f"{type(exc).__name__}: {exc}"}
        if not str(erg.get("status", "")).startswith("angenommen"):
            await self.publish("skript.verbesserung_abgelehnt", {"name": name, "grund": erg.get("grund")})
            return
        e = self.store.lz_alle().get(name) or {}
        self.store.lz_setzen(name, status="bewaehrung", geaendert=time.time(),
                             verbesserungen=int(e.get("verbesserungen") or 0) + 1)
        self.abstuerze.pop(name, None)
        self.aufrufe.pop(name, None)
        try:                                                    # neue Fassung in Betrieb nehmen
            run = self.sandbox.runs.get(name)
            if run and run.running:
                await self.sandbox.stop(name, manuell=False)
                await self.sandbox.start(name)
            elif self.sandbox.manifest(name).autostart:
                await self.sandbox.start(name)
        except Exception as exc:  # noqa: BLE001 – startet es nicht, findet die nächste Prüfung das
            log.warning("Neustart von %s nach Verbesserung: %s", name, exc)
        await self.publish("skript.verbessert", {"name": name, "id": erg.get("id"), "status": erg["status"]})

    async def archivieren(self, name: str, grund: str, von: str) -> dict:
        folder = self.cfg.life_space_dir / name
        if not folder.is_dir():
            raise LebenszyklusFehler(f"Skript {name!r} gibt es nicht")
        run = self.sandbox.runs.get(name)
        if run and run.running:
            await self.sandbox.stop(name, manuell=True)
        ziel = self.cfg.data_dir / "archiv" / "selbst" / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
        ziel.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(folder), str(ziel))
        self.sandbox.runs.pop(name, None)
        self.sandbox.states.pop(name, None)
        opt_id = self.store.opt_add(name, f"Archiviert (entschieden von {von}): {name}", "archiviert",
                                    grund=grund[:500], sicherung=str(ziel))
        self.store.lz_setzen(name, status="archiviert", befund=grund[:300])
        log.info("Skript %s archiviert nach %s: %s", name, ziel, grund)
        await self.publish("skript.archiviert", {"name": name, "grund": grund, "von": von, "id": opt_id})
        return {"name": name, "status": "archiviert", "id": opt_id, "archiv": str(ziel)}


def zurueckholen(cfg, store, opt: dict) -> Path:
    """Archiviertes Skript zurück nach ``life-space/`` (Rücknahme in der Änderungsliste)."""
    quelle = Path(opt.get("sicherung") or "")
    ziel = cfg.life_space_dir / opt["script"]
    if not quelle.is_dir():
        raise LebenszyklusFehler(f"Archiv {quelle} fehlt")
    if ziel.exists():
        raise LebenszyklusFehler(f"Es gibt schon wieder ein Skript {opt['script']!r}")
    shutil.move(str(quelle), str(ziel))
    store.lz_setzen(opt["script"], status="", befund="", beobachtet=time.time(), verbesserungen=0)
    return ziel
