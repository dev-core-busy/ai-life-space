"""Messung zu Ziel 1 (``projekt-anweisung.md``): durchgehendes Gespräch, nur mit der eingesprochenen Stimme.

Gemessen wird vom Controller, nie vom Geist. Gespeichert werden nur Zahlen und Zeitpunkte – kein Ton und kein Text.
Ob eine Stimme richtig erkannt wurde, weiß nur der Mensch: Er kann jedes Urteil berichtigen („das war ich“), alles
Unberichtigte gilt als richtig.
"""

from __future__ import annotations

import time

from .store import Store

FENSTER_S = 30 * 86400
ANNAHME_QUOTE, ANNAHME_MIN = 0.95, 50
FREMD_QUOTE, FREMD_MIN = 0.01, 100
ANTWORT_MEDIAN_S, ANTWORT_95_S, ANTWORT_MIN = 2.0, 5.0, 20
GESPRAECH_S, GESPRAECH_TAGE = 1800, 5
ANTWORT_MAX_S = 600.0              # danach gehört der erste Ton nicht mehr zu dieser Frage


def _anteil(sortiert: list[float], anteil: float) -> float:
    return sortiert[min(len(sortiert) - 1, int(len(sortiert) * anteil))]


class Gespraechsmessung:
    def __init__(self, store: Store):
        self.store = store

    def notieren(self, art: str, wert: float, daten: dict | None = None):
        self.store.messung_add(art, wert, daten or {})

    def berichtigen(self, nr, ich: bool) -> bool:
        return self.store.messung_aendern(nr, "stimme", {"wahr": bool(ich)})

    def stand(self, passend: dict | None = None, laeuft_seit: float = 0.0) -> dict:
        """Je Kriterium Stand, Anzahl und ob es erfüllt ist (None = noch zu wenig gemessen)."""
        seit = time.time() - FENSTER_S
        stimmen = self.store.messungen("stimme", seit)
        wahr = lambda m: m["daten"].get("wahr", m["daten"].get("ich"))      # noqa: E731
        ich = [m for m in stimmen if wahr(m)]
        fremd = [m for m in stimmen if not wahr(m)]
        angenommen = sum(bool(m["daten"].get("ich")) for m in ich)
        durchgelassen = sum(bool(m["daten"].get("ich")) for m in fremd)
        zeiten = sorted(m["wert"] for m in self.store.messungen("antwortzeit", seit))
        gespraeche = [(m["ts"], m["wert"]) for m in self.store.messungen("gespraech", seit)]
        if laeuft_seit:
            gespraeche.append((time.time(), time.time() - laeuft_seit))
        tage = {time.strftime("%Y-%m-%d", time.localtime(ts)) for ts, dauer in gespraeche if dauer >= GESPRAECH_S}
        luecken = self.store.messungen("luecke", seit)

        def kriterium(name, ziel, n, mindestens, stand, gut):
            return {"name": name, "ziel": ziel, "stand": stand if n else "noch nichts gemessen", "anzahl": n,
                    "mindestens": mindestens, "erfuellt": None if n < mindestens else bool(gut)}
        median, spaet = (_anteil(zeiten, 0.5), _anteil(zeiten, 0.95)) if zeiten else (0.0, 0.0)
        out = [
            kriterium("Deine Stimme wird angenommen", f"mindestens {ANNAHME_QUOTE * 100:.0f} %", len(ich), ANNAHME_MIN,
                      f"{angenommen / len(ich) * 100:.0f} %" if ich else "", ich and angenommen / len(ich) >= ANNAHME_QUOTE),
            kriterium("Fremde Stimmen werden ausgewertet", f"höchstens {FREMD_QUOTE * 100:.0f} %", len(fremd), FREMD_MIN,
                      f"{durchgelassen / len(fremd) * 100:.1f} %".replace(".", ",") if fremd else "", fremd and durchgelassen / len(fremd) <= FREMD_QUOTE),
            kriterium("Zeit bis zum ersten Ton", f"Mitte höchstens {ANTWORT_MEDIAN_S:.0f} s, 95 % höchstens {ANTWORT_95_S:.0f} s",
                      len(zeiten), ANTWORT_MIN, f"Mitte {median:.1f} s, 95 % unter {spaet:.1f} s".replace(".", ","),
                      median <= ANTWORT_MEDIAN_S and spaet <= ANTWORT_95_S),
            kriterium("Gespräch ohne Unterbrechung", f"{GESPRAECH_S // 60} Minuten an {GESPRAECH_TAGE} Tagen", len(gespraeche), 1,
                      f"an {len(tage)} Tagen, längstes {max((d for _, d in gespraeche), default=0) / 60:.0f} min",
                      len(tage) >= GESPRAECH_TAGE),
        ]
        if passend:
            out.append({"name": "Passende Antworten", **passend})
        letzte = [{"nr": m["nr"], "ts": m["ts"], "wert": round(m["wert"], 2), "dauer_s": m["daten"].get("dauer_s"),
                   "ich": bool(m["daten"].get("ich")), "wahr": m["daten"].get("wahr")} for m in stimmen[-12:]][::-1]
        return {"kriterien": out, "stimmen": letzte, "luecken": len(luecken),
                "luecke_laengste_s": round(max((m["wert"] for m in luecken), default=0.0), 1)}
