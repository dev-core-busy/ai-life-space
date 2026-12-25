"""Verbund: Verbindung zu anderen ai-life-space-Installationen (anderen Geistern) über HTTPS.

* Jede Installation hat einen Namen (``[system] name``, z. B. „KYMA“). Partner stehen in
  ``[verbund.partner.<NAME>]`` (``url``, ``erlaubt``) – beliebig viele, jeder einzeln erlaubt oder gesperrt.
  Der gemeinsame Schlüssel je Partner liegt in ``config/secrets.toml`` unter ``[verbund.schluessel]``;
  beide Seiten tragen denselben ein.
* Hauptschalter ``[verbund] aktiv`` (Symbol in der Kopfzeile): aus = nichts geht hinaus, Anfragen von außen
  werden abgewiesen.
* Jede Anfrage an ``POST /api/verbund`` ist mit HMAC-SHA256 signiert (Zeit, Einmalwert, Absender, Empfänger,
  Inhalt); Antworten ebenso (mit dem Einmalwert der Anfrage). Abweichende Uhrzeit (``ZEIT_TOLERANZ_S``) und
  wiederholte Einmalwerte werden abgelehnt. Die Weboberflächen-Anmeldung spielt hier keine Rolle.
* Methoden der Gegenseite: ``hallo`` (Erreichbarkeit), ``nachricht`` (Gespräch der Geister, wird als
  ``verbund.nachricht`` vom Controller veröffentlicht), ``wissen`` (Einsichten, Fähigkeiten, Code einer
  Fähigkeit – beantwortet der Controller aus dem geteilten Gedächtnis, ohne den Geist zu stören).
* ``abgleich`` (``abgleich.py``): alle zwei Minuten holt jede Seite, was die andere neu weiß – alles, auch Persönliches. Die
  Verbundenen sind eine Einheit; nach außen geht Persönliches nie (``privat.py``). Wissensabfragen beantwortet danach die
  eigene Kopie, auch wenn der Partner gerade aus ist.
* Ist der Partner nicht zu erreichen, abgeschaltet oder pausiert, geht keine Nachricht verloren: Sie wird aufgehoben
  (``zustellung``) und beim nächsten Kontakt nachgeliefert (``zustellen``). Was ein Geist von einem anderen noch nicht
  beantwortet hat, nennt ``unbeantwortet`` – auch nach einem Neustart.
* ``sicherung`` (``sicherung.py``): legt die nächtliche Sicherung des Partners hier ab bzw. gibt sie ihm zurück.
* Schutz vor Rückkopplung zweier LLMs: Gesprächsfäden haben höchstens ``runden_max`` Nachrichten, je Partner
  und Richtung gelten ``nachrichten_pro_stunde`` bzw. ``abfragen_pro_stunde``. Fäden und Runden setzt der
  Controller (über ``antwort_auf``), nicht das Skript.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import httpx

from lifespace.kognition import lesbar

from . import netz
from .nutzung import kurz
from .store import StoreError

log = logging.getLogger("verbund")

NAME_MUSTER = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
ID_MUSTER = re.compile(r"^[0-9a-f]{16}$")
SCHLUESSEL_MIN = 32
ZEIT_TOLERANZ_S = 300
EINMAL_GUELTIG_S = 2 * ZEIT_TOLERANZ_S
TEXT_MAX = 4000
BODY_MAX = 256 * 1024
PRUEF_ABSTAND_S = 60
GENUTZT_S = 4                  # so lange zeigt die Oberfläche eine Übertragung (Live-Status alle 2 s)
GESPRAECH_S = 180              # so lange gilt ein offener Faden ohne neue Nachricht als laufendes Gespräch
TIMEOUT_S = 30.0
AUFHEBEN_S = 7 * 86400         # so lange wartet eine Nachricht auf einen Partner, der nicht zu erreichen ist
AUFHEBEN_MAX = 50              # je Partner
WEG_S = 180                    # so lange nach einem Verbindungsfehler gleich aufheben, statt wieder 30 s zu warten
UNBEANTWORTET_S = 86400        # so weit zurück werden unbeantwortete Nachrichten noch einmal vorgelegt
WISSEN_ARTEN = ("einsichten", "faehigkeiten", "faehigkeit", "erinnerungen", "personen", "vorgaben")
WISSEN_NAMEN = {"einsichten": "Einsichten", "faehigkeiten": "Fähigkeiten", "erinnerungen": "Erinnerungen", "personen": "Personen",
                "vorgaben": "Vorgaben"}
ABGLEICHE_PRO_STUNDE = 1500    # Anfragen je Partner: alle zwei Minuten eine, beim ersten Mal oder nach einem Ausfall viele
SICHERUNGEN_PRO_STUNDE = 20000  # Anfragen je Partner: die erste Sicherung braucht einige hundert
FAEHIGKEIT_MUSTER = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
CODE_MAX = 64 * 1024
PFAD = "/api/verbund"


class VerbundFehler(Exception):
    def __init__(self, text: str, status: int = 400, spaeter: bool = False):
        super().__init__(text)
        self.status = status
        self.spaeter = spaeter        # vorübergehend: Der Partner ist nur gerade nicht da


def gueltiger_name(name, was: str = "Name") -> str:
    name = str(name or "").strip()
    if not NAME_MUSTER.match(name):
        raise ValueError(f"{was} {name!r} ungültig: Buchstabe am Anfang, dann Buchstaben, Ziffern, _ oder -, "
                         "höchstens 32 Zeichen")
    return name


def schluessel_erzeugen() -> str:
    return secrets.token_hex(32)


@dataclass
class PartnerConfig:
    url: str = ""
    erlaubt: bool = True
    schluessel: str = ""            # aus config/secrets.toml

    def __post_init__(self):
        self.url = str(self.url or "").strip().rstrip("/")
        if self.url and not re.match(r"^https?://[^\s/]+(/[^\s]*)?$", self.url):
            raise ValueError(f"Adresse {self.url!r} ungültig – erwartet z. B. https://rechner.tailnet.ts.net")
        self.erlaubt = bool(self.erlaubt)
        self.schluessel = str(self.schluessel or "").strip()
        if self.schluessel and len(self.schluessel) < SCHLUESSEL_MIN:
            raise ValueError(f"Schlüssel zu kurz (mindestens {SCHLUESSEL_MIN} Zeichen)")


@dataclass
class VerbundConfig:
    aktiv: bool = False
    nachrichten_pro_stunde: int = 20     # je Partner und Richtung
    abfragen_pro_stunde: int = 60        # Wissensabfragen je Partner und Richtung
    runden_max: int = 6                  # Nachrichten je Gesprächsfaden (beide Seiten zusammen)
    partner: dict[str, PartnerConfig] = field(default_factory=dict)

    def __post_init__(self):
        self.aktiv = bool(self.aktiv)
        for k, lo, hi in (("nachrichten_pro_stunde", 0, 1000), ("abfragen_pro_stunde", 0, 1000), ("runden_max", 1, 50)):
            try:
                v = int(getattr(self, k))
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{k} muss eine ganze Zahl sein") from exc
            if not lo <= v <= hi:
                raise ValueError(f"{k} muss zwischen {lo} und {hi} liegen")
            setattr(self, k, v)
        partner = {}
        for name, p in (self.partner or {}).items():
            name = gueltiger_name(name, "Partnername")
            if name.lower() in {n.lower() for n in partner}:
                raise ValueError(f"Partner {name} doppelt eingetragen")
            partner[name] = p if isinstance(p, PartnerConfig) else PartnerConfig(**{
                k: v for k, v in (p or {}).items() if k in ("url", "erlaubt", "schluessel")})
        self.partner = partner


VERBUND_FIELDS = ("aktiv", "nachrichten_pro_stunde", "abfragen_pro_stunde", "runden_max")


def verbund_from_raw(raw: dict, secrets_raw: dict) -> VerbundConfig:
    raw = dict(raw or {})
    schluessel = (secrets_raw or {}).get("schluessel") or {}
    partner = {}
    for name, p in (raw.pop("partner", None) or {}).items():
        if isinstance(p, dict):
            partner[name] = {**p, "schluessel": str(schluessel.get(name) or "")}
    return VerbundConfig(**{k: v for k, v in raw.items() if k in VERBUND_FIELDS}, partner=partner)


def signatur(schluessel: str, *teile: str, inhalt: bytes = b"") -> str:
    """Namen gehen klein geschrieben ein (ARIS = Aris)."""
    nachricht = "\n".join(teile).encode() + b"\n" + inhalt
    return hmac.new(schluessel.encode(), nachricht, hashlib.sha256).hexdigest()


def neue_id() -> str:
    return secrets.token_hex(8)


class _Grenze:
    """Gleitendes Stundenfenster je Schlüssel."""

    def __init__(self):
        self._zeiten: dict[tuple, deque] = {}

    def frei(self, schluessel: tuple, maximum: int, jetzt: float | None = None) -> bool:
        jetzt = time.time() if jetzt is None else jetzt
        q = self._zeiten.setdefault(schluessel, deque())
        while q and jetzt - q[0] > 3600:
            q.popleft()
        return len(q) < maximum

    def zaehlen(self, schluessel: tuple, jetzt: float | None = None):
        self._zeiten.setdefault(schluessel, deque()).append(time.time() if jetzt is None else jetzt)

    def stand(self, schluessel: tuple) -> int:
        q = self._zeiten.get(schluessel) or deque()
        return sum(1 for t in q if time.time() - t <= 3600)


class Verbund:
    """Ein- und ausgehende Verbindungen. ``cfg`` ist die ganze Controller-Konfiguration (Name und
    ``cfg.verbund`` werden bei jedem Aufruf frisch gelesen – Änderungen gelten sofort)."""

    def __init__(self, cfg, store, publish: Callable[[str, dict], Awaitable], *,
                 wissen: Callable[[str, dict], dict] | None = None, ist_pausiert: Callable[[], bool] = lambda: False,
                 version: str = "", transport: httpx.AsyncBaseTransport | None = None, abgleich=None,
                 nach_abgleich: Callable[[], Awaitable] | None = None,
                 sicherung: Callable[[str, dict], Awaitable[dict]] | None = None):
        self.cfg = cfg
        self.store = store
        self.publish = publish
        self.wissen = wissen or (lambda art, daten: {})
        self.ist_pausiert = ist_pausiert
        self.version = version
        self.abgleich = abgleich                 # Abgleich (abgleich.py) oder None
        self.nach_abgleich = nach_abgleich
        self.sicherung = sicherung               # Lager.bearbeiten (sicherung.py) oder None
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._einmal: dict[str, float] = {}
        self._grenze = _Grenze()
        self._stand: dict[str, dict] = {}         # Partner (klein) -> erreichbar, fehler, geprueft, kontakt
        self.genutzt_bis = 0.0
        self._uebertragung = ""                  # Kurzfassung der letzten Übertragung
        self._faeden: dict[str, dict] = {}       # Faden -> partner, ts, ende, runde, richtung, text (Anzeige „Gespräch läuft“)

    # -- Konfiguration ------------------------------------------------------------------------------------------
    @property
    def vc(self) -> VerbundConfig:
        return self.cfg.verbund

    @property
    def name(self) -> str:
        return self.cfg.name

    def partner(self, name: str) -> tuple[str, PartnerConfig] | None:
        for n, p in self.vc.partner.items():
            if n.lower() == str(name or "").lower():
                return n, p
        return None

    def _client_holen(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=TIMEOUT_S, transport=self._transport, follow_redirects=False,
                                             headers={"User-Agent": "ai-life-space-verbund"})
        return self._client

    async def aclose(self):
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # -- Zustand ------------------------------------------------------------------------------------------------
    def _merke(self, name: str, **werte):
        self._stand.setdefault(name.lower(), {}).update(werte)

    def status(self) -> dict:
        jetzt = time.time()
        partner = []
        for n, p in sorted(self.vc.partner.items(), key=lambda x: x[0].lower()):
            st = self._stand.get(n.lower(), {})
            partner.append({"name": n, "url": p.url, "erlaubt": p.erlaubt, "schluessel_gesetzt": bool(p.schluessel),
                            "erreichbar": st.get("erreichbar"), "fehler": st.get("fehler", ""),
                            "geprueft": st.get("geprueft"), "kontakt": st.get("kontakt"),
                            "gegenstelle": st.get("gegenstelle"),
                            "abgleich": self.abgleich.status(n) if self.abgleich else None,
                            "wartend": len(self.store.verbund_wartend(n)), "letzte_nachricht": self.store.verbund_letzte(n),
                            "nachrichten_stunde": {"aus": self._grenze.stand((n.lower(), "nachricht", "aus")),
                                                   "ein": self._grenze.stand((n.lower(), "nachricht", "ein"))}})
        return {"aktiv": self.vc.aktiv, "name": self.name, "genutzt": jetzt < self.genutzt_bis,
                "gespraech": self.gespraeche(jetzt),
                "aktivitaet": {"uebertragung": self._uebertragung if jetzt < self.genutzt_bis else "",
                               "gespraeche": self._gespraeche_kurz(jetzt)},
                "nachrichten_pro_stunde": self.vc.nachrichten_pro_stunde,
                "abfragen_pro_stunde": self.vc.abfragen_pro_stunde, "runden_max": self.vc.runden_max,
                "partner": partner}

    def _benutzt(self, was: str):
        self.genutzt_bis, self._uebertragung = time.time() + GENUTZT_S, was

    def _faden_merken(self, faden: str, partner: str, ende: bool, richtung: str, runde: int, text: str):
        jetzt = time.time()
        self._faeden = {f: v for f, v in self._faeden.items() if jetzt - v["ts"] < GESPRAECH_S}
        self._faeden[faden] = {"partner": partner, "ts": jetzt, "ende": bool(ende), "richtung": richtung,
                               "runde": runde, "text": kurz(text)}

    def gespraeche(self, jetzt: float | None = None) -> list[str]:
        """Partner, mit denen gerade ein Gespräch läuft: offener Faden mit einer Nachricht aus den letzten
        ``GESPRAECH_S`` Sekunden – solange denkt in der Regel einer der beiden Geister gerade an seiner Antwort."""
        jetzt = time.time() if jetzt is None else jetzt
        return sorted({v["partner"] for v in self._offene(jetzt)})

    def _offene(self, jetzt: float) -> list[dict]:
        return [v for v in self._faeden.values() if not v["ende"] and jetzt - v["ts"] < GESPRAECH_S]

    def _gespraeche_kurz(self, jetzt: float) -> list[dict]:
        """Je offenem Gespräch die letzte Nachricht, neueste zuerst (Kurzfassung am Symbol in der Kopfzeile)."""
        return [{"partner": v["partner"], "richtung": v["richtung"], "runde": v["runde"], "runden_max": self.vc.runden_max,
                 "text": v["text"], "vor_s": max(0, round(jetzt - v["ts"]))}
                for v in sorted(self._offene(jetzt), key=lambda v: -v["ts"])[:5]]

    def _grenze_pruefen(self, partner: str, art: str, richtung: str):
        maximum = self.vc.nachrichten_pro_stunde if art == "nachricht" else self.vc.abfragen_pro_stunde
        schluessel = (partner.lower(), art, richtung)
        if not self._grenze.frei(schluessel, maximum):
            was = "Nachrichten" if art == "nachricht" else "Wissensabfragen"
            raise VerbundFehler(f"Grenze erreicht: höchstens {maximum} {was} je Stunde "
                                f"{'an' if richtung == 'aus' else 'von'} {partner}", 429)
        self._grenze.zaehlen(schluessel)

    # -- Ausgehend ----------------------------------------------------------------------------------------------
    def _bereit(self, an: str) -> tuple[str, PartnerConfig]:
        if not self.vc.aktiv:
            raise VerbundFehler("Verbund ist abgeschaltet (Symbol in der Kopfzeile)", 503)
        if not self.name:
            raise VerbundFehler("Diese Installation hat noch keinen Namen (Konfiguration → Verbund)")
        gefunden = self.partner(an)
        if gefunden is None:
            raise VerbundFehler(f"Unbekannter Partner {an!r} – bekannt: {', '.join(self.vc.partner) or 'keine'}", 404)
        name, p = gefunden
        if not p.erlaubt:
            raise VerbundFehler(f"Verbindung zu {name} ist gesperrt", 403)
        if not p.url or not p.schluessel:
            raise VerbundFehler(f"Für {name} fehlen Adresse oder Schlüssel", 400)
        return name, p

    async def anfrage(self, an: str, methode: str, daten: dict | None = None) -> dict:
        name, p = self._bereit(an)
        inhalt = json.dumps({"methode": methode, "daten": daten or {}}, ensure_ascii=False).encode()
        zeit, einmal = str(int(time.time())), secrets.token_hex(16)
        kopf = {"Content-Type": "application/json", "X-Verbund-Von": self.name, "X-Verbund-An": name,
                "X-Verbund-Zeit": zeit, "X-Verbund-Einmal": einmal,
                "X-Verbund-Signatur": signatur(p.schluessel, zeit, einmal, self.name.lower(), name.lower(), inhalt=inhalt)}
        try:
            r = await self._client_holen().post(p.url + PFAD, content=inhalt, headers=kopf)
        except httpx.HTTPError as exc:
            text = f"{name} nicht erreichbar: {type(exc).__name__}{': ' + str(exc) if str(exc) else ''}"
            if isinstance(exc, httpx.TransportError):
                text += await netz.filter_hinweis(p.url)
            self._merke(name, erreichbar=False, fehler=text, geprueft=time.time(), weg=time.time())
            raise VerbundFehler(text, 502, spaeter=True) from exc
        erwartet = signatur(p.schluessel, "antwort", einmal, name.lower(), self.name.lower(), inhalt=r.content)
        if not hmac.compare_digest(r.headers.get("X-Verbund-Signatur", ""), erwartet):
            # Ohne gültige Signatur ist nichts von der Antwort vertrauenswürdig – auch keine Fehlermeldung
            text = (f"{name} antwortet ohne gültige Signatur (HTTP {r.status_code}) – Schlüssel, Name oder Adresse "
                    "stimmen nicht überein, oder dort ist der Verbund nicht eingerichtet")
            self._merke(name, erreichbar=False, fehler=text, geprueft=time.time())
            raise VerbundFehler(text, 502, spaeter=r.status_code in (502, 503, 504))     # davor steht ein Proxy, dahinter läuft nichts
        try:
            antwort = r.json()
        except ValueError:
            antwort = {}
        antwort = antwort if isinstance(antwort, dict) else {}
        if r.status_code >= 400:
            text = str(antwort.get("error") or f"HTTP {r.status_code}")
            text = text if text.lower().startswith(name.lower()) else f"{name}: {text}"
            self._merke(name, erreichbar=r.status_code not in (403, 503), fehler=text, geprueft=time.time())
            raise VerbundFehler(text, r.status_code, spaeter=r.status_code == 503)
        self._merke(name, erreichbar=True, fehler="", geprueft=time.time(), kontakt=time.time(), weg=0.0)
        return antwort.get("ergebnis") if isinstance(antwort.get("ergebnis"), dict) else {}

    async def pruefen(self, an: str) -> dict:
        try:
            erg = await self.anfrage(an, "hallo")
        except VerbundFehler as exc:
            return {"name": an, "erreichbar": False, "fehler": str(exc)}
        n = self.partner(an)[0]
        gegenstelle = {"name": str(erg.get("name") or "")[:40], "version": str(erg.get("version") or "")[:40],
                       "abgleich": erg.get("abgleich") is True}
        self._merke(n, gegenstelle=gegenstelle)
        return {"name": n, "erreichbar": True, "fehler": "", "gegenstelle": gegenstelle}

    async def pruefschleife(self):
        """Erreichbarkeit aller erlaubten Partner – für das Symbol in der Kopfzeile."""
        while True:
            try:
                if self.vc.aktiv and self.name and not self.ist_pausiert():
                    for n, p in list(self.vc.partner.items()):
                        if p.erlaubt and p.url and p.schluessel:
                            erg = await self.pruefen(n)
                            if erg["erreichbar"]:
                                await self.zustellen(n)
                            if self.abgleich:
                                self.abgleich.erreichbar(n, erg["erreichbar"])
                                if (erg.get("gegenstelle") or {}).get("abgleich") and self.abgleich.faellig(n):
                                    await self.abgleichen(n)
                                    if self.nach_abgleich:
                                        await self.nach_abgleich()
            except Exception:  # noqa: BLE001 – die Prüfung darf nie enden
                log.exception("Verbund-Prüfung")
            await asyncio.sleep(PRUEF_ABSTAND_S)

    async def abgleichen(self, an: str) -> dict:
        """Alles Neue eines Partners holen. Ein Fehler steht danach in dessen Stand, der nächste Versuch folgt von selbst."""
        name, _ = self._bereit(an)
        try:
            return await self.abgleich.holen(name, lambda daten: self.anfrage(name, "abgleich", daten))
        except (VerbundFehler, ValueError, StoreError) as exc:
            self.abgleich.stand[name.lower()]["fehler"] = str(exc)[:300]
            log.warning("Abgleich mit %s: %s", name, exc)
            return dict(self.abgleich.stand[name.lower()])

    async def senden(self, an: str, text, antwort_auf: str | None = None, ende: bool = False, von: str = "") -> dict:
        """Nachricht an einen anderen Geist. Mit ``antwort_auf`` (ID einer empfangenen Nachricht) gehört sie zu deren
        Faden; Partner und Runde ergeben sich daraus. ``wartet``: Der Partner ist gerade nicht da, sie geht später hinaus."""
        text = lesbar(text)
        if not text:
            raise VerbundFehler("Leere Nachricht")
        if len(text) > TEXT_MAX:
            raise VerbundFehler(f"Nachricht zu lang (höchstens {TEXT_MAX} Zeichen)")
        if antwort_auf:
            vorher = self.store.verbund_nachricht(str(antwort_auf))
            if vorher is None:
                raise VerbundFehler(f"Nachricht {antwort_auf!r} gibt es nicht")
            an, faden, runde = vorher["partner"], vorher["faden"], int(vorher["runde"]) + 1
            if vorher.get("ende"):
                raise VerbundFehler(f"{an} hat dieses Gespräch beendet")
        else:
            faden, runde = neue_id(), 1
        name, _ = self._bereit(an)
        if runde > self.vc.runden_max:
            raise VerbundFehler(f"Das Gespräch mit {name} hat die Höchstzahl von {self.vc.runden_max} Nachrichten "
                                "erreicht", 429)
        self._grenze_pruefen(name, "nachricht", "aus")
        nid = neue_id()
        ende = bool(ende) or runde >= self.vc.runden_max
        daten = {"id": nid, "text": text, "faden": faden, "runde": runde, "antwort_auf": antwort_auf or None,
                 "ende": ende, "geschrieben": round(time.time())}
        eintrag = {**daten, "ts": time.time(), "richtung": "aus", "partner": name, "art": "nachricht", "von": von}
        stand = self._stand.get(name.lower(), {})
        grund = str(stand.get("fehler") or "nicht erreichbar") if time.time() - (stand.get("weg") or 0) < WEG_S else ""
        if not grund:
            self._benutzt(f"Nachricht an {name}")
            try:
                await self.anfrage(name, "nachricht", daten)
            except VerbundFehler as exc:
                if not exc.spaeter:
                    raise
                grund = str(exc)
        if grund:                                # nicht verwerfen – live gingen so in vier Tagen über 60 Nachrichten verloren
            if len(self.store.verbund_wartend(name)) >= AUFHEBEN_MAX:
                raise VerbundFehler(f"{grund} – und es warten schon {AUFHEBEN_MAX} Nachrichten auf {name}", 503)
            self.store.verbund_add({**eintrag, "zustellung": "wartet"})
        else:
            self.store.verbund_add(eintrag)
            await self._gesendet(eintrag)
        return {"id": nid, "faden": faden, "runde": runde, "ende": ende, "an": name, "wartet": bool(grund), "grund": grund}

    async def _gesendet(self, e: dict):
        self._faden_merken(e["faden"], e["partner"], e["ende"], "aus", e["runde"], e["text"])
        await self.publish("verbund.gesendet", {k: e[k] for k in ("id", "text", "faden", "runde", "ende")} | {"an": e["partner"]})

    async def zustellen(self, an: str) -> int:
        """Aufgehobenes nachliefern, Ältestes zuerst. Kam eine Nachricht doch schon an, erkennt der Partner sie an der ID."""
        anzahl = 0
        for e in self.store.verbund_wartend(an):
            if time.time() - e["ts"] > AUFHEBEN_S:
                self.store.verbund_zustellung(e["id"], "verfallen")
                continue
            try:
                await self.anfrage(an, "nachricht", {k: e.get(k) for k in ("id", "text", "faden", "runde", "antwort_auf", "ende", "geschrieben")})
            except VerbundFehler as exc:
                if exc.spaeter or exc.status in (403, 429):
                    break                        # gleich ist auch die nächste nicht dran – später weiter
                self.store.verbund_zustellung(e["id"], f"abgelehnt: {exc}"[:300])
                continue
            self.store.verbund_zustellung(e["id"], "")
            await self._gesendet(e)
            anzahl += 1
        if anzahl:
            log.info("%d aufgehobene Nachrichten an %s zugestellt", anzahl, an)
        return anzahl

    def unbeantwortet(self) -> list[dict]:
        """Nachrichten der Partner, auf die von hier noch nichts zurückging – so, wie sie als Ereignis kamen, älteste zuerst."""
        erlaubt = {n.lower() for n, p in self.vc.partner.items() if p.erlaubt} if self.vc.aktiv else set()
        return [{"id": e["id"], "von": e["partner"], "text": e["text"], "faden": e["faden"], "runde": e["runde"],
                 "antwort_auf": e.get("antwort_auf"), "ende": False, "runden_max": self.vc.runden_max,
                 "geschrieben": e.get("geschrieben") or e["ts"]}
                for e in self.store.verbund_unbeantwortet(time.time() - UNBEANTWORTET_S)
                if e["partner"].lower() in erlaubt and int(e["runde"]) < self.vc.runden_max]

    async def wissen_holen(self, von: str, art: str, suche: str = "", name: str = "", faden=None) -> dict:
        """Wissen eines Partners abfragen; ``faden`` ordnet die Abfrage einem Gespräch zu (nur für den Verlauf)."""
        partner, _ = self._bereit(von)
        faden = _faden_id(faden)
        if art not in WISSEN_ARTEN:
            raise VerbundFehler(f"Unbekannte Art {art!r} (erlaubt: {', '.join(WISSEN_ARTEN)})")
        daten = {"art": art, "suche": str(suche or "")[:200], "name": str(name or "")[:41], **({"faden": faden} if faden else {})}
        if self.abgleich and (self.store.zeiger(partner) or {}).get("abgeglichen"):
            erg = await asyncio.to_thread(self.wissen, art, {**daten, "von": partner})        # aus der eigenen Kopie
        else:
            self._grenze_pruefen(partner, "wissen", "aus")
            self._benutzt(f"Wissensabfrage an {partner}")
            erg = await self.anfrage(partner, "wissen", daten)
        self.store.verbund_add({"id": neue_id(), "ts": time.time(), "richtung": "aus", "partner": partner, "art": "wissen",
                                "text": _wissen_text(art, suche, name, erg), "faden": faden})
        return erg

    # -- Eingehend ----------------------------------------------------------------------------------------------
    async def eingang(self, kopf, inhalt: bytes) -> tuple[int, dict, dict]:
        """Bearbeitet ``POST /api/verbund``; liefert Status, Antwort und (Signatur-)Kopfzeilen."""
        von, einmal = str(kopf.get("x-verbund-von") or ""), str(kopf.get("x-verbund-einmal") or "")
        gefunden = self.partner(von) if NAME_MUSTER.match(von) else None
        # Unterschreiben kann die Antwort nur, wer den Absender kennt – Unbekannte bekommen eine nackte Ablehnung
        if not self.vc.aktiv:
            return self._antwort(gefunden, einmal, 503, {"error": f"Verbund bei {self.name or 'der Gegenstelle'} abgeschaltet"})
        if gefunden is None or not gefunden[1].schluessel:
            return 401, {"error": "nicht berechtigt"}, {}
        name, p = gefunden
        zeit = str(kopf.get("x-verbund-zeit") or "")
        erwartet = signatur(p.schluessel, zeit, einmal, von.lower(), str(kopf.get("x-verbund-an") or "").lower(), inhalt=inhalt)
        if not hmac.compare_digest(str(kopf.get("x-verbund-signatur") or ""), erwartet):
            return 401, {"error": "nicht berechtigt"}, {}
        if str(kopf.get("x-verbund-an") or "").lower() != self.name.lower() or not self.name:
            return self._antwort(gefunden, einmal, 401, {"error": f"falscher Empfänger (hier: {self.name or 'ohne Namen'})"})
        try:
            abweichung = abs(time.time() - int(zeit))
        except ValueError:
            abweichung = 10 ** 9
        if abweichung > ZEIT_TOLERANZ_S:
            return self._antwort(gefunden, einmal, 401, {"error": "Uhrzeit weicht zu stark ab"})
        jetzt = time.time()
        for e, t in list(self._einmal.items()):
            if jetzt - t > EINMAL_GUELTIG_S:
                del self._einmal[e]
        if not re.fullmatch(r"[0-9a-f]{32}", einmal) or einmal in self._einmal:
            return self._antwort(gefunden, einmal, 401, {"error": "Anfrage wiederholt"})
        self._einmal[einmal] = jetzt
        if not p.erlaubt:
            return self._antwort(gefunden, einmal, 403, {"error": f"{self.name} hat die Verbindung zu {name} gesperrt"})
        if self.ist_pausiert():
            return self._antwort(gefunden, einmal, 503, {"error": f"{self.name} ist pausiert"})
        try:
            anfrage = json.loads(inhalt)
            methode, daten = anfrage.get("methode"), anfrage.get("daten") or {}
            if not isinstance(daten, dict):
                raise ValueError
        except (ValueError, AttributeError):
            return self._antwort(gefunden, einmal, 400, {"error": "ungültige Anfrage"})
        self._merke(name, erreichbar=True, kontakt=jetzt, weg=0.0)
        try:
            if methode == "hallo":
                ergebnis = {"name": self.name, "version": self.version, "runden_max": self.vc.runden_max,
                            "abgleich": self.abgleich is not None}
            elif methode == "abgleich" and self.abgleich:
                schluessel = (name.lower(), "abgleich", "ein")
                if not self._grenze.frei(schluessel, ABGLEICHE_PRO_STUNDE):
                    raise VerbundFehler("zu viele Abgleiche", 429)
                self._grenze.zaehlen(schluessel)
                ergebnis = await self.abgleich.paket(name, daten)
            elif methode == "sicherung" and self.sicherung:
                schluessel = (name.lower(), "sicherung", "ein")
                if not self._grenze.frei(schluessel, SICHERUNGEN_PRO_STUNDE):
                    raise VerbundFehler("zu viele Anfragen zur Sicherung", 429)
                self._grenze.zaehlen(schluessel)
                self._benutzt(f"Sicherung von {name}")
                ergebnis = await self.sicherung(name, daten)
            elif methode == "nachricht":
                ergebnis = await self._nachricht_ein(name, daten)
            elif methode == "wissen":
                ergebnis = await self._wissen_ein(name, daten)
            else:
                raise VerbundFehler(f"unbekannte Methode {methode!r}", 404)
        except VerbundFehler as exc:
            return self._antwort(gefunden, einmal, exc.status, {"error": str(exc)})
        return self._antwort(gefunden, einmal, 200, {"ergebnis": ergebnis})

    def _antwort(self, gefunden, einmal: str, status: int, daten: dict) -> tuple[int, dict, dict]:
        if gefunden is None or not gefunden[1].schluessel:
            return status, daten, {}
        name, p = gefunden
        inhalt = json.dumps(daten, ensure_ascii=False).encode()
        return status, daten, {"X-Verbund-Signatur": signatur(p.schluessel, "antwort", einmal, self.name.lower(), name.lower(),
                                                               inhalt=inhalt), "_inhalt": inhalt}

    async def _nachricht_ein(self, partner: str, d: dict) -> dict:
        nid, faden = str(d.get("id") or ""), str(d.get("faden") or "")
        text = str(d.get("text") or "").strip()
        if not ID_MUSTER.match(nid) or not ID_MUSTER.match(faden) or not text:
            raise VerbundFehler("Nachricht unvollständig (id, faden, text)")
        if len(text) > TEXT_MAX:
            raise VerbundFehler(f"Nachricht zu lang (höchstens {TEXT_MAX} Zeichen)")
        runde = d.get("runde")
        if not isinstance(runde, int) or isinstance(runde, bool) or runde < 1:
            raise VerbundFehler("Runde fehlt")
        if runde > self.vc.runden_max:
            raise VerbundFehler(f"Gespräch zu lang: {self.name} nimmt höchstens {self.vc.runden_max} Nachrichten je "
                                "Faden an", 429)
        if self.store.verbund_nachricht(nid) is not None:
            return {"angenommen": True, "doppelt": True}
        antwort_auf = d.get("antwort_auf")
        antwort_auf = antwort_auf if isinstance(antwort_auf, str) and ID_MUSTER.match(antwort_auf) else None
        self._grenze_pruefen(partner, "nachricht", "ein")
        self._benutzt(f"Nachricht von {partner}")
        ende = bool(d.get("ende")) or runde >= self.vc.runden_max
        geschrieben = d.get("geschrieben")       # nachgeliefert: älter als jetzt (nie in der Zukunft)
        geschrieben = min(time.time(), geschrieben) if isinstance(geschrieben, (int, float)) and 0 < geschrieben < 1e11 else time.time()
        eintrag = {"id": nid, "ts": time.time(), "richtung": "ein", "partner": partner, "art": "nachricht",
                   "text": text, "faden": faden, "runde": runde, "antwort_auf": antwort_auf, "ende": ende, "geschrieben": geschrieben}
        self.store.verbund_add(eintrag)
        self._faden_merken(faden, partner, ende, "ein", runde, text)
        await self.publish("verbund.nachricht", {"id": nid, "von": partner, "text": text, "faden": faden, "runde": runde,
                                                 "antwort_auf": antwort_auf, "ende": ende, "geschrieben": geschrieben,
                                                 "runden_max": self.vc.runden_max})
        return {"angenommen": True}

    async def _wissen_ein(self, partner: str, d: dict) -> dict:
        art = str(d.get("art") or "")
        if art not in WISSEN_ARTEN:
            raise VerbundFehler(f"Unbekannte Art {art!r}")
        self._grenze_pruefen(partner, "wissen", "ein")
        self._benutzt(f"Wissensabfrage von {partner}")
        erg = await asyncio.to_thread(self.wissen, art, {"suche": str(d.get("suche") or "")[:200], "name": str(d.get("name") or "")[:41]})
        self.store.verbund_add({"id": neue_id(), "ts": time.time(), "richtung": "ein", "partner": partner, "art": "wissen",
                                "text": _wissen_text(art, d.get("suche"), d.get("name"), erg),
                                "faden": _faden_id(d.get("faden"))})
        return erg


def _faden_id(wert) -> str | None:
    """Gesprächsfaden einer Wissensabfrage – nur eine gültige ID, sonst keiner."""
    return wert if isinstance(wert, str) and ID_MUSTER.match(wert) else None


def _wissen_text(art: str, suche, name, erg: dict) -> str:
    """Kurzbeschreibung einer Wissensabfrage für den Verlauf."""
    if art == "faehigkeit":
        return f"Fähigkeit „{name}“ abgefragt" + ("" if erg.get("code") else " (nicht vorhanden)")
    anzahl = len(erg.get("liste") or []) if isinstance(erg.get("liste"), list) else 0
    return f"{WISSEN_NAMEN.get(art, art)} abgefragt" + (f" (Suche „{str(suche)[:80]}“)" if suche else "") + f": {anzahl} Treffer"
