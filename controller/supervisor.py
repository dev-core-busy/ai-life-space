"""Supervisor: hält den Controller im Container dauerhaft am Laufen.

* startet ``python -m controller serve``
* beendet sich der Controller (Absturz, Fehler beim Start) → Neustart mit wachsender Pause
* antwortet die Weboberfläche mehrmals hintereinander nicht (hängender Controller)
  → SIGKILL und Neustart; die Sandbox-Skripte sterben dabei mit (``--die-with-parent``)
  und werden vom neuen Controller per Autostart wieder gestartet
* SIGTERM/SIGINT (``docker stop``) → Controller sauber beenden, dann selbst beenden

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

log = logging.getLogger("supervisor")


class Supervisor:
    def __init__(self, cmd: list[str], probe_url: str | None, *,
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
        self.proc = subprocess.Popen(self.cmd, start_new_session=True)
        log.info("Controller gestartet (PID %d)", self.proc.pid)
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
    port = int(os.environ.get("LIFESPACE_WEB_PORT", "8080"))
    sup = Supervisor([sys.executable, "-m", "controller", "serve", *sys.argv[1:]],
                     f"http://127.0.0.1:{port}/")
    sup.install_signals()
    sys.exit(sup.run())


if __name__ == "__main__":
    main()
