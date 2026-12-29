"""Laufender Abgleich allen Wissens im Verbund (Ziel 2: der Verbund ist eine Einheit ohne Geheimnisse untereinander).

Jede Installation führt eine nummerierte Änderungsliste ihres Wissens (``Store.feed_*``) und hält eine vollständige Kopie
des Wissens jedes Partners (Bereich ``_verbund:<partner>`` des Gedächtnisses). Alle ``ABSTAND_S`` holt sie ab, was sich seit
ihrem letzten Stand geändert hat – ohne LLM, ohne die Geister zu stören. War ein Partner weg, geht es beim nächsten Kontakt
genau dort weiter; fällt er ganz aus, bleibt sein Wissen hier erhalten.

* Geteilt werden Erinnerungen, Einsichten, Personen, Vorgaben, Fähigkeiten (mit Quelltext), Gesichts- und Stimmmerkmale.
* Fremdes bleibt getrennt: Skripte können die Kopie nur lesen, sie zählt nicht als eigenes Wissen und geht nie an
  den Partner zurück – auch nicht über einen dritten. Es kann sich also nichts aufschaukeln.
* Quelltext ist hier nur Text. Ausgeführt wird eine fremde Fähigkeit erst nach der Übernahme (Test und Sandbox wie bei eigenen).
* Beim Partner Archiviertes kommt auch hier ins Archiv. Verliert er seine Datenbank, bleibt die Kopie stehen.
* Die Anordnung der Weboberfläche (Kacheln, Breite) gilt im ganzen Verbund: Die jüngere wird übernommen.
* Was der Mensch an den Nachrichten seiner Vertretung bestätigt oder berichtigt hat, reist neben der Änderungsliste mit
  (``erfahrung``): Der Fragende nennt die Prüfsumme seiner Kopie, geschickt wird nur Abweichendes. In der Liste ginge es an
  einem Partner mit älterer Version für immer vorbei, und Skripte könnten es lesen.
* Gesichter und Stimme kennen kein Archiv: Was der Mensch an einer Stelle löscht, verschwindet im ganzen Verbund
  (``geloescht:gesicht:<id>`` sagt es den anderen – auch wenn sie das Gesicht schon selbst gesehen haben).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import time
from typing import Callable

from . import oberflaeche
from .store import SHARED, SPIEGEL, Store

log = logging.getLogger("verbund")

ARTEN = {"erinnerungen": "ep:", "einsichten": "einsicht:", "personen": "person:", "vorgaben": "vorgabe:",
         "faehigkeiten": "faehigkeit:", "gesichter": "gesicht:", "stimme": "stimme:"}
DATEIEN = ("faehigkeit:", "stimme:", "oberflaeche:")                  # liegen als Dateien vor, nicht im Gedächtnis
GELOESCHT = "geloescht:gesicht:"
GEDAECHTNIS = (*(p for p in ARTEN.values() if p not in DATEIEN), GELOESCHT)
STIMME = "stimme:profil"
ANORDNUNG = "oberflaeche:anordnung"      # Kacheln und Breite der Weboberfläche (controller/oberflaeche.py)
GESICHT_PROBEN, BILD_MAX = 30, 40_000
BASE64 = re.compile(r"^[A-Za-z0-9+/]*={0,2}$")
ABSTAND_S = 120                      # so oft nach Neuem fragen (Ziel: höchstens 10 Minuten)
RECHTZEITIG_S, NACHGEHOLT_S = 600, 3600
PAKET_BYTES = 200 * 1024             # je Antwort
EINTRAG_MAX = 120 * 1024
PAKETE_MAX = 400                     # je Abgleich (Notbremse gegen einen Partner, der nie fertig wird)
CODE_MAX = 64 * 1024
TEXT_MAX = 8000
SCHLUESSEL = re.compile(r"^(?:ep|einsicht|person|vorgabe):[^\x00-\x1f]{1,180}$")
FAEHIGKEIT = re.compile(r"^faehigkeit:[a-z][a-z0-9_]{1,40}$")
GESICHT = re.compile(r"^(?:geloescht:)?gesicht:[A-Za-z0-9_-]{1,40}$")
# Ändern sich, ohne dass sich das Wissen ändert – sonst ginge jede abgerufene Erinnerung erneut über die Leitung
ZAEHLER = ("zugriffe", "wiederholt", "letzte_interaktion", "erfuellung")


SICHTUNG = ("zuletzt", "gesehen", "tage")      # ebenso bei Gesichtern: Wann er jemanden sah, hat jeder selbst erlebt


def inhalt(wert):
    if not isinstance(wert, dict):
        return wert
    weg = ZAEHLER + SICHTUNG if "merkmale" in wert else ZAEHLER
    return {k: v for k, v in wert.items() if k not in weg}


def summe(wert) -> str:
    return hashlib.sha1(json.dumps(inhalt(wert), ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _zahl(x) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def bekannt(key) -> bool:
    return isinstance(key, str) and (key in (STIMME, ANORDNUNG) or any(m.match(key) for m in (SCHLUESSEL, FAEHIGKEIT, GESICHT)))


def _vektor(x, laengen: range) -> list[float] | None:
    if not isinstance(x, list) or len(x) not in laengen:
        return None
    v = [_zahl(y) for y in x]
    return v if None not in v and any(v) and max(map(abs, v)) < 1e6 else None


def geprueft(key, wert) -> dict | None:
    """Ein Eintrag des Partners in verlässlicher Form – ``None``, wenn er unbrauchbar ist. Auch beim Partner schreiben Skripte
    ins Gedächtnis; falsche Typen oder Zeitpunkte in der Zukunft dürfen hier nichts durcheinanderbringen."""
    if not isinstance(key, str) or not isinstance(wert, dict):
        return None
    if FAEHIGKEIT.match(key):
        code = wert.get("code")
        if not isinstance(code, str) or not code.strip() or len(code) > CODE_MAX:
            return None
        return {"name": key.partition(":")[2], "beschreibung": str(wert.get("beschreibung") or "")[:500], "code": code}
    if key == ANORDNUNG:
        return oberflaeche.pruefen(wert)
    jetzt = time.time()
    if key == STIMME:
        v, angelegt = _vektor(wert.get("vektor"), range(16, 2049)), _zahl(wert.get("angelegt"))
        if v is None or not angelegt or not isinstance(wert.get("modell"), str):
            return None
        return {"vektor": v, "modell": wert["modell"][:100], "angelegt": min(angelegt, jetzt), "sprache_s": _zahl(wert.get("sprache_s")) or 0.0}
    if GESICHT.match(key):
        if key.startswith(GELOESCHT):
            return {"zeit": min(_zahl(wert.get("zeit")) or jetzt, jetzt)}
        proben = wert.get("merkmale") if isinstance(wert.get("merkmale"), list) else []
        proben = [v for p in proben[:GESICHT_PROBEN] if (v := _vektor(p, range(128, 129))) is not None]
        if not proben:
            return None
        bild = wert.get("bild")
        return {"name": str(wert.get("name") or "")[:80], "merkmale": proben,
                "bild": bild if isinstance(bild, str) and len(bild) <= BILD_MAX and BASE64.match(bild) else "",
                "bild_guete": _zahl(wert.get("bild_guete")) or 0.0, "benannt": min(_zahl(wert.get("benannt")) or 0.0, jetzt),
                "erstellt": min(_zahl(wert.get("erstellt")) or 0.0, jetzt)}
    if not SCHLUESSEL.match(key):
        return None
    out = dict(inhalt(wert))
    for feld in ("erstellt", "geaendert", "zuerst", "gilt_seit"):
        if feld in out:
            z = _zahl(out[feld])
            out[feld] = min(z, jetzt) if z is not None and z > 0 else 0.0
    if key.startswith("person:"):
        for feld in ("notizen", "notizen_alt"):
            if feld in out:
                out[feld] = [str(x)[:500] for x in out[feld] if isinstance(x, str)][:200] if isinstance(out[feld], list) else []
        return out
    if not isinstance(out.get("text"), str) or not out["text"].strip():
        return None
    out["text"] = out["text"][:TEXT_MAX]
    out.setdefault("erstellt", 0.0)
    w = _zahl(out.get("wichtigkeit"))
    out["wichtigkeit"] = min(10, max(1, w)) if w is not None else None
    return out


class Abgleich:
    def __init__(self, store: Store, faehigkeiten: Callable[[], dict[str, dict]], messen: Callable[[str, float, dict], None],
                 stimme: Callable[[], dict | None] = lambda: None, anordnung: oberflaeche.Anordnung | None = None,
                 vertretung=None):
        self.store, self.faehigkeiten, self.messen, self.stimme = store, faehigkeiten, messen, stimme
        self.anordnung = anordnung
        self.vertretung = vertretung                 # erfahrung(), erfahrung_von(partner), erfahrung_uebernehmen(partner, wert)
        self._nachschlagen: dict[str, dict] = {}     # Fähigkeiten und Stimmprofil beim letzten Erfassen
        self._partner_hat: dict[str, dict] = {}      # Partner (klein) → bis wohin er meine Änderungen kennt
        self._seit: dict[str, float] = {}            # Partner (klein) → wieder erreichbar seit
        self.stand: dict[str, dict] = {}             # Partner (klein) → letzter Versuch {zeit, fehler, uebersprungen}
        self._sperre = asyncio.Lock()                # nie zwei Abgleiche zugleich

    # -- Was ich weiß (antwortet dem Partner) -----------------------------------
    def _erfassen(self):
        stimme, anordnung = self.stimme(), self.anordnung.lesen() if self.anordnung else None
        self._nachschlagen = {**{f"faehigkeit:{n}": w for n, w in self.faehigkeiten().items()}, **({STIMME: stimme} if stimme else {}),
                              **({ANORDNUNG: anordnung} if anordnung else {})}
        self.store.feed_erfassen(GEDAECHTNIS, summe, self._nachschlagen)

    def _paket(self, partner: str, feed: str, seit: int) -> dict:
        kennung = self.store.feed_kennung()
        if feed != kennung:
            seit = 0
        if not seit or partner not in self._partner_hat or not self.store.feed_offen(seit):
            self._erfassen()                          # (Folgepakete eines laufenden Abgleichs brauchen das nicht)
        self._partner_hat[partner] = {"nr": seit, "zeit": time.time()}
        eintraege, groesse, bis, zu_gross = [], 0, seit, 0
        zeilen = self.store.feed_ab(seit)
        for nr, key, geaendert, weg in zeilen:
            wert = None if weg else self._nachschlagen.get(key) if key.startswith(DATEIEN) else self.store.mem_get(SHARED, key)
            e = {"key": key, "zeit": geaendert, **({"weg": True} if wert is None else {"wert": inhalt(wert)})}
            laenge = len(json.dumps(e, ensure_ascii=False).encode())
            if laenge > EINTRAG_MAX:
                zu_gross += 1
                bis = nr
                continue
            if eintraege and groesse + laenge > PAKET_BYTES:
                break
            eintraege.append(e)
            groesse += laenge
            bis = nr
        return {"feed": kennung, "bis": bis, "mehr": self.store.feed_offen(bis) > 0, "eintraege": eintraege,
                "zu_gross": zu_gross, "gesamt": self.store.feed_anzahl()}

    async def paket(self, partner: str, daten: dict) -> dict:
        seit = daten.get("seit")
        erg = await asyncio.to_thread(self._paket, partner.lower(), str(daten.get("feed") or ""),
                                      seit if isinstance(seit, int) and not isinstance(seit, bool) else 0)
        if self.vertretung and "erfahrung" in daten and summe(eigene := self.vertretung.erfahrung()) != daten["erfahrung"]:
            erg["erfahrung"] = eigene
        return erg

    # -- Was der Partner weiß (holt ab) ----------------------------------------
    def erreichbar(self, partner: str, ja: bool):
        """Vom Verbund nach jeder Prüfung: Beginn der Frist, in der nach einem Ausfall alles nachgeholt sein soll."""
        if not ja:
            self._seit.pop(partner.lower(), None)
        else:
            self._seit.setdefault(partner.lower(), time.time())

    def faellig(self, partner: str) -> bool:
        return time.time() - (self.stand.get(partner.lower()) or {}).get("zeit", 0) >= ABSTAND_S

    async def holen(self, partner: str, anfrage: Callable) -> dict:
        """Alles Neue des Partners holen. ``anfrage(daten)`` = signierte Verbund-Anfrage ``abgleich``."""
        async with self._sperre:
            p = partner.lower()
            st = self.stand[p] = {"zeit": time.time(), "fehler": "", "uebersprungen": 0, "neu": 0}
            vorher = self.store.zeiger(p) or {"feed": "", "nr": 0, "abgeglichen": None, "gesamt": {}}
            z = dict(vorher)
            erst = not vorher["abgeglichen"]
            ausfall = bool(vorher["abgeglichen"]) and time.time() - vorher["abgeglichen"] > RECHTZEITIG_S
            dauern: list[float] = []
            for runde in range(PAKETE_MAX):
                kopie = {"erfahrung": summe(self.vertretung.erfahrung_von(partner))} if self.vertretung and not runde else {}
                erg = await anfrage({"feed": z["feed"], "seit": z["nr"], **kopie})
                if kopie and "erfahrung" in erg and self.vertretung.erfahrung_uebernehmen(partner, erg["erfahrung"]):
                    log.info("Verbund: Erfahrung der Vertretung von %s übernommen", partner)
                liste, bis, feed = erg.get("eintraege"), erg.get("bis"), str(erg.get("feed") or "")
                if not isinstance(liste, list) or not isinstance(bis, int) or not feed:
                    raise ValueError("unverständliche Antwort beim Abgleich")
                if erg.get("mehr") and feed == z["feed"] and bis <= z["nr"]:
                    raise ValueError("der Abgleich kommt nicht voran")
                st["uebersprungen"] += int(_zahl(erg.get("zu_gross")) or 0)
                eintraege = []
                for e in liste:
                    key = e.get("key") if isinstance(e, dict) else None
                    if not bekannt(key):
                        st["uebersprungen"] += 1
                        continue
                    wert = None if e.get("weg") else geprueft(key, e.get("wert"))
                    if wert is None and not e.get("weg"):
                        st["uebersprungen"] += 1
                        continue
                    eintraege.append((key, wert))
                    if wert is not None and _zahl(e.get("zeit")):
                        dauern.append(max(0.0, time.time() - e["zeit"]))
                gesamt = {str(k): int(v) for k, v in (erg.get("gesamt") or {}).items() if _zahl(v) is not None} \
                    if isinstance(erg.get("gesamt"), dict) else {}
                z = {"feed": feed, "nr": bis, "gesamt": gesamt,
                     "abgeglichen": z["abgeglichen"] if erg.get("mehr") else time.time()}
                await asyncio.to_thread(self.store.spiegel_schreiben, partner, eintraege, z)
                for key, wert in eintraege:
                    if key.startswith(GELOESCHT) and wert:
                        self.gesicht_loeschen(key.removeprefix(GELOESCHT))
                    elif key == ANORDNUNG and wert and self.anordnung and self.anordnung.uebernehmen(wert):
                        log.info("Verbund: Anordnung der Oberfläche von %s übernommen", partner)
                st["neu"] += len(eintraege)
                if not erg.get("mehr"):
                    break
            else:
                raise ValueError("der Abgleich wird nicht fertig")
            if ausfall:
                self.messen("verbund_nachholen", time.time() - self._seit.get(p, st["zeit"]), {"partner": partner, "n": st["neu"]})
            elif dauern and not erst:
                self.messen("verbund_ankunft", max(dauern), {"partner": partner, "n": len(dauern),
                                                             "rechtzeitig": sum(d <= RECHTZEITIG_S for d in dauern)})
            if erst:
                log.info("Verbund: Wissen von %s vollständig übernommen (%d Einträge)", partner, st["neu"])
            return dict(st)

    # -- Gesichter und Stimme --------------------------------------------------
    def gesicht_loeschen(self, pid: str):
        """Ein Gesicht im ganzen Verbund vergessen: hier sofort, bei den Partnern mit dem nächsten Abgleich."""
        for ns in (SHARED, *self.bereiche()):
            self.store.mem_delete(ns, f"gesicht:{pid}")
        if self.store.mem_get(SHARED, GELOESCHT + pid) is None:      # nur einmal melden – sonst ginge es ewig im Kreis
            self.store.mem_set(SHARED, GELOESCHT + pid, {"zeit": time.time()})

    def gesichter(self) -> list[dict]:
        """Gesichter der Partner: ``[{"id", "von", "name", "merkmale", "bild", …}]`` – ohne im Verbund gelöschte."""
        return [{**e["wert"], "id": pid, "von": e["von"]} for e in self.eintraege("gesichter")
                if self.store.mem_get(SHARED, GELOESCHT + (pid := e["key"].partition(":")[2])) is None]

    def stimmen(self) -> list[dict]:
        """Stimmprofile der Partner, das neueste zuerst (je mit ``von``)."""
        return sorted(({**e["wert"], "von": e["von"]} for e in self.eintraege("stimme")), key=lambda s: -s["angelegt"])

    # -- Nutzung ----------------------------------------------------------------
    def bereiche(self) -> list[str]:
        """Gedächtnisbereiche mit dem Wissen der Partner – auch solcher, die gerade nicht erreichbar sind."""
        return [SPIEGEL + z["name"].lower() for z in self.store.zeiger_alle()]

    def namen(self) -> dict[str, str]:
        return {SPIEGEL + z["name"].lower(): z["name"] for z in self.store.zeiger_alle()}

    def eintraege(self, art: str, von: str = "") -> list[dict]:
        """Alle Einträge einer Wissensart in den Kopien: ``[{"von", "key", "wert"}]``."""
        praefix = ARTEN[art]
        out = []
        for ns, name in self.namen().items():
            if von and name.lower() != von.lower():
                continue
            for k in self.store.mem_keys(ns, praefix):
                if isinstance(w := self.store.mem_get(ns, k), dict):
                    out.append({"von": name, "key": k, "wert": w})
        return out

    def status(self, partner: str) -> dict | None:
        """Für die Anzeige: wie viel vom Wissen des Partners hier ist und wie weit er meines kennt."""
        z, p = self.store.zeiger(partner), partner.lower()
        st, hat = self.stand.get(p) or {}, self._partner_hat.get(p)
        if not z and not st:
            return None
        da = self.store.spiegel_anzahl(p)
        arten = {a: {"da": da.get(pr[:-1], 0), "gesamt": (z or {}).get("gesamt", {}).get(pr[:-1], 0)} for a, pr in ARTEN.items()}
        return {"abgeglichen": (z or {}).get("abgeglichen"), "fehler": st.get("fehler", ""), "arten": arten,
                "uebersprungen": st.get("uebersprungen", 0), "partner_fehlt": self.store.feed_offen(hat["nr"]) if hat else None,
                "partner_zeit": hat["zeit"] if hat else None}
