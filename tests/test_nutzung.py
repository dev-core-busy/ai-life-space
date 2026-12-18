"""Kurzfassung der laufenden Nutzung für die Symbole in der Kopfzeile."""

import asyncio

import pytest

from controller import nutzung as nz
from controller.config import LLMConfig
from controller.internet import _abruf_text, _such_text
from controller.llm import LLMService


def test_laufende_und_zuletzt_beendete(monkeypatch):
    uhr = [1000.0]
    monkeypatch.setattr(nz.time, "time", lambda: uhr[0])
    n = nz.Nutzung()
    assert not n.aktiv() and n.stand() == {"anzahl": 0, "laufend": [], "zuletzt": None}
    with n.lauf("geist@probe", "im Gespräch"):
        uhr[0] += 5
        with n.lauf("geist", "im Gespräch"), pytest.raises(ValueError):
            with n.lauf(None):
                raise ValueError("auch bei Fehlern wird ausgetragen")
        assert n.stand()["laufend"] == [{"wer": "geist", "was": "im Gespräch", "dauer_s": 5}] and n.aktiv()
        uhr[0] += 7
    s = n.stand()
    assert s["anzahl"] == 0 and s["zuletzt"] == {"wer": "geist", "was": "im Gespräch", "dauer_s": 12} and n.aktiv()
    uhr[0] += nz.ANZEIGE_S
    assert not n.aktiv() and n.stand()["zuletzt"] is None


def test_liste_ist_begrenzt():
    n = nz.Nutzung()
    laeufe = [n.lauf(f"s{i}") for i in range(nz.LISTE_MAX + 3)]
    for x in laeufe:
        x.__enter__()
    assert n.stand()["anzahl"] == nz.LISTE_MAX + 3 and len(n.stand()["laufend"]) == nz.LISTE_MAX


def test_texte_sind_kurz_und_ohne_pfad():
    assert _abruf_text("https://user:geheim@api.example/x?key=abc") == "liest api.example"
    assert _abruf_text("http://[kaputt") == "liest ?" and _abruf_text("") == "liest ?"
    assert _such_text("a\nb") == "sucht „a b“" and len(_such_text("x" * 500)) < 80


def test_llm_nennt_aufrufer_waehrend_des_laufs():
    async def go():
        svc = LLMService(LLMConfig(provider="fake"))
        gesehen = []

        async def delta(_):
            gesehen.append(svc.status())
        await svc.chat([{"role": "user", "content": "Hallo"}], on_delta=delta, vorrang=True, wer="geist")
        assert gesehen[0]["genutzt"]
        assert gesehen[0]["aktivitaet"]["laufend"] == [{"wer": "geist", "was": "im Gespräch", "dauer_s": 0}]
        assert svc.status()["aktivitaet"]["laufend"] == []
        await svc.close()
    asyncio.run(go())
