"""Warten auf den Geist: erst bis er anfängt, dann – hat er angefangen – bis die Antwort fertig ist."""

import asyncio

from controller.geistantwort import GeistAntwort


def _lauf(meldungen, beginn_s=0.3, fertig_s=1.0, frage="Was kommt heraus, wenn du 2 + 2 rechnest?"):
    """``meldungen``: (Verzögerung s, Ereignis) – werden nach dem Senden der Frage nacheinander zugestellt."""
    w = GeistAntwort("erzieher")
    gesendet = []

    async def publish(topic, daten):
        gesendet.append((topic, daten))

    async def zustellen():
        for pause, ev in meldungen:
            await asyncio.sleep(pause)
            w.ereignis(ev)

    async def main():
        t = asyncio.create_task(zustellen())
        try:
            return await w.fragen(publish, {"von": "erzieher", "text": frage}, beginn_s, fertig_s)
        finally:
            t.cancel()
    return asyncio.run(main()), gesendet, w


def denkt(text="Was kommt heraus, wenn du 2 + 2 rechnest?", an="erzieher"):
    return {"topic": "dialog.denkt", "data": {"an": an, "text": text}}


def antwort(text, auf="Was kommt heraus, wenn du 2 + 2 rechnest?", an="erzieher"):
    return {"topic": "dialog.antwort", "data": {"an": an, "text": text, **({"auf": auf} if auf else {})}}


def test_schnelle_antwort():
    a, gesendet, w = _lauf([(0.05, antwort("4", auf=None))])
    assert a == "4" and gesendet == [("dialog.eingabe", {"von": "erzieher", "text":
                                                         "Was kommt heraus, wenn du 2 + 2 rechnest?"})]
    assert w._antwort is None                                   # nichts bleibt offen


def test_hat_angefangen_darf_laenger_dauern():
    # live: der Geist fing sofort an, das ausgelastete LLM brauchte aber länger als die erste Frist
    a, _, _ = _lauf([(0.05, denkt()), (0.5, antwort("Ich sage 4 voraus."))], beginn_s=0.3, fertig_s=1.0)
    assert a == "Ich sage 4 voraus."


def test_ohne_anfang_keine_verlaengerung():
    assert _lauf([(0.5, antwort("zu spät"))], beginn_s=0.3)[0] is None


def test_angefangen_aber_nicht_fertig():
    assert _lauf([(0.05, denkt()), (0.6, antwort("zu spät"))], beginn_s=0.2, fertig_s=0.3)[0] is None


def test_fremde_meldungen_zaehlen_nicht():
    # andere Empfänger, eine ältere Frage (späte Antwort, denkt über anderen Text) – nichts davon gilt
    a, _, _ = _lauf([(0.02, denkt(an="mensch")), (0.02, antwort("für den Menschen", an="mensch")),
                     (0.02, denkt(text="Alte Frage von gestern")),
                     (0.02, antwort("späte Antwort", auf="Alte Frage von gestern"))], beginn_s=0.3)
    assert a is None
    # Leerraum ist egal
    a, _, _ = _lauf([(0.02, denkt("  Was kommt heraus,\nwenn du 2 + 2 rechnest? ")), (0.4, antwort("4"))],
                    beginn_s=0.2, fertig_s=1.0)
    assert a == "4"


def test_llm_ausfall_ist_keine_antwort():
    ev = antwort("(Ich kann gerade nicht denken: Token-Limit pro hour erreicht)")
    ev["data"]["stoerung"] = True
    assert _lauf([(0.05, ev)])[0] is None
