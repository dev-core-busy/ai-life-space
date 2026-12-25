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
    with lifespace.llm.geduld(0), pytest.raises(LifespaceError) as e:
        lifespace.llm.ask("x")
    assert e.value.code == protocol.RATE_LIMITED and "reserviert" in e.value.message and "frei_in_s" in e.value.data
    with lifespace.llm.geduld(0), lifespace.llm.vorrang(), pytest.raises(LifespaceError):     # niemand da: kein Vorrang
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
