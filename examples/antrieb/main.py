"""Antrieb – Bedürfnisse und Stimmung (Psi-Theorie/MicroPsi, Appraisal), minütlich, ohne LLM.

Bedürfnisse (0 = gestillt, 1 = dringend):
  kontakt    Zeit seit dem letzten Gespräch
  kompetenz  Misserfolgsquote der letzten Ziele
  neugier    Zeit seit neuem Wissen (Episoden vom Typ wissen/lernen)
  ruhe       nachts höher – dämpft Aktivität
Stimmung: Valenz (Erfolge/Misserfolge, Gesprächshäufigkeit) und Erregung (Ereignisdichte).
Bei hohem Kompetenz- oder Neugierbedarf und ohne offene Ziele: Impuls an ``neugier``.
"""

import time

import lifespace
from lifespace import kognition as kg


def stunden_seit(ts: float) -> float:
    return (kg.jetzt() - ts) / 3600 if ts else 48.0


def main():
    jetzt = kg.jetzt()
    episoden = kg.letzte_episoden(60)
    letzte_dialog = max((e["erstellt"] for e in episoden if e.get("typ") == "dialog"), default=0)
    letztes_wissen = max((e["erstellt"] for e in episoden if e.get("typ") in ("wissen", "lernen")), default=0)
    erledigt = [z for z in kg.ziele(None, 30) if z.get("status") in ("erreicht", "gescheitert")][-10:]
    quote = sum(z["status"] == "erreicht" for z in erledigt) / len(erledigt) if erledigt else 0.5
    stunde = time.localtime(jetzt).tm_hour

    bedarf = {
        "kontakt": round(min(1.0, stunden_seit(letzte_dialog) / 12), 3),
        "kompetenz": round(1.0 - quote, 3),
        "neugier": round(min(1.0, stunden_seit(letztes_wissen) / 6), 3),
        "ruhe": 0.8 if stunde < 6 or stunde >= 23 else 0.1,
    }
    letzte_stunde = [e for e in episoden if jetzt - e["erstellt"] < 3600]
    valenz = (quote - 0.5) * 1.2 - 0.4 * bedarf["kontakt"] + 0.2 * (1 - bedarf["neugier"])
    erregung = min(1.0, len(letzte_stunde) / 20)
    dominant = max(("kontakt", "kompetenz", "neugier"), key=lambda k: bedarf[k])
    zustand = {"bedarf": bedarf, "dominant": dominant, "zeit": jetzt,
               "stimmung": {"valenz": round(max(-1, min(1, valenz)), 3), "erregung": round(erregung, 3)}}
    kg.setze_selbst("antrieb", zustand)
    lifespace.events.publish("antrieb.zustand", zustand)

    offene = kg.ziele("offen", 5) + kg.ziele("in_arbeit", 5)
    if not offene and bedarf["ruhe"] < 0.5 and max(bedarf["kompetenz"], bedarf["neugier"]) >= 0.7:
        letzter = kg.selbst("letzter_impuls", 0) or 0
        if jetzt - letzter > 1800:          # höchstens alle 30 Minuten
            kg.setze_selbst("letzter_impuls", jetzt)
            lifespace.events.publish("antrieb.impuls", {"bedarf": dominant})


if __name__ == "__main__":
    main()
