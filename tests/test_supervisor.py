"""Supervisor: Neustart nach Absturz und nach Hängen, sauberes Beenden."""

import socket
import sys
import threading
import time

from controller.supervisor import Supervisor


def child(tmp_path, body):
    script = tmp_path / "kind.py"
    script.write_text(body)
    return [sys.executable, str(script)]


def counter_body(path, then):
    return f"from pathlib import Path\np = Path({str(path)!r})\np.write_text(str(int(p.read_text() or 0) + 1) if p.exists() else '1')\n{then}\n"


def fast(cmd, url=None, **kw):
    opts = dict(probe_interval=0.1, probe_timeout=0.2, probe_failures=2, start_grace=0.2,
                backoff_max=0.05, stop_timeout=2)
    opts.update(kw)
    s = Supervisor(cmd, url, **opts)
    s._sleep = lambda seconds: time.sleep(0.01)
    return s


def test_restart_after_crash(tmp_path):
    zaehler = tmp_path / "n"
    sup = fast(child(tmp_path, counter_body(zaehler, "raise SystemExit(3)")))
    sup.run(max_runs=3)
    assert zaehler.read_text() == "3" and sup.restarts == 3


def test_kill_and_restart_when_hanging(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]      # danach geschlossen: niemand antwortet
    zaehler = tmp_path / "n"
    sup = fast(child(tmp_path, counter_body(zaehler, "import time\ntime.sleep(600)")),
               f"http://127.0.0.1:{port}/")
    antwortet = sup.healthy

    def healthy():
        """Als hängend gilt das Kind erst, wenn es wirklich läuft (Zähler erhöht) – auf einem ausgelasteten Rechner
        braucht schon der Python-Start länger als alle Prüffristen dieses Tests (live: Aktualisierung abgelehnt)."""
        gestartet = int((zaehler.read_text() if zaehler.exists() else "") or 0)
        return gestartet <= sup.restarts or antwortet()
    sup.healthy = healthy
    t0 = time.monotonic()
    sup.run(max_runs=2)
    assert zaehler.read_text() == "2"
    assert time.monotonic() - t0 < 60      # abgebrochen, nicht die 600 s des Kindes abgewartet
    assert sup.proc.poll() is not None     # hängender Prozess wurde beendet


def test_clean_stop(tmp_path):
    sup = fast(child(tmp_path, "import time\ntime.sleep(600)"))
    th = threading.Thread(target=sup.run)
    th.start()
    ende = time.monotonic() + 30
    while sup.proc is None and time.monotonic() < ende:
        time.sleep(0.02)
    sup.stopping = True
    th.join(30)
    assert not th.is_alive() and sup.proc.poll() is not None and sup.restarts == 0
