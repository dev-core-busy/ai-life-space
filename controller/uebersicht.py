"""Übersicht für das Dashboard: Aufgaben, Anweisungen und offene Vorgänge auf einen Blick.

Der Controller zählt aus dem geteilten Gedächtnis – alles dort ist fremdbeschreibbar, deshalb wird jeder Wert
auf Typ geprüft. Dazu das Wiederholen eines aufgegebenen Vorhabens: Das darf nur der Mensch (Admin-Methode),
denn ein Skript, das seine aufgegebenen Vorhaben selbst wiederbelebt, umginge ``UMPLANUNGEN_MAX``.
"""

from __future__ import annotations

import time

from .store import SHARED

OFFEN = ("offen", "in_arbeit", "unterbrochen")
HERKUNFT = {"mensch": "mensch", "admin": "mensch", "vorhaben": "vorhaben", "schule": "schule"}   # sonst: eigene
RUECKBLICK_S = 7 * 86400
AUFGEGEBEN_ZEIGEN = 5
WIEDERHOLUNGEN_MAX = 20          # Schutz vor endlosem Klicken; danach lieber ein neues Vorhaben


def _zahl(v, sonst=0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else sonst


def _text(v, n: int = 200) -> str:
    return v[:n] if isinstance(v, str) else ""


def _meilensteine(v: dict) -> list[dict]:
    ms = v.get("meilensteine")
    return [m for m in ms if isinstance(m, dict)] if isinstance(ms, list) else []


def ziele(store, jetzt: float | None = None) -> dict:
    """Offene Ziele nach Herkunft und Zustand, dazu Erreichtes/Gescheitertes der letzten 7 Tage."""
    seit = (jetzt or time.time()) - RUECKBLICK_S
    herkunft = {"mensch": 0, "vorhaben": 0, "schule": 0, "eigene": 0}
    zustand = dict.fromkeys(OFFEN, 0)
    woche = {"erreicht": 0, "gescheitert": 0}
    for k in store.mem_keys(SHARED, "ziel:"):
        z = store.mem_get(SHARED, k)
        if not isinstance(z, dict):
            continue
        st = z.get("status")
        if st in zustand:
            zustand[st] += 1
            herkunft[HERKUNFT.get(z.get("quelle"), "eigene")] += 1
        elif st in woche and _zahl(z.get("erledigt")) >= seit:
            woche[st] += 1
    return {"offen": sum(zustand.values()), "herkunft": herkunft, "zustand": zustand, "woche": woche}


def vorhaben(store) -> dict:
    aktiv, aufgegeben, erreicht = [], [], 0
    for k in store.mem_keys(SHARED, "vorhaben:"):
        v = store.mem_get(SHARED, k)
        if not isinstance(v, dict) or not _meilensteine(v):
            continue
        ms = _meilensteine(v)
        eintrag = {"key": k, "text": _text(v.get("text")), "fertig": sum(m.get("status") == "erreicht" for m in ms),
                   "gesamt": len(ms)}
        if v.get("status") == "aktiv":
            aktiv.append({**eintrag, "blockiert": sum(m.get("status") == "blockiert" for m in ms)})
        elif v.get("status") == "aufgegeben":
            aufgegeben.append({**eintrag, "grund": _text(v.get("grund"), 300), "erledigt": _zahl(v.get("erledigt"))})
        elif v.get("status") == "erreicht":
            erreicht += 1
    aufgegeben.sort(key=lambda v: -v["erledigt"])
    return {"aktiv": aktiv, "aufgegeben": aufgegeben[:AUFGEGEBEN_ZEIGEN], "aufgegeben_zahl": len(aufgegeben),
            "erreicht": erreicht}


def vorgaben(liste: list[dict]) -> dict:
    """Aktive Vorgaben und ihr Erfüllungsstand (Mittel nur über bewertete)."""
    aktiv = [v for v in liste if v.get("aktiv")]
    prozente = [_zahl(e.get("prozent")) for v in aktiv
                if isinstance(e := v.get("erfuellung"), dict) and isinstance(e.get("prozent"), (int, float))]
    return {"aktiv": len(aktiv), "bewertet": len(prozente),
            "mittel": round(sum(prozente) / len(prozente)) if prozente else None,
            "schwach": sum(p < 50 for p in prozente)}


def daten(store, *, vorgaben_liste: list[dict], freigaben: int, schulauftraege: int, fragen: int = 0, jetzt: float | None = None) -> dict:
    z = ziele(store, jetzt)
    return {"ziele": z, "vorhaben": vorhaben(store), "vorgaben": vorgaben(vorgaben_liste),
            "offen": {"freigaben": freigaben, "unterbrochen": z["zustand"]["unterbrochen"], "schule": schulauftraege, "fragen": fragen}}


def wiederholen(store, key: str, jetzt: float | None = None) -> dict:
    """Ein aufgegebenes Vorhaben wieder aufnehmen: Erreichtes bleibt, alle übrigen Meilensteine beginnen von vorn
    (neue Versuche, neue Umplanungen). Den nächsten Meilenstein legt neugier als Ziel an."""
    if not isinstance(key, str) or not key.startswith("vorhaben:"):
        raise ValueError("key muss ein Vorhaben sein (vorhaben:…)")
    v = store.mem_get(SHARED, key)
    if not isinstance(v, dict) or not _meilensteine(v):
        raise ValueError(f"Vorhaben {key} gibt es nicht")
    if v.get("status") != "aufgegeben":
        raise ValueError(f"Vorhaben ist nicht aufgegeben, sondern {v.get('status')!r}")
    n = int(_zahl(v.get("wiederholt")))
    if n >= WIEDERHOLUNGEN_MAX:
        raise ValueError(f"Schon {n}-mal wiederholt – besser ein neues Vorhaben anlegen lassen")
    ms = _meilensteine(v)
    for m in ms:
        if m.get("status") != "erreicht":
            m.update({"status": "offen", "versuche": 0})
            m.pop("ziel", None)
    jetzt = jetzt or time.time()
    frueher = v.get("frueher") if isinstance(v.get("frueher"), list) else []
    frueher.append({"grund": _text(v.get("grund"), 600), "erledigt": _zahl(v.get("erledigt"))})
    v.update({"status": "aktiv", "meilensteine": ms, "umplanungen": 0, "wiederholt": n + 1, "geaendert": jetzt,
              "frueher": frueher[-WIEDERHOLUNGEN_MAX:]})
    for k in ("grund", "erledigt"):
        v.pop(k, None)
    store.mem_set(SHARED, key, v)
    return {"key": key, "text": _text(v.get("text")), "wiederholt": n + 1}


# Meilensteine, Schul- und Facharbeitsziele wiederholt man über ihr Vorhaben bzw. ihre Prüfung – sonst liefe ein
# Ziel neben der Logik, die es verwaltet
ZIEL_EIGENE_WIEDERHOLUNG = {"vorhaben": "über sein Vorhaben", "schule": "über die Schule bzw. die Facharbeit"}
ZIEL_UEBERNEHMEN = ("kategorie", "erfolgskriterium", "auftrag", "kontext")


def ziel_wiederholen(store, key: str, jetzt: float | None = None) -> dict:
    """Ein gescheitertes Ziel als neues Ziel des Menschen (Quelle ``mensch``) mit demselben Text noch einmal."""
    import uuid
    if not isinstance(key, str) or not key.startswith("ziel:"):
        raise ValueError("key muss ein Ziel sein (ziel:…)")
    alt = store.mem_get(SHARED, key)
    if not isinstance(alt, dict) or not _text(alt.get("text"), 1000).strip():
        raise ValueError(f"Ziel {key} gibt es nicht")
    if alt.get("status") != "gescheitert":
        raise ValueError(f"Ziel ist nicht gescheitert, sondern {alt.get('status')!r}")
    if alt.get("wiederholt_durch"):
        raise ValueError("Ziel wurde schon wiederholt")
    if (wie := ZIEL_EIGENE_WIEDERHOLUNG.get(alt.get("quelle"))):
        raise ValueError(f"Dieses Ziel wiederholst du {wie}")
    jetzt = jetzt or time.time()
    neu_key = f"ziel:{uuid.uuid4().hex[:10]}"
    neu = {"text": alt["text"][:1000], "status": "offen", "erstellt": jetzt, "quelle": "mensch", "ergebnis": None,
           "wiederholung_von": key, **{k: alt[k] for k in ZIEL_UEBERNEHMEN if isinstance(alt.get(k), str) and alt[k]}}
    neu.setdefault("kategorie", "vorgabe")
    store.mem_set(SHARED, neu_key, neu)
    store.mem_set(SHARED, key, {**alt, "wiederholt_durch": neu_key})
    return {"key": neu_key, "text": neu["text"], "wiederholung_von": key}
