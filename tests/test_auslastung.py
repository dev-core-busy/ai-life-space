"""CPU-Auslastung und Beschäftigung des Geistes für die Dashboard-Kachel."""

import asyncio
import subprocess
import sys
import time

from controller import auslastung as al
from controller import nutzung as nz


def _stat(pid, ppid, ticks):
    return f"{pid} (x y) S {ppid} 0 0 0 0 0 0 0 0 0 {ticks} 0 0 0 20 0 1 0\n"


def _proc(tmp_path, prozesse, cpu):
    """Gefälschtes /proc: prozesse = {pid: (ppid, ticks)}, cpu = (belegt, leerlauf) in Ticks."""
    for d in tmp_path.iterdir():
        if d.is_dir():
            for f in d.iterdir():
                f.unlink()
            d.rmdir()
    for pid, (ppid, ticks) in prozesse.items():
        (tmp_path / str(pid)).mkdir()
        (tmp_path / str(pid) / "stat").write_text(_stat(pid, ppid, ticks))
    belegt, leer = cpu
    (tmp_path / "stat").write_text(f"cpu  {belegt} 0 0 {leer} 0 0 0 0 0 0\ncpu0 1 2 3 4\n")


def test_baeume_werden_ihrem_skript_zugeordnet():
    tabelle = {10: (1, 1.0), 11: (10, 2.0), 12: (11, 3.0), 20: (1, 5.0), 21: (20, 0.5), 30: (1, 9.0)}
    assert al.je_wurzel(tabelle, {10: "geist", 20: "strom"}) == {("geist", 10): 6.0, ("strom", 20): 5.5}


def test_messpunkt_aus_proc_stat(tmp_path, monkeypatch):
    monkeypatch.setattr(al, "TICK", 100)
    uhr = [100.0]
    monkeypatch.setattr(al.time, "monotonic", lambda: uhr[0])
    n = nz.Nutzung()
    a = al.Auslastung(lambda: {10: "geist"}, lambda: n, proc=tmp_path, cgroup=None)
    _proc(tmp_path, {10: (1, 100), 11: (10, 100), 50: (1, 0)}, (1000, 9000))
    assert a.messen() is None and a.stand()["reihe"] == []            # erster Stand ist nur der Ausgangswert
    # 10 s später: 2000 von 10000 Ticks belegt (20 %), davon Geist 500 Ticks (5 %); LLM 4 von 10 s belegt
    uhr[0] += 6
    with n.lauf("geist", art="geist"):
        uhr[0] += 4
        _proc(tmp_path, {10: (1, 100), 11: (10, 600), 50: (1, 900)}, (3000, 17000))
        p = a.messen()
    assert round(p["gesamt"], 3) == 20 and round(p["geist"], 3) == 5 and round(p["denkt"], 3) == 40
    s = a.stand()
    assert s["quelle"] == "rechner" and s["top"] == [[al.REST, 15.0], ["geist", 5.0]] and s["reihe"][-1][1:] == [20.0, 5.0, 40.0]


def test_hilfsprozess_steht_unter_am_meisten_aber_nicht_beim_geist(tmp_path, monkeypatch):
    monkeypatch.setattr(al, "TICK", 100)
    uhr = [100.0]
    monkeypatch.setattr(al.time, "monotonic", lambda: uhr[0])
    a = al.Auslastung(lambda: {10: "geist"}, nz.Nutzung, proc=tmp_path, cgroup=None, helfer=lambda: {40: "Innensicht"})
    _proc(tmp_path, {5: (1, 0), 10: (5, 0), 40: (5, 1000)}, (1000, 9000))
    a.messen()
    uhr[0] += 10
    _proc(tmp_path, {5: (1, 100), 10: (5, 200), 40: (5, 6000)}, (6300, 13700))      # Innensicht 50 %, Geist 2 %, Controller 1 %
    p = a.messen()
    assert round(p["gesamt"], 3) == 53 and round(p["geist"], 3) == 2
    assert a.stand()["top"] == [["Innensicht", 50.0], ["geist", 2.0], [al.REST, 1.0]]


def test_laufende_hilfsprozesse_werden_gefunden():
    from controller import worker

    async def lauf():
        w = worker.Worker("controller.worker", [], name="Echo-CPU")
        assert "Echo-CPU" not in worker.laufende().values()
        await w.anfrage({"a": 1})
        assert worker.laufende()[w._proc.pid] == "Echo-CPU"
        await w.stop()
        assert "Echo-CPU" not in worker.laufende().values()
    asyncio.run(lauf())


def test_beendetes_skript_zaehlt_nicht_negativ(tmp_path, monkeypatch):
    monkeypatch.setattr(al, "TICK", 100)
    uhr = [100.0]
    monkeypatch.setattr(al.time, "monotonic", lambda: uhr[0])
    wurzeln = {10: "geist"}
    a = al.Auslastung(lambda: wurzeln, nz.Nutzung, proc=tmp_path, cgroup=None)
    _proc(tmp_path, {10: (1, 5000)}, (1000, 9000))
    a.messen()
    uhr[0] += 10
    wurzeln.clear(); wurzeln[12] = "geist"                       # neu gestartet: neue Wurzel, neuer Ausgangswert
    _proc(tmp_path, {12: (1, 300)}, (2000, 18000))
    p = a.messen()
    assert p["geist"] == 0 and round(p["gesamt"], 3) == 10
    assert p["denkt"] is None                                    # anderer LLM-Dienst: kein Vergleich möglich


def test_cgroup_im_container(tmp_path, monkeypatch):
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "cpu.stat").write_text("usage_usec 5000000\nuser_usec 1\n")
    (cg / "cpu.max").write_text("200000 100000\n")
    (proc / "self" / "cgroup").write_text("0::/\n")
    assert al.eigene_cgroup(proc, cg) == cg
    (proc / "self" / "cgroup").write_text("0::/user.slice/user-1000.slice/session-2.scope\n")
    assert al.eigene_cgroup(proc, cg) is None                     # außerhalb eines Containers: ganzer Rechner
    assert al.kerne(cg) <= 2 and al.cpu_zeit(cg) == (5.0, None)


def test_echter_prozess(monkeypatch):
    """Am echten /proc: ein rechnendes Kind eines „Skripts“ wird diesem zugerechnet."""
    kind = subprocess.Popen([sys.executable, "-c", "import time\nt=time.time()\nwhile time.time()-t<3: pass"])
    try:
        a = al.Auslastung(lambda: {kind.pid: "rechner"}, nz.Nutzung, cgroup=None)
        a.messen()
        time.sleep(1.0)
        p = a.messen()
        assert p["geist"] > 0 and p["gesamt"] >= p["geist"] and "rechner" in dict(a.top)
    finally:
        kind.kill()
        kind.wait()


def test_belegt_zaehlt_gleichzeitige_einmal(monkeypatch):
    uhr = [0.0]
    monkeypatch.setattr(nz.time, "monotonic", lambda: uhr[0])
    n = nz.Nutzung()
    with n.lauf("a", art="geist"):
        uhr[0] += 2
        with n.lauf("b", art="geist"), n.lauf("Erzieher"):
            uhr[0] += 3
        assert n.belegt_s("geist") == 5
        uhr[0] += 1
    uhr[0] += 10
    assert n.belegt_s("geist") == 6 and n.belegt_s("sonst") == 0


def test_speicher_des_rechners_und_der_installation(tmp_path):
    proc, cg = tmp_path / "proc", tmp_path / "cg"
    proc.mkdir()
    cg.mkdir()
    (proc / "meminfo").write_text("MemTotal:  2000000 kB\nMemFree:  100000 kB\nMemAvailable:  1200000 kB\n")
    assert al.speicher(None, proc) == {"gesamt": 2_048_000_000, "belegt": 819_200_000}
    (cg / "memory.current").write_text("1300000000\n")
    (cg / "memory.stat").write_text("anon 300000000\nfile 900000000\ninactive_file 850000000\n")
    (cg / "memory.max").write_text("8589934592\n")                 # Container darf mehr, als die VM hat: keine Grenze
    assert al.speicher(cg, proc) == {"gesamt": 2_048_000_000, "belegt": 819_200_000, "installation": 450_000_000}
    (cg / "memory.max").write_text("1000000000\n")
    assert al.speicher(cg, proc)["grenze"] == 1_000_000_000
    (proc / "meminfo").write_text("Quatsch\n")
    assert al.speicher(cg, proc) is None


def test_platten_je_laufwerk(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    p = al.platten({"Daten": tmp_path / "a", "life-space": tmp_path / "b", "weg": tmp_path / "gibts-nicht"})
    assert len(p) == 1 and p[0]["name"] == "Daten, life-space"       # gleiches Laufwerk: eine Zeile
    assert p[0]["gesamt"] > 0 and 0 <= p[0]["frei"] <= p[0]["gesamt"] - p[0]["belegt"]


def test_belegung_im_stand(tmp_path):
    a = al.Auslastung(dict, lambda: nz.Nutzung(), cgroup=None, pfade=lambda: {"Daten": tmp_path})
    assert a.stand()["belegung"] == {}
    a.belegung_messen()
    b = a.stand()["belegung"]
    assert b["speicher"]["gesamt"] > 0 and b["platten"][0]["name"] == "Daten"
