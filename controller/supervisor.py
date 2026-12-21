"""Supervisor: hält den Controller im Container dauerhaft am Laufen.

* startet ``python -m controller serve``
* beendet sich der Controller (Absturz, Fehler beim Start) → Neustart mit wachsender Pause
* antwortet die Weboberfläche mehrmals hintereinander nicht (hängender Controller)
  → SIGKILL und Neustart; die Sandbox-Skripte sterben dabei mit (``--die-with-parent``)
  und werden vom neuen Controller per Autostart wieder gestartet
* SIGTERM/SIGINT (``docker stop``) → Controller sauber beenden, dann selbst beenden
* Exit-Code 75 = geplanter Neustart nach einer Aktualisierung (ohne Wartezeit)
* Code kommt aus ``data/update/aktiv`` (automatische Aktualisierung) oder aus dem Image; ist ein
  frisch umgeschalteter Stand instabil (mehrere Fehlstarts in 10 Minuten), springt der Supervisor
  auf den vorherigen Stand zurück und sperrt den neuen

Aufruf im Container:  python -m controller.supervisor
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

log = logging.getLogger("supervisor")


class Supervisor:
    def __init__(self, cmd: list[str] | None, probe_url: str | None, *,
                 probe_interval: float = 10.0, probe_timeout: float = 5.0, probe_failures: int = 3,
                 start_grace: float = 30.0, backoff_max: float = 30.0, stable_after: float = 300.0,
                 stop_timeout: float = 20.0):
        self.cmd = cmd
        self.probe_url = probe_url
        self.probe_interval = probe_interval
        self.probe_timeout = probe_timeout
        self.probe_failures = probe_failures
        self.start_grace = start_grace
        self.backoff_max = backoff_max
        self.stable_after = stable_after
        self.stop_timeout = stop_timeout
        self.proc: subprocess.Popen | None = None
        self.stopping = False
        self.restarts = 0
        self.home: Path | None = None        # gesetzt = Code-Auswahl über data/update
        self.image_root: Path | None = None
        self.failures_since_switch = 0

    def command(self) -> tuple[list[str], str | None]:
        """(Befehl, Arbeitsverzeichnis) für den nächsten Start."""
        if self.home is None:
            return self.cmd, None
        from .updater import active_code_dir
        code = active_code_dir(self.home, self.image_root)
        venv = code / ".venv" / "bin" / "python"
        python = str(venv) if venv.exists() else sys.executable
        return [python, "-m", "controller", "serve", *(self.cmd or [])], str(code)

    def rollback_if_unstable(self):
        """Frisch umgeschalteter Stand stürzt wiederholt ab → zurück auf den vorherigen."""
        if self.home is None:
            return
        from .updater import read_state, switch_link, update_dir, write_state
        st = read_state(self.home)
        if not st.get("installiert") or time.time() - st.get("umgeschaltet", 0) > 600:
            self.failures_since_switch = 0
            return
        self.failures_since_switch += 1
        if self.failures_since_switch < 3:
            return
        bad, prev = st["installiert"], st.get("vorher")
        prev_dir = update_dir(self.home) / "code" / prev if prev else None
        switch_link(self.home, prev_dir if prev_dir and prev_dir.is_dir() else None)
        st["gesperrt"] = sorted(set(st.get("gesperrt", [])) | {bad})
        st.update({"installiert": prev, "vorher": None, "umgeschaltet": 0})
        st.setdefault("verlauf", []).append({"ts": time.time(), "commit": prev, "ruecksprung_von": bad})
        write_state(self.home, st)
        self.failures_since_switch = 0
        log.error("Stand %s instabil – zurück auf %s, %s gesperrt", bad[:10], (prev or "Image")[:10], bad[:10])

    # -- Signale ------------------------------------------------------------
    def install_signals(self):
        def handler(signum, _frame):
            log.info("Signal %s – Controller wird beendet", signal.Signals(signum).name)
            self.stopping = True
        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGINT, handler)

    # -- Prüfung ------------------------------------------------------------
    def healthy(self) -> bool:
        if not self.probe_url:
            return True
        try:
            with urllib.request.urlopen(self.probe_url, timeout=self.probe_timeout) as r:
                return r.status == 200
        except Exception:  # noqa: BLE001 – jeder Fehler zählt als „antwortet nicht“
            return False

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.proc.wait()

    def _stop_child(self):
        if not self.proc or self.proc.poll() is not None:
            return
        try:
            os.killpg(self.proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            self.proc.wait(self.stop_timeout)
        except subprocess.TimeoutExpired:
            log.warning("Controller reagiert nicht auf SIGTERM – SIGKILL")
            self._kill()

    def _sleep(self, seconds: float):
        end = time.monotonic() + seconds
        while not self.stopping and time.monotonic() < end:
            time.sleep(min(0.2, max(0.0, end - time.monotonic())))

    # -- Hauptschleife ------------------------------------------------------
    def run_once(self) -> str:
        """Startet den Controller einmal und überwacht ihn. Rückgabe: Grund des Endes."""
        started = time.monotonic()
        cmd, cwd = self.command()
        self.proc = subprocess.Popen(cmd, cwd=cwd, start_new_session=True)
        log.info("Controller gestartet (PID %d%s)", self.proc.pid, f", Code {cwd}" if cwd else "")
        failures = 0
        next_probe = started + self.start_grace
        while True:
            if self.stopping:
                self._stop_child()
                return "gestoppt"
            rc = self.proc.poll()
            if rc is not None:
                return f"beendet mit Exit-Code {rc}"
            now = time.monotonic()
            if now >= next_probe:
                next_probe = now + self.probe_interval
                if self.healthy():
                    failures = 0
                else:
                    failures += 1
                    log.warning("Controller antwortet nicht (%d/%d)", failures, self.probe_failures)
                    if failures >= self.probe_failures:
                        self._kill()
                        return "hing – abgebrochen"
            time.sleep(0.2)

    def run(self, max_runs: int | None = None) -> int:
        backoff = 1.0
        runs = 0
        while not self.stopping:
            started = time.monotonic()
            reason = self.run_once()
            runs += 1
            if self.stopping or reason == "gestoppt":
                break
            if reason == "beendet mit Exit-Code 75":
                log.info("Geplanter Neustart nach Aktualisierung")
                self.failures_since_switch = 0
                continue
            self.rollback_if_unstable()
            if time.monotonic() - started >= self.stable_after:
                backoff = 1.0
            self.restarts += 1
            log.error("Controller %s – Neustart in %.0f s (Neustart Nr. %d)", reason, backoff, self.restarts)
            if max_runs is not None and runs >= max_runs:
                break
            self._sleep(backoff)
            backoff = min(backoff * 2, self.backoff_max)
        log.info("Supervisor beendet")
        return 0


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from . import HOME, ROOT, zeitzone
    zeitzone.anwenden(zeitzone.gespeichert(HOME / "data"))     # Logzeiten in Ortszeit (der Container läuft in UTC)
    port = int(os.environ.get("LIFESPACE_WEB_PORT", "8080"))
    os.environ["LIFESPACE_HOME"] = str(HOME)     # Daten bleiben am festen Ort, auch bei neuem Code
    sup = Supervisor(sys.argv[1:], f"http://127.0.0.1:{port}/")
    sup.home, sup.image_root = HOME, ROOT
    sup.install_signals()
    sys.exit(sup.run())


if __name__ == "__main__":
    main()
