import pytest

import lifespace
from controller.config import LLMLimits
from lifespace import protocol
from lifespace.client import Client, LifespaceError


@pytest.fixture
def client(make_config, controller_factory, monkeypatch):
    cfg = make_config(allow_unidentified=True, limits=LLMLimits(requests_per_minute=5))
    rc = controller_factory(cfg)
    monkeypatch.setenv("LIFESPACE_SOCKET", str(cfg.ipc_socket))
    monkeypatch.setattr(lifespace.client, "_default", None)
    yield rc
    if lifespace.client._default:
        lifespace.client._default.close()


def test_ping_and_whoami(client):
    assert lifespace.ping()["pong"] is True
    assert lifespace.whoami() == "extern"


def test_llm_chat_and_stream(client):
    assert lifespace.llm.ask("Hallo Welt") == "Echo: Hallo Welt"
    s = lifespace.llm.stream([{"role": "user", "content": "a b c"}])
    assert "".join(s) == "Echo: a b c"
    assert s.result["content"] == "Echo: a b c"


def test_errors(client):
    with pytest.raises(LifespaceError) as e:
        lifespace.default_client().call("gibt.es.nicht")
    assert e.value.code == protocol.METHOD_NOT_FOUND
    with pytest.raises(LifespaceError) as e:
        lifespace.llm.chat([{"role": "falsch", "content": "x"}])
    assert e.value.code == protocol.INVALID_PARAMS


def test_rate_limit(client):
    """Hintergrund nur bis HINTERGRUND_ANTEIL (4 von 5); der Rest gehört Antworten an einen anwesenden Menschen."""
    for _ in range(4):
        lifespace.llm.ask("x")
    with pytest.raises(LifespaceError) as e:
        lifespace.llm.ask("x")
    assert e.value.code == protocol.RATE_LIMITED and "reserviert" in e.value.message
    with lifespace.llm.vorrang(), pytest.raises(LifespaceError):     # niemand da: kein Vorrang
        lifespace.llm.ask("x")
    client.controller.approvals.kontakt()                          # Mensch schreibt
    with lifespace.llm.vorrang():
        assert lifespace.llm.ask("x") == "Echo: x"
        with pytest.raises(LifespaceError) as e:                    # auch die Reserve ist endlich
            lifespace.llm.ask("x")
    assert "reserviert" not in e.value.message


def test_audit_via_admin(client):
    lifespace.ping()
    admin = Client(str(client.cfg.admin_socket))
    try:
        entries = admin.call("audit.tail", {"limit": 5})
        assert any(e["method"] == "ping" and e["script"] == "extern" for e in entries)
    finally:
        admin.close()


def test_unidentified_rejected(make_config, controller_factory):
    cfg = make_config()  # allow_unidentified = False
    controller_factory(cfg)
    c = Client(str(cfg.ipc_socket))
    with pytest.raises(LifespaceError):
        c.call("ping", timeout=5)
    c.close()


def test_package_spec_validation():
    from controller.packages import PackageError, Packages

    for ok in ("numpy", "requests>=2.31", "uvicorn[standard]", "pydantic>=2,<3"):
        assert Packages.validate(ok)
    for bad in ("", "-r /etc/passwd", "--index-url http://x", "./lokal", "git+https://x/y"):
        with pytest.raises(PackageError):
            Packages.validate(bad)


def test_gescheiterte_installation_wird_nicht_endlos_wiederholt(tmp_path):
    import asyncio

    from controller import packages as p
    from lifespace.packages import AUFGEGEBEN

    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    ausgabe, zaehler = tmp_path / "ausgabe", tmp_path / "zaehler"
    (venv / "bin" / "python").write_text(f'#!/bin/sh\necho x >> {zaehler}\ncat {ausgabe}\nexit 1\n')
    (venv / "bin" / "python").chmod(0o755)
    pk = p.Packages(venv)

    def versuch(spec, **kw):
        with pytest.raises(p.PackageError) as e:
            asyncio.run(pk.install(spec, **kw))
        return str(e.value)
    laeufe = lambda: len(zaehler.read_text().splitlines())  # noqa: E731
    ausgabe.write_text("WARNING: Retrying: NewConnectionError\nERROR: No matching distribution found for numpy\n")
    for _ in range(3):
        assert AUFGEGEBEN not in versuch("numpy")               # Netzstörung zählt nicht
    ausgabe.write_text("langer Build\n" * 500 + "  ERROR: Failed building wheel for dlib\n"
                       "ERROR: Failed to build installable wheels for some pyproject.toml based projects (dlib)\n")
    erste = versuch("face-recognition")
    assert "dlib gibt es nicht fertig gebaut" in erste[:300] and AUFGEGEBEN not in erste
    assert AUFGEGEBEN in versuch("face_recognition")[:400]      # gleiche Paketangabe, andere Schreibweise
    vorher = laeufe()
    assert "2-mal gescheitert" in versuch("Face-Recognition") and laeufe() == vorher   # gar nicht erst gestartet
    versuch("face-recognition", von_hand=True)                  # der Mensch darf immer
    assert laeufe() == vorher + 1
    assert AUFGEGEBEN not in versuch("anderes-paket")
