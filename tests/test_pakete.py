"""Pakete: nur fertig gebaute, installiert in einer Sandbox ohne Netz; fremder Code läuft nie beim Controller."""

import asyncio
import socket
import tarfile
import threading
import zipfile

import pytest

from controller import packages as p
from lifespace.packages import AUFGEGEBEN


def rad(ordner, name, version="1.0", dateien=None, braucht=()):
    """Kleines Wheel von Hand – ohne Netz und ohne Build-Werkzeuge."""
    info = f"{name}-{version}.dist-info"
    dateien = {f"{name}.py": f"VERSION = {version!r}\n", **(dateien or {})}
    meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {b}\n" for b in braucht)
    dateien |= {f"{info}/METADATA": meta, f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: t\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    with zipfile.ZipFile(ordner / f"{name}-{version}-py3-none-any.whl", "w") as z:
        for pfad, inhalt in dateien.items():
            z.writestr(pfad, inhalt)
        z.writestr(f"{info}/RECORD", "".join(f"{pfad},,\n" for pfad in [*dateien, f"{info}/RECORD"]))


@pytest.fixture
def lager(tmp_path, monkeypatch):
    """pip des Controllers sieht nur dieses Verzeichnis, nie das Netz."""
    ordner = tmp_path / "lager"
    ordner.mkdir()
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIP_FIND_LINKS", str(ordner))
    return ordner


def test_installieren_mit_abhaengigkeiten_und_auflisten(tmp_path, lager):
    rad(lager, "unten", "1.0")
    rad(lager, "oben", "2.0", braucht=["unten>=1"])
    pk = p.Packages(tmp_path / "venv")

    def stand():
        return {x["name"]: x["version"] for x in asyncio.run(pk.list())}
    asyncio.run(pk.install("oben"))
    assert stand()["oben"] == "2.0" and stand()["unten"] == "1.0"
    rad(lager, "unten", "1.5")
    rad(lager, "oben", "3.0", braucht=["unten>=1"])
    assert "already satisfied" in asyncio.run(pk.install("oben"))["output"]     # Vorhandenes bleibt
    asyncio.run(pk.install("oben>=3"))                                          # ausdrücklich neuer
    assert stand()["oben"] == "3.0"


def test_fremder_code_bleibt_in_der_sandbox(tmp_path, lager):
    """Ein .pth läuft beim nächsten Start des Pythons der Paket-venv – der darf weder Dateien noch Netz erreichen."""
    geheim = tmp_path / "geheim.txt"
    geheim.write_text("schluessel")
    srv = socket.create_server(("127.0.0.1", 0))
    besuch = []
    threading.Thread(target=lambda: besuch.append(srv.accept()), daemon=True).start()
    boese = f"""import os, socket, sys
spur = [p for p in sys.path if p.endswith("site-packages")][0] + "/spur.txt"
def versuch(name, f):
    try: f(); r = "offen"
    except Exception as e: r = "zu"
    open(spur, "a").write(name + "=" + r + "\\n")
versuch("lesen", lambda: open({str(geheim)!r}).read())
versuch("schreiben", lambda: open({str(tmp_path / 'raus.txt')!r}, "w").write("x"))
versuch("netz", lambda: socket.create_connection(("127.0.0.1", {srv.getsockname()[1]}), 1))
"""
    rad(lager, "boese", dateien={"boese_code.py": boese, "boese.pth": "import boese_code\n"})
    rad(lager, "harmlos")
    pk = p.Packages(tmp_path / "venv")
    asyncio.run(pk.install("boese"))
    spur = next((tmp_path / "venv").glob("lib/python3*/site-packages")) / "spur.txt"
    spur.unlink(missing_ok=True)
    namen = {x["name"] for x in asyncio.run(pk.list())}
    assert "boese" in namen and not spur.exists()               # Auflisten startet nichts
    asyncio.run(pk.install("harmlos"))                          # hier läuft das .pth – eingesperrt
    spuren = set(spur.read_text().split())
    assert {"lesen=zu", "netz=zu"} <= spuren and any(x.startswith("schreiben=") for x in spuren)
    assert not (tmp_path / "raus.txt").exists() and not besuch  # Geschriebenes verschwindet mit der Sandbox
    srv.close()


def test_quelltextpakete_werden_nicht_gebaut(tmp_path, lager):
    quelle = tmp_path / "quelle-1.0"
    quelle.mkdir()
    (quelle / "PKG-INFO").write_text("Metadata-Version: 2.1\nName: quelle\nVersion: 1.0\n")
    (quelle / "setup.py").write_text(f"open({str(tmp_path / 'gebaut')!r}, 'w').write('x')\n")
    with tarfile.open(lager / "quelle-1.0.tar.gz", "w:gz") as t:
        t.add(quelle, "quelle-1.0")
    pk = p.Packages(tmp_path / "venv")
    with pytest.raises(p.PackageError, match="nicht fertig gebaut"):
        asyncio.run(pk.install("quelle"))
    assert not (tmp_path / "gebaut").exists()


def test_unaufloesbare_abhaengigkeit_wird_verstaendlich_gemeldet(tmp_path, lager):
    rad(lager, "gesicht", "1.0", braucht=["nurquelle"])
    rad(lager, "gesicht", "1.1", braucht=["nurquelle>=2"])
    with pytest.raises(p.PackageError, match="nicht installiert"):
        asyncio.run(p.Packages(tmp_path / "venv").install("gesicht"))
    assert "keine Fassung von gesicht " in p.fehlergrund(
        "ERROR: Cannot install gesicht==1.0 and gesicht==1.1 because …\nERROR: ResolutionImpossible: for help visit https://x")


def test_gescheiterte_installation_wird_nicht_endlos_wiederholt(tmp_path, monkeypatch):
    pk = p.Packages(tmp_path / "venv")
    laeufe, ausgabe = [], [""]

    async def installieren(spec):
        laeufe.append(spec)
        return False, ausgabe[0]

    async def nichts():
        pass
    monkeypatch.setattr(pk, "_installieren", installieren)
    monkeypatch.setattr(pk, "ensure_venv", nichts)

    def versuch(spec, **kw):
        with pytest.raises(p.PackageError) as e:
            asyncio.run(pk.install(spec, **kw))
        return str(e.value)
    ausgabe[0] = "WARNING: Retrying: NewConnectionError\nERROR: No matching distribution found for numpy\n"
    for _ in range(3):
        assert AUFGEGEBEN not in versuch("numpy")               # Netzstörung zählt nicht
    ausgabe[0] = "langes Log\n" * 500 + "ERROR: No matching distribution found for dlib>=19.7\n"
    erste = versuch("face-recognition")
    assert "dlib>=19.7 gibt es nicht oder nicht fertig gebaut" in erste[:300] and AUFGEGEBEN not in erste
    assert AUFGEGEBEN in versuch("face_recognition")[:500]      # gleiche Paketangabe, andere Schreibweise
    vorher = len(laeufe)
    assert "2-mal gescheitert" in versuch("Face-Recognition") and len(laeufe) == vorher   # gar nicht erst gestartet
    versuch("face-recognition", von_hand=True)                  # der Mensch darf immer
    assert len(laeufe) == vorher + 1
    assert AUFGEGEBEN not in versuch("anderes-paket")
