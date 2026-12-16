"""Antrieb – künstliche Homöostase (Psi-Theorie, Damasio, Solms), minütlich, ohne LLM.

Bedürfnisse (0 = im Sollbereich, 1 = dringend):
  kontakt    Zeit seit dem letzten Gespräch mit einem Menschen; Austausch im Verbund senkt ihn nur bis 0,5
  kompetenz  Misserfolgsquote der letzten Ziele
  wachstum   Zeit seit dem letzten Fortschritt an einem Vorhaben (erreichter Meilenstein) – neues Können statt Klein-klein
  neugier    Zeit seit neuem Wissen (Episoden vom Typ wissen/lernen)
  gewissheit schlechte Kalibrierung (Metakognition) und hohe Überraschung (Vorhersage)
  energie    LLM-Verbrauch der letzten Stunde (Interozeption) – hoch = sparsamer denken
  ruhe       nachts höher – dämpft Aktivität
Valenz = Veränderung der gesamten Sollwertabweichung (besser → positiv), begrenzt und mit Zerfall:
ein Regelsignal, kein dauerhaft negativer Zustand. Erregung = Ereignisdichte.
Bei hohem Kompetenz-, Neugier- oder Wachstumsbedarf und ohne offene Ziele: Impuls an ``neugier``.
"""

import time

import lifespace
from lifespace import kognition as kg


KONTAKT_STUNDEN = 12       # nach so vielen Stunden ohne Austausch ist der Kontakt-Bedarf voll
VERBUND_BODEN = 0.5        # tiefer drückt Verbund-Austausch allein den Kontakt-Bedarf nicht
WACHSTUM_STUNDEN = 48      # so lange ohne Fortschritt an einem Vorhaben ist der Wachstums-Bedarf voll


def letzter_fortschritt() -> float:
    """Zeitpunkt des jüngsten erreichten Meilensteins bzw. Vorhabens (fremdbeschreibbar: Typen prüfen)."""
    zeiten = [0.0]
    for v in kg.vorhaben(None, 30):
        zeiten.append(zeitpunkt(v.get("erreicht")))
        zeiten += [zeitpunkt(m.get("erreicht")) for m in v["meilensteine"]]
    return max(zeiten)


def stunden_seit(ts: float) -> float:
    return (kg.jetzt() - ts) / 3600 if ts else 48.0


def zeitpunkt(wert) -> float:
    try:
        return max(0.0, float(wert))
    except (TypeError, ValueError):
        return 0.0


def kontakt_bedarf(stunden_mensch: float, stunden_verbund: float) -> float:
    """Gespräch mit einem Menschen stillt den Bedarf ganz, Austausch mit einem anderen Geist im Verbund nur
    abgeschwächt: er senkt ihn höchstens auf ``VERBUND_BODEN``."""
    mensch = min(1.0, stunden_mensch / KONTAKT_STUNDEN)
    verbund = VERBUND_BODEN + (1.0 - VERBUND_BODEN) * min(1.0, stunden_verbund / KONTAKT_STUNDEN)
    return round(min(mensch, verbund), 3)


def main():
    jetzt = kg.jetzt()
    episoden = kg.letzte_episoden(60)
    vorher = kg.selbst("antrieb", {}) or {}
    if not isinstance(vorher, dict):
        vorher = {}
    # Letzten Kontakt merken: viele andere Episoden schieben ein Gespräch sonst aus dem Fenster der letzten 60
    alt_kontakt = vorher.get("kontakt_zuletzt") if isinstance(vorher.get("kontakt_zuletzt"), dict) else {}
    kontakt_zuletzt = {
        art: min(jetzt, max([zeitpunkt(alt_kontakt.get(art))] +
                            [zeitpunkt(e.get("erstellt")) for e in episoden if e.get("typ") == typ]))
        for art, typ in (("mensch", "dialog"), ("verbund", "verbund"))}
    letztes_wissen = max((e["erstellt"] for e in episoden if e.get("typ") in ("wissen", "lernen")), default=0)
    erledigt = [z for z in kg.ziele(None, 30) if z.get("status") in ("erreicht", "gescheitert")][-10:]
    quote = sum(z["status"] == "erreicht" for z in erledigt) / len(erledigt) if erledigt else 0.5
    stunde = time.localtime(jetzt).tm_hour
    fortschritt = min(jetzt, letzter_fortschritt())

    meta = kg.selbst("metakognition", {}) or {}
    vh = kg.selbst("vorhersage", {}) or {}
    brier = meta.get("brier")
    gewissheit = 0.5 * (min(1.0, brier / 0.25) if brier is not None else 0.5) + \
        0.5 * float(vh.get("ueberraschung_mittel") or 0.3)
    try:
        v = lifespace.llm.verbrauch()
        tok_h = v["verbrauch"]["hour"]["tokens"]
        grenze_h = v["limits"].get("tokens_per_hour") or (v["limits"].get("tokens_per_day") or 0) / 24 or 150000
        energie = min(1.0, tok_h / grenze_h)
    except lifespace.LifespaceError:
        energie = 0.0
    bedarf = {
        "kontakt": kontakt_bedarf(stunden_seit(kontakt_zuletzt["mensch"]), stunden_seit(kontakt_zuletzt["verbund"])),
        "kompetenz": round(1.0 - quote, 3),
        "wachstum": round(min(1.0, (kg.jetzt() - fortschritt) / 3600 / WACHSTUM_STUNDEN) if fortschritt else 1.0, 3),
        "neugier": round(min(1.0, stunden_seit(letztes_wissen) / 6), 3),
        "gewissheit": round(min(1.0, gewissheit), 3),
        "energie": round(energie, 3),
        "ruhe": 0.8 if stunde < 6 or stunde >= 23 else 0.1,
    }
    abweichung = sum(bedarf[k] for k in ("kontakt", "kompetenz", "wachstum", "neugier", "gewissheit", "energie")) / 6
    alt_abw = vorher.get("abweichung", abweichung)
    alt_valenz = (vorher.get("stimmung") or {}).get("valenz", 0.0)
    valenz = 0.8 * alt_valenz + 2.0 * (alt_abw - abweichung)          # besser werdend → positiv, mit Zerfall
    letzte_stunde = [e for e in episoden if jetzt - e["erstellt"] < 3600]
    erregung = min(1.0, len(letzte_stunde) / 20)
    dominant = max(("kontakt", "kompetenz", "wachstum", "neugier", "gewissheit"), key=lambda k: bedarf[k])
    zustand = {"bedarf": bedarf, "dominant": dominant, "zeit": jetzt, "abweichung": round(abweichung, 3),
               "kontakt_zuletzt": kontakt_zuletzt,
               "stimmung": {"valenz": round(max(-0.6, min(1, valenz)), 3), "erregung": round(erregung, 3)}}
    kg.setze_selbst("antrieb", zustand)
    lifespace.events.publish("antrieb.zustand", zustand)

    offene = kg.ziele("offen", 5) + kg.ziele("unterbrochen", 5) + kg.ziele("in_arbeit", 5)
    if not offene and bedarf["ruhe"] < 0.5 and max(bedarf["kompetenz"], bedarf["neugier"], bedarf["wachstum"]) >= 0.7:
        letzter = kg.selbst("letzter_impuls", 0) or 0
        if jetzt - letzter > 1800:          # höchstens alle 30 Minuten
            kg.setze_selbst("letzter_impuls", jetzt)
            lifespace.events.publish("antrieb.impuls", {"bedarf": dominant})


if __name__ == "__main__":
    main()
