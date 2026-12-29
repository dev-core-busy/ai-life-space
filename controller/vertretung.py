"""Vertretung – spricht für den Menschen mit dem Geist, solange der keine Zeit hat (0.12.0).

Der Erzieher (``erziehung.py``) übt wie ein Lehrer. Was dem Geist sonst fehlt, ist sein Mensch: jemand, der von sich aus
etwas will, knapp und auch mal ungeduldig antwortet, Fragen beantwortet und sagt, wenn etwas daneben war. Die Vertretung ist
eine Rolle des einen aktiven LLM, geführt vom CONTROLLER, gebildet nach den wirklichen Nachrichten des Menschen:

* Handbuch: höchstens ``REGELN_MAX`` Paare „in dieser Lage – so verhält er sich“, jedes mit einem WÖRTLICHEN Beispiel, das
  der Controller im Verlauf nachschlägt (erfundene fallen weg). Dazu je Nachricht ähnliche echte Situationen und seine
  Berichtigungen. (Nach RealUserSim, arXiv 2605.20204, und arXiv 2603.01289: Regeln mit Beispielen plus Abruf ähnlicher
  Nachrichten trafen am besten; ohne Beispiele wird es eine Karikatur, zu freundlich und zu lang.)
* Anlässe, der wichtigste zuerst: eine Hilfe-Bitte des Geistes, eine unbeantwortete Frage im Dialog, sonst ein Gespräch.
* Was nur der Mensch wissen oder entscheiden kann, erfindet sie nicht: Es landet in „Fragen an dich“ (Geist → Vertretung).
* Profil: Länge, Fragen, Zustimmung und Widerspruch zählt der CONTROLLER an seinen Nachrichten (``profil``) und hält sie auch
  durch. Vom LLM geschätzt wurde aus einem knappen, geduldigen Menschen ein Prüfer, der Absätze lang Belege verlangt (0.12.0).
* Treue: An zurückgehaltenen Nachrichten (jede fünfte, sie stehen in keinem Prompt) sagt sie mit Wahrscheinlichkeiten voraus,
  wie er reagiert hat. Gemessen wird gegen die Grundrate – ob sie ihn wirklich trifft, ist damit keine Behauptung.

* Erfahrung: Ihre Nachrichten gelten als passend, ohne dass der Mensch es bestätigen muss (0.12.12); berichtigen kann er sie weiter.
  Was er früher ausdrücklich bestätigt oder berichtigt hat, bekommen die Vertretungen im Verbund (``erfahrung``). Vorbild sind
  nur diese Urteile von ihm, nie Nachrichten ohne Urteil: Sonst ahmte sie mit der Zeit nur noch sich selbst nach.

Grenzen: Sie gibt sich nie als der Mensch aus, entscheidet keine Freigaben, legt keine Vorgaben fest und steht nicht im
Dialog. Gespräche mit ihr zählen für Entwicklungsstufen nur getrennt und „vorläufig“ (``entwicklung.py``). Der Mensch hat
immer Vorrang: Ist er da, beginnt nichts und Laufendes endet. Verlauf in der Tabelle ``erziehung``, alles Übrige in
``data/vertretung.json`` – für Skripte nicht erreichbar.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import random
import re
import time
import uuid
from pathlib import Path
from typing import Awaitable, Callable

from lifespace import kognition

from .geistantwort import BEGINN_S, GeistAntwort
from .llm import WARTEN_S
from .store import SHARED, Store

log = logging.getLogger(__name__)

VON = "vertretung"
RANG = 6.0
STUNDEN = range(7, 22)
PRUEF_ABSTAND_S = 600
SITZUNG_ABSTAND_S = 2 * 3600
WECHSEL = {"hilfe": 3, "frage": 3, "gespraech": 6}
NACHRICHTEN_MIN = 12                    # mit weniger echten Nachrichten kennt sie ihn nicht
REGELN_MAX, REGELN_MIN = 15, 4
HANDBUCH_NEU_AB, HANDBUCH_ABSTAND_S = 8, 24 * 3600      # nach so vielen neuen Nachrichten, höchstens täglich
AEHNLICHE = 8
GESPRAECH_PAUSE_S = 1800                # nach so langer Stille beginnt er ein neues Gespräch
VERLAUF_WECHSEL = 3
EINORDNEN_JE_LAUF = 60
THEMEN_MEIDEN = 8                       # so viele frühere Gespräche geben ihre Themen erst wieder frei
BESCHWERDEN_MAX = 2                     # so oft hintereinander, dann lässt er es gut sein (gemessen: drei in Folge sind selten)
AUTOMATISCH = re.compile(r"^Deine Leinwand „.*?“ meldet einen Fehler", re.S)     # schreibt die Oberfläche auf Knopfdruck, nicht er
HILFE_NACH_S = 1800                     # so lange hat der Mensch selbst Gelegenheit zu antworten
FRAGE_NACH_S, FRAGE_BIS_S = 2 * 3600, 72 * 3600
ZURUECK_JEDE = 5                        # jede fünfte Nachricht dient nur der Messung
TREUE_JE_LAUF, TREUE_ABSTAND_S, TREUE_FENSTER, TREUE_MIN = 10, 24 * 3600, 60, 30
LAGE_ANTEIL = 1 / 3                     # so viel zählt ihre Einschätzung der Lage, der Rest ist seine Grundrate (an 161 Reaktionen gemessen)
TREUE_VORSPRUNG = 0.05                  # um so viel (anteilig) kleiner als bei der Grundrate muss ihr Fehler sein, sonst nicht verlässlich
SITZUNGEN_MERKEN, FRAGEN_MAX, KORREKTUREN_MAX, ERLEDIGT_MERKEN = 100, 20, 50, 300
PASST_MAX = 60                          # so viele von ihm bestätigte Nachrichten merkt sie sich (und gibt sie im Verbund weiter)
PASST_ZEIGEN, PASST_GENUG = 5, 10       # je Lage im Prompt; mit so vielen eigenen braucht sie die der Partner nicht
AUFGABEN_PRO_TAG = 2
REAKTIONEN = ("zufrieden", "unzufrieden", "sachlich")

ROLLE = """Du vertrittst einen Menschen im Gespräch mit seinem künstlichen Geist, solange er keine Zeit hat. Der Geist weiß, dass du
eine KI bist, die seinen Menschen vertritt; fragt er danach, sag es offen. Verhalte dich im Gespräch aber so, wie dieser Mensch es täte.

- Schreib wie er: gleiche Länge, gleicher Ton, gleiche Wortwahl. Ein Gedanke je Nachricht. Seine Tippfehler ahmst du nicht nach.
- Sei so freundlich, so geduldig und so streng wie er – nicht mehr und nicht weniger. Die gemessenen Zahlen unten gelten. Er ist kein Prüfer:
  Er verlangt keine Protokolle, Rohdaten oder Listen und diktiert keine Antwortform, außer er tut das in den Beispielen wirklich.
- Reagiere auf das, was der Geist wirklich gesagt hat. Ist etwas daneben, sag es einmal kurz. Ist es gut, stimm zu oder mach einfach weiter.
- Erfinde nichts: keine Erlebnisse, Termine, Gefühle, Zusagen oder persönlichen Ansichten des Menschen, und nichts, was der Geist angeblich
  gesagt oder getan hat. Fragt der Geist nach so etwas und steht es nicht unten, sag, dass du ihn fragst, und trag es in "frage_an_mensch" ein.
  Du siehst und tust auch nichts außerhalb des Gesprächs: Versprich nichts („das kläre ich“, „ich schalte das frei“), denn niemand löst es ein.
- In seinem Container darf der Geist alles ohne Freigabe: Dateien, Skripte, Fähigkeiten, Werkzeuge. Glaubt er, ihm fehle dafür eine Erlaubnis,
  sag ihm, dass er keine braucht und einfach anfangen soll. Frag den Menschen nie nach solchen Freigaben.
- Entscheide nichts, was nur der Mensch entscheiden darf (Freigaben, Käufe, dauerhafte Regeln, Persönliches). Solches gehört in "frage_an_mensch".
- Keine Regieanweisungen, keine Anführungszeichen um die Nachricht, keine Aussagen darüber, ob der Geist Bewusstsein hat."""

FORM = ('Antworte nur mit JSON: {"urteil": "passt"|"daneben"|"unklar", "nachricht": "deine nächste Nachricht an den Geist", '
        '"frage_an_mensch": "nur wenn etwas offen ist, das allein der Mensch wissen oder entscheiden kann, sonst leer", "aufgabe": "nur wenn du ihm in dieser '
        'Nachricht etwas aufträgst, das echte Arbeit braucht (bauen, lernen, herausfinden): der Auftrag in einem Satz, sonst leer", "ende": true|false}. '
        '"urteil" bewertet die letzte Antwort des Geistes so, wie dieser Mensch sie aufnähme (bei der ersten Nachricht "unklar"): "daneben" nur, wenn '
        'er sich wirklich beschweren würde. "ende": true, sobald er das Gespräch hier beenden würde.')
# Live (25.12.): „Dateizugriff kläre ich“ – danach wartete der Geist auf eine Freigabe, die es gar nicht gibt, und der Mensch bekam die Frage
# danach. Dem Prompt allein ist das nicht zu überlassen.
ZUSAGE = re.compile(r"\bich\s+(?:\w+\s+){0,4}?(?:klär|kümmer|besorg|veranlass|organisier|genehmig)\w*|\b(?:klär|kümmer|besorg|veranlass|organisier|genehmig)\w*\s+ich\b"
                    r"|\bich\b[^.!?]{0,60}\bfrei(?:geb|schalt)|\b(?:ich\s+(?:gebe?|schalte?)|(?:gebe?|schalte?)\s+ich)\b[^.!?]{0,60}\bfrei\b", re.I)
FREIGABE = re.compile(r"freigab|freigeb|freigegeb|freischalt|freigeschalt|berechtigung|genehmig|zugriffsrecht", re.I)
OHNE_ZUSAGE = "Das kann ich dir nicht zusagen. Eine Freigabe brauchst du in deinem Container aber nicht, mach einfach weiter."


def ohne_zusagen(text: str) -> str:
    """Nimmt Sätze heraus, in denen die Vertretung etwas verspricht, das sie nicht tun kann."""
    if not ZUSAGE.search(text):
        return text
    return " ".join(s for s in re.split(r"(?<=[.!?])\s+", text) if not ZUSAGE.search(s)).strip() or OHNE_ZUSAGE


ARTEN = ('"zufrieden" (stimmt zu, bedankt sich, geht darauf ein), "unzufrieden" (widerspricht, beschwert sich, berichtigt, wiederholt sich) oder '
         '"sachlich" (neues Thema, neue Frage oder Bitte ohne erkennbare Wertung)')


# Welche Haltung dran ist, lost der Controller nach seinen gezählten Häufigkeiten aus. Dem Modell überlassen, beschwerte sie sich in
# 58–68 % der Fälle (er in 42 %) und brachte kaum je etwas Eigenes ein. „urteil“ bleibt davon unberührt.
HALTUNG = {
    "sachlich": "Geh diesmal ohne Lob und ohne Kritik weiter, wie er es meistens tut: Bring etwas Eigenes ein (eine Bitte, eine Frage oder ein neues Thema aus dem, was "
                "ihm wichtig ist) oder antworte einfach auf das, was der Geist gefragt hat.",
    "zufrieden": "Diesmal stimmst du zu, gehst darauf ein oder bedankst dich kurz – so knapp wie er. Nur wenn die Antwort offensichtlich falsch oder "
                 "unbrauchbar ist, geh stattdessen ohne Wertung weiter.",
    "unzufrieden": "Diesmal darfst du widersprechen oder berichtigen, wenn an der letzten Antwort wirklich etwas stört – einmal, kurz, mit dem, was er stattdessen "
                   "will. Stört nichts, geh ohne Wertung weiter und bring etwas Eigenes ein."}


class VertretungFehler(ValueError):
    pass


def _zahl(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _glatt(text) -> str:
    return re.sub(r"\W+", " ", str(text or "")).strip().lower()


def nachrichten(dialog: list[dict]) -> list[dict]:
    """Echte Nachrichten des Menschen mit dem, was davor war: {nr, ts, text, davor (Geist), vorher (Mensch), beginn, gesprochen, verlauf}."""
    out, geist, mensch, verlauf = [], "", "", []
    for e in dialog:
        d = e.get("data") if isinstance(e.get("data"), dict) else {}
        text, gesprochen = "", False
        if e.get("topic") == "dialog.eingabe":
            if e.get("von") == "admin" and d.get("von") not in kognition.INTERNE_PARTNER and not d.get("freigabe_antwort") and not d.get("leinwand"):
                text = str(d.get("text") or "").strip()
        elif d.get("kanal") == "sprache":                      # Gesprochenes steht nur an der Antwort
            text, gesprochen = str(d.get("auf") or "").strip(), True
        if text and not AUTOMATISCH.match(text):
            beginn = not out or _zahl(e.get("ts")) - _zahl(out[-1]["ts"]) > GESPRAECH_PAUSE_S
            if beginn:
                verlauf = verlauf[-1:] if verlauf and verlauf[-1][0] == "Geist" else []      # nur, worauf er jetzt antwortet
            out.append({"nr": e.get("id"), "ts": e.get("ts"), "text": text[:1500], "davor": geist[:800], "vorher": "" if beginn else mensch[:400],
                        "beginn": beginn, "gesprochen": gesprochen, "verlauf": verlauf[-2 * VERLAUF_WECHSEL:]})
            mensch = text
            verlauf = verlauf + [("Er", text[:400])]
        if e.get("topic") == "dialog.antwort" and d.get("an") not in kognition.INTERNE_PARTNER:
            geist = str(d.get("text") or "").strip()
            verlauf = verlauf + [("Geist", geist[:600])]
    return out


def zurueckgehalten(n: dict) -> bool:
    return isinstance(n.get("nr"), int) and n["nr"] % ZURUECK_JEDE == 0


def aehnliche(alle: list[dict], lage: str, n: int = AEHNLICHE, beginn: bool | None = None) -> list[dict]:
    """Echte Situationen, in denen es um Ähnliches ging. Seltene Wörter zählen mehr als häufige, dazu ob das Gespräch gerade erst
    beginnt; bei Gleichstand die neueren. Gibt es nicht genug Ähnliches, füllen die jüngsten auf – Beispiele braucht sie immer."""
    stellen = [(set(kognition.stichwoerter(m["davor"], 40)), set(kognition.stichwoerter(m["text"], 30))) for m in alle]
    haeufig: dict[str, int] = {}
    for a, b in stellen:
        for w in a | b:
            haeufig[w] = haeufig.get(w, 0) + 1
    worte = set(kognition.stichwoerter(lage, 30))

    def wert(i: int) -> float:
        a, b = stellen[i]
        gemeinsam = sum(math.log(1 + len(alle) / haeufig[w]) * (1.0 if w in a else 0.5) for w in worte & (a | b))
        return round(gemeinsam / math.sqrt(1 + len(a | b)) + (0.5 if beginn is not None and alle[i].get("beginn") == beginn else 0.0), 6)
    return [alle[i] for i in sorted(range(len(alle)), key=lambda i: (-wert(i), -i))[:n]]


def grundrate(alle: list[dict], reaktionen: dict, beginn: bool) -> dict:
    """Wie oft er so reagiert – getrennt danach, ob das Gespräch erst beginnt (dann geht er viel öfter ohne Wertung weiter)."""
    r = [w for m in alle if m["beginn"] == beginn and (w := reaktionen.get(str(m["nr"]))) in REAKTIONEN]
    return {k: round((r.count(k) + 1) / (len(r) + len(REAKTIONEN)), 3) for k in REAKTIONEN} if r else {}


def profil(alle: list[dict], reaktionen: dict) -> dict:
    """Was sich an ihm zählen lässt – ohne LLM. ``reaktionen``: {nr: zufrieden|unzufrieden|sachlich}."""
    laengen = sorted(len(m["text"].split()) for m in alle)
    if not laengen:
        return {}
    r = [(m, reaktionen.get(str(m["nr"]))) for m in alle if reaktionen.get(str(m["nr"])) in REAKTIONEN]
    nach = [b for (m, a), (k, b) in zip(r, r[1:]) if a == "unzufrieden" and not k["beginn"]]
    return {"anzahl": len(alle), "mitte": laengen[len(laengen) // 2], "lang": laengen[min(len(laengen) - 1, int(len(laengen) * 0.9))],
            "fragen": round(sum("?" in m["text"] for m in alle) / len(alle), 2),
            "reaktionen": {k: round(sum(x == k for _, x in r) / len(r), 2) for k in REAKTIONEN} if r else {},
            "beharrt": round(sum(x == "unzufrieden" for x in nach) / len(nach), 2) if len(nach) >= 5 else None}


def handbuch_aus(antwort, alle: list[dict]) -> dict | None:
    """Nur Regeln mit einem Beispiel, das er wirklich so geschrieben hat."""
    if not isinstance(antwort, dict) or not isinstance(antwort.get("regeln"), list):
        return None
    echt = [_glatt(m["text"]) for m in alle]
    regeln = []
    for r in antwort["regeln"]:
        if not isinstance(r, dict) or not all(isinstance(r.get(k), str) and r[k].strip() for k in ("lage", "so", "beispiel")):
            continue
        beispiel = _glatt(r["beispiel"])
        if beispiel and any(beispiel in e for e in echt) and all(_glatt(x["beispiel"]) != beispiel for x in regeln):
            regeln.append({k: r[k].strip()[:300] for k in ("lage", "so", "beispiel")})
    if len(regeln) < REGELN_MIN:
        return None
    anliegen = [str(a).strip()[:200] for a in antwort.get("anliegen") or [] if str(a).strip()] if isinstance(antwort.get("anliegen"), list) else []
    return {"stil": str(antwort.get("stil") or "").strip()[:600], "regeln": regeln[:REGELN_MAX], "anliegen": anliegen[:8]}


def erfahrung_geprueft(wert) -> dict | None:
    """Erfahrung eines Partners in verlässlicher Form (kommt über die Leitung)."""
    if not isinstance(wert, dict):
        return None

    def liste(name: str, felder: tuple, n: int) -> list[dict]:
        roh = wert.get(name) if isinstance(wert.get(name), list) else []
        return [{**{f: x[f][:600] for f in felder}, "ts": min(_zahl(x.get("ts")), time.time())} for x in roh[-n:]
                if isinstance(x, dict) and all(isinstance(x.get(f), str) and x[f].strip() for f in felder)]
    return {"passt": liste("passt", ("lage", "text"), PASST_MAX), "korrekturen": liste("korrekturen", ("lage", "statt", "so"), KORREKTUREN_MAX)}


class Vertretung:
    def __init__(self, store: Store, publish: Callable[[str, dict], Awaitable], llm, data_dir: Path, *, aktiv: Callable[[], bool],
                 sitzungen_pro_tag: Callable[[], int], mensch_da: Callable[[], bool], ist_pausiert: Callable[[], bool],
                 vorgaben: Callable[[], list[dict]] = list, belegt: Callable[[], bool] = lambda: False,
                 budget_frei: Callable[[], bool] = lambda: True):
        self.store, self.publish, self.llm = store, publish, llm
        self.aktiv, self.sitzungen_pro_tag, self.mensch_da, self.ist_pausiert = aktiv, sitzungen_pro_tag, mensch_da, ist_pausiert
        self.vorgaben, self.belegt, self.budget_frei = vorgaben, belegt, budget_frei
        self.pfad = Path(data_dir) / "vertretung.json"
        self.laeuft: str | None = None
        self.fehler = ""
        self._warten = GeistAntwort(VON)
        self._hand: asyncio.Task | None = None
        try:
            z = json.loads(self.pfad.read_text())
            self.z = z if isinstance(z, dict) else {}
        except (OSError, ValueError):
            self.z = {}
        self._bestaetigtes_sammeln()

    # -- Zustand -------------------------------------------------------------
    def _speichern(self):
        tmp = self.pfad.with_suffix(".tmp")
        tmp.touch(mode=0o600)
        tmp.write_text(json.dumps(self.z, ensure_ascii=False))
        os.replace(tmp, self.pfad)

    def _liste(self, name: str) -> list:
        if not isinstance(self.z.get(name), list):
            self.z[name] = []
        return self.z[name]

    def nachrichten(self) -> list[dict]:
        return nachrichten(self.store.dialog())

    # -- Erfahrung: was der Mensch bestätigt oder berichtigt hat ---------------
    def _bestaetigtes_sammeln(self):
        """Einmalig: Bis 0.12.11 bestätigte er einzeln, gemerkt wurde nur der Zeitpunkt. Jetzt zählt der Wortlaut."""
        zeiten = {b.get("ts") for b in self._liste("bewertet") if isinstance(b, dict) and not b.get("so")}
        if "passt" in self.z or not zeiten:
            return
        passt = []
        for s in self._liste("sitzungen"):
            n = self.store.erziehung_nachrichten(str(s.get("id"))) if isinstance(s, dict) else []
            passt += [{"ts": x["ts"], "lage": n[i - 1]["text"][-400:] if i else "(Beginn des Gesprächs)", "text": x["text"][:400]}
                      for i, x in enumerate(n) if x["rolle"] == VON and x["ts"] in zeiten]
        self.z["passt"] = sorted(passt, key=lambda x: x["ts"])[-PASST_MAX:]
        self._speichern()

    def erfahrung(self) -> dict:
        """Für die Vertretungen der Partner – nur Eigenes, nie von einem Partner Übernommenes (sonst ginge es im Kreis)."""
        return {"passt": self._liste("passt")[-PASST_MAX:], "korrekturen": self._liste("korrekturen")[-KORREKTUREN_MAX:]}

    def _partner(self) -> dict:
        return self.z["partner"] if isinstance(self.z.get("partner"), dict) else {}

    def erfahrung_von(self, partner: str) -> dict | None:
        return self._partner().get(partner.lower())

    def erfahrung_uebernehmen(self, partner: str, wert) -> bool:
        if (neu := erfahrung_geprueft(wert)) is None or neu == self.erfahrung_von(partner):
            return False
        self.z["partner"] = {**self._partner(), partner.lower(): neu}
        self._speichern()
        return True

    def _vorbilder(self) -> list[dict]:
        """Von ihm bestätigte Nachrichten der Partner – nur solange sie selbst kaum welche hat."""
        if len(self._liste("passt")) >= PASST_GENUG:
            return []
        return [{"davor": x["lage"], "text": x["text"], "beginn": x["lage"].startswith("(Beginn")} for p in self._partner().values() for x in p["passt"]]

    def _berichtigungen(self) -> list[dict]:
        alle = [x for x in self._liste("korrekturen") if isinstance(x, dict)] + [x for p in self._partner().values() for x in p["korrekturen"]]
        return sorted(alle, key=lambda x: _zahl(x.get("ts")))

    def heute(self, jetzt: float) -> int:
        tag = time.strftime("%Y-%m-%d", time.localtime(jetzt))
        return sum(time.strftime("%Y-%m-%d", time.localtime(_zahl(s.get("start")))) == tag and bool(s.get("wechsel")) for s in self._liste("sitzungen"))

    def grund_gegen_sitzung(self, jetzt: float | None = None, von_hand: bool = False) -> str | None:
        jetzt = jetzt or time.time()
        if self.laeuft:
            return "Es läuft schon ein Gespräch"
        if self.belegt():
            return "Der Geist wird gerade unterrichtet oder geprüft"
        if self.ist_pausiert():
            return "System pausiert"
        if not getattr(getattr(self.llm, "cfg", None), "aktiv", True):
            return "LLM ist abgeschaltet"
        if not von_hand:
            if not self.aktiv():
                return "Vertretung ist aus"
            if self.mensch_da():
                return "Du bist da – du hast Vorrang"
            if time.localtime(jetzt).tm_hour not in STUNDEN:
                return "Nachtruhe"
            if self.heute(jetzt) >= self.sitzungen_pro_tag():
                return "Tagesgrenze erreicht"
            # Ein Abbruch vor dem ersten Wort (Kontingent, Geist beschäftigt) kostet weder Tagesgrenze noch Abstand
            if jetzt - max([_zahl(s.get("start")) for s in self._liste("sitzungen") if s.get("wechsel")] + [0]) < SITZUNG_ABSTAND_S:
                return "Abstand zum letzten Gespräch"
        if (n := len(self.nachrichten())) < NACHRICHTEN_MIN:
            return f"Sie kennt dich noch zu wenig ({n} von {NACHRICHTEN_MIN} Nachrichten von dir)"
        if not self.budget_frei():
            return "LLM-Kontingent ist für längere Zeit verbraucht"
        return None

    # -- Den Menschen kennen --------------------------------------------------
    async def _llm(self, messages: list[dict], was: str, genau: bool = False, denken: bool | None = None) -> str:
        for versuch in (denken, False):          # manchmal bleibt nach langem Nachdenken nichts übrig – dann ohne
            r = await self.llm.chat(messages, max_tokens=8000, wer="Vertretung", warten_s=WARTEN_S, rang=RANG, was=was, genau=genau, denken=versuch)
            if (text := str(r.get("content") or "")).strip():
                return text
        return ""

    def _handbuch_faellig(self, jetzt: float, alle: list[dict]) -> bool:
        h = self.z.get("handbuch") if isinstance(self.z.get("handbuch"), dict) else None
        if len(alle) < NACHRICHTEN_MIN or jetzt - _zahl(self.z.get("handbuch_versuch")) < (HANDBUCH_ABSTAND_S if h else 3600):
            return False
        return not h or sum(_zahl(m["ts"]) > _zahl(h.get("bis")) for m in alle) >= HANDBUCH_NEU_AB

    async def handbuch_schreiben(self, jetzt: float | None = None) -> bool:
        alle = [m for m in self.nachrichten() if not zurueckgehalten(m)]
        self.z["handbuch_versuch"] = jetzt or time.time()
        self._speichern()
        proben = "\n\n".join((f"Geist: {m['davor'][:250]}\n" if m["davor"] else "") + f"MENSCH{' (gesprochen)' if m['gesprochen'] else ''}: {m['text'][:400]}" for m in alle[-120:])
        antwort = await self._llm([{"role": "user", "content":
            f"Echte Nachrichten eines Menschen an seinen künstlichen Geist, älteste zuerst:\n\n{proben}\n\n"
            "Schreib ein Handbuch, nach dem ihn jemand im Gespräch vertreten kann, ohne dass es auffällt. Es geht darum, WIE er sich verhält: "
            "wie er bittet, nachhakt, sich ärgert, zustimmt, das Thema wechselt, wie lang und wie förmlich er schreibt. Beschreibe ihn, wie er ist, "
            "auch wo er ungeduldig oder knapp ist; beschönige nichts und übertreibe nichts. Achte auf das Übliche, nicht auf die Ausreißer. "
            "Gesprochenes ist oft falsch erkannt: Sinnlose Wörter und Bruchstücke darin gehören nicht zu ihm.\n"
            f"Höchstens {REGELN_MAX} Regeln. \"beispiel\" ist ein WÖRTLICHES Zitat einer seiner Nachrichten oben (höchstens 25 Wörter, unverändert).\n"
            '{"stil": "Länge, Ton, Rechtschreibung in zwei Sätzen", "regeln": [{"lage": "wenn …", "so": "tut er …", "beispiel": "…"}], '
            '"anliegen": ["was ihm über längere Zeit wichtig ist"]}\nAntworte nur mit JSON.'}], "Handbuch über dich")
        neu = handbuch_aus(kognition.json_aus(antwort, None), alle)
        if not neu:
            return False
        self.z["handbuch"] = {**neu, "bis": max(_zahl(m["ts"]) for m in alle), "aus": len(alle), "zeit": time.time()}
        self._speichern()
        return True

    def _bekannt(self, ohne: int | None = None) -> list[dict]:
        """Was sie von ihm kennen darf. ``ohne``: beim Messen auch nicht die Nachrichten gleich daneben – die verraten die gesuchte."""
        alle = self.nachrichten()
        stelle = next((i for i, m in enumerate(alle) if m["nr"] == ohne), None) if ohne is not None else None
        return [m for i, m in enumerate(alle) if not zurueckgehalten(m) and (stelle is None or abs(i - stelle) > 1)]

    def _reaktionen(self) -> dict:
        return self.z["reaktionen"] if isinstance(self.z.get("reaktionen"), dict) else {}

    async def einordnen(self, n: int = EINORDNEN_JE_LAUF) -> int:
        """Wie hat er bisher reagiert? Jede Nachricht einmal; daraus kommen Profil und Grundrate."""
        r = dict(self._reaktionen())
        offen = [m for m in self.nachrichten() if m["davor"] and not zurueckgehalten(m) and str(m["nr"]) not in r][-n:]
        neu = 0
        for m in offen:
            if self.laeuft or self.mensch_da():
                break
            if (w := await self._reaktion_von(m)):
                r[str(m["nr"])], neu = w, neu + 1
                if neu % 10 == 0:
                    self.z["reaktionen"] = dict(r)
                    self._speichern()
        gibt_es = {str(m["nr"]) for m in self.nachrichten()}
        self.z["reaktionen"] = {k: v for k, v in r.items() if k in gibt_es}
        self._speichern()
        return neu

    async def _reaktion_von(self, m: dict) -> str:
        """Was seine wirkliche Nachricht über die Antwort des Geistes sagt."""
        lage = (f"Der Mensch schrieb: {m['vorher']}\n" if m["vorher"] else "") + f"Der Geist antwortete: {m['davor']}"
        d = kognition.json_aus(await self._llm([{"role": "user", "content": f"{lage}\nDarauf schrieb der Mensch: {m['text']}\n\n"
            f"Wie hat er auf die Antwort reagiert? {ARTEN}. Antworte nur mit JSON: {{\"reaktion\": \"…\"}}"}], "Einordnung", genau=True), {})
        w = str(d.get("reaktion") or "").strip().lower() if isinstance(d, dict) else ""
        return w if w in REAKTIONEN else ""

    @staticmethod
    def _profiltext(p: dict, r: dict) -> str:
        """``r``: Grundrate für diese Lage."""
        if not p:
            return ""
        return (f"GEMESSEN AN {p['anzahl']} NACHRICHTEN VON IHM: Die Hälfte hat höchstens {p['mitte']} Wörter, neun von zehn höchstens {p['lang']}. "
                f"{round(p['fragen'] * 100)} % enthalten eine Frage."
                + (f" Von zehn Antworten des Geistes nimmt er etwa {round(r['unzufrieden'] * 10)} mit Widerspruch oder Beschwerde auf, "
                   f"{round(r['zufrieden'] * 10)} mit Zustimmung oder Dank; sonst geht er ohne Wertung weiter (neue Frage, neue Bitte, neues Thema)." if r else "")
                + (f" Nach einer Beschwerde folgt nur in {round(p['beharrt'] * 100)} % der Fälle gleich die nächste." if p["beharrt"] is not None else ""))

    def _bild(self, lage: str, beginn: bool | None = None, ohne: int | None = None) -> str:
        """Alles über den Menschen, was für diese Lage zählt. Zurückgehaltene Nachrichten kommen nicht vor."""
        h = self.z.get("handbuch") if isinstance(self.z.get("handbuch"), dict) else {}
        alle, reaktionen = self._bekannt(ohne), self._reaktionen()
        teile = [t] if (t := self._profiltext(profil(alle, reaktionen), grundrate(alle, reaktionen, bool(beginn)))) else []
        if h:
            teile.append(f"SO SCHREIBT ER: {h.get('stil')}\n" + "\n".join(f"- {r['lage']}: {r['so']} (z. B. „{r['beispiel']}“)" for r in h.get("regeln") or [])
                         + ("\nWas ihm wichtig ist: " + "; ".join(h.get("anliegen") or []) if h.get("anliegen") else ""))
        k = self._berichtigungen()[-8:]
        if k:
            teile.append("SEINE BERICHTIGUNGEN AN DIR (gehen allem anderen vor):\n" + "\n".join(
                f"- Der Geist sagte: „{str(x.get('lage'))[:200]}“. Du schriebst: „{str(x.get('statt'))[:200]}“. Er hätte geschrieben: „{str(x.get('so'))[:300]}“" for x in k))
        if vorbilder := self._vorbilder():
            teile.append("SO HAST DU IHN SCHON GUT GETROFFEN (von ihm bestätigt; Ton übernehmen, nicht den Inhalt):\n" + "\n".join(
                f"- Geist: „{m['davor'][:200]}“ → du: „{m['text'][:300]}“" for m in aehnliche(vorbilder, lage, PASST_ZEIGEN, beginn)))
        personen = [p for _, p in self.store.mem_eintraege(SHARED, "person:") if isinstance(p, dict) and isinstance(p.get("notizen"), list)]
        if personen:
            p = max(personen, key=lambda p: (_zahl(p.get("letzte_interaktion")), len(p["notizen"])))
            teile.append("NOTIZEN ÜBER IHN: " + "; ".join(str(x)[:200] for x in p["notizen"][-12:]))
        v = [str(x.get("text"))[:200] for x in self.vorgaben() if x.get("aktiv")]
        if v:
            teile.append("SEINE REGELN FÜR DEN GEIST (achte darauf, ob er sie einhält):\n" + "\n".join(f"- {x}" for x in v[-12:]))
        if aehnlich := aehnliche(alle, lage, beginn=beginn):
            teile.append("SO HAT ER IN ÄHNLICHEN LAGEN WIRKLICH GESCHRIEBEN (Länge und Ton übernehmen, nicht den Inhalt):\n" + "\n".join(
                (f"Geist: {m['davor'][:200]}\n" if m["davor"] else "") + f"Er{' (' + w + ')' if (w := reaktionen.get(str(m['nr']))) else ''}: {m['text'][:300]}"
                for m in reversed(aehnlich)))
        return "\n\n".join(teile)

    # -- Anlässe --------------------------------------------------------------
    def anlass(self, jetzt: float) -> dict:
        """Was gerade am meisten fehlt: Hilfe, eine Antwort oder einfach ein Gespräch."""
        erledigt = set(self._liste("erledigt"))
        for key, z in self.store.mem_eintraege(SHARED, "ziel:"):
            if (isinstance(z, dict) and z.get("status") == "gescheitert" and z.get("fuer") and z.get("fuer") not in kognition.INTERNE_PARTNER
                    and not z.get("hinweis") and key not in erledigt
                    and _zahl(z.get("neuversuche")) < kognition.NEUVERSUCHE_MAX + kognition.HINWEIS_VERSUCHE      # sonst verpufft der Hinweis
                    and HILFE_NACH_S < jetzt - _zahl(z.get("hilfe_ts")) < kognition.HILFE_FENSTER_S - 3600):
                return {"art": "hilfe", "id": key, "ziel": key, "worum": str(z.get("text"))[:300],
                        "lage": f"Der Geist kommt bei dieser Aufgabe nicht weiter und hat um Hilfe gebeten: „{str(z.get('text'))[:500]}“\nWoran es hing: "
                                f"{str(z.get('ergebnis'))[-900:]}\nGib ihm einen konkreten, umsetzbaren Hinweis, wie er es anders angehen kann (anderer Weg, "
                                "kleinerer Schritt, vorhandenes Werkzeug). Was du nicht sicher weißt, sag als Vermutung. Weißt du keinen Rat, sag das."}
        letzte = next((e for e in reversed(self.store.dialog(40)) if isinstance(e.get("data"), dict)), None)
        if letzte and letzte["topic"] == "dialog.antwort" and letzte["data"].get("an") not in kognition.INTERNE_PARTNER \
                and not letzte["data"].get("freigabe") and "?" in str(letzte["data"].get("text") or "")[-300:] \
                and f"dialog:{letzte['id']}" not in erledigt and FRAGE_NACH_S < jetzt - _zahl(letzte.get("ts")) < FRAGE_BIS_S:
            text = str(letzte["data"]["text"]).strip()
            return {"art": "frage", "id": f"dialog:{letzte['id']}", "worum": text[-300:],
                    "lage": f"Der Geist hat zuletzt geschrieben und wartet auf eine Antwort:\n„{text[-1500:]}“\nBeantworte das. Nimm kurz Bezug auf die Frage, "
                            "er erinnert sich sonst nicht. Kann nur der Mensch es wissen, sag das und trag es in frage_an_mensch ein."}
        thema = self._thema(jetzt)
        return {"art": "gespraech", "id": "", "worum": thema or "Gespräch", "lage": self._gespraechslage(jetzt, thema)}

    def _thema(self, jetzt: float) -> str:
        """Ausgelost aus seinen Anliegen, den Vorhaben und dem eben Erledigten; dem Modell überlassen, war es jedes Mal dasselbe."""
        h = self.z.get("handbuch") if isinstance(self.z.get("handbuch"), dict) else {}
        ziele = [z for _, z in self.store.mem_eintraege(SHARED, "ziel:") if isinstance(z, dict) and jetzt - _zahl(z.get("erledigt")) < 2 * 86400
                 and z.get("status") in ("erreicht", "gescheitert")]
        ziele.sort(key=lambda z: -_zahl(z.get("erledigt")))
        gruppen = [[str(a) for a in h.get("anliegen") or []],
                   [str(v.get("text"))[:160] for _, v in self.store.mem_eintraege(SHARED, "vorhaben:") if isinstance(v, dict) and v.get("status") == "aktiv"],
                   [f"{str(z.get('text'))[:160]} ({z['status']})" for z in ziele[:6]], ["wie es dem Geist geht und was er gerade macht"]]
        zuletzt = [set(kognition.stichwoerter(f"{x.get('worum')} {x.get('zusammenfassung')}", 30)) for x in self._liste("sitzungen")[-THEMEN_MEIDEN:]
                   if isinstance(x, dict) and x.get("art") == "gespraech"]

        def neu(t: str) -> bool:
            w = set(kognition.stichwoerter(t, 12))
            return not any(w and len(w & z) >= max(1, len(w) / 3) for z in zuletzt)
        frisch = [g for g in ([t for t in gruppe if t and neu(t)] for gruppe in gruppen) if g] or [g for g in gruppen if g]
        return random.choice(random.choice(frisch))

    def _gespraechslage(self, jetzt: float, thema: str = "") -> str:
        ziele = [z for _, z in self.store.mem_eintraege(SHARED, "ziel:") if isinstance(z, dict) and jetzt - _zahl(z.get("erledigt")) < 2 * 86400
                 and z.get("status") in ("erreicht", "gescheitert")]
        ziele.sort(key=lambda z: -_zahl(z.get("erledigt")))
        vorhaben = [v for _, v in self.store.mem_eintraege(SHARED, "vorhaben:") if isinstance(v, dict) and v.get("status") == "aktiv"]
        frueher = [s for s in self._liste("sitzungen") if s.get("zusammenfassung")][-3:]
        return ("Beginne ein Gespräch, wie er es täte. " + (f"Dein Thema: {thema}. Das Übrige ist nur Hintergrund.\n" if thema else "Such dir EIN Thema.\n")
                + ("Womit der Geist zuletzt fertig wurde oder scheiterte:\n" + "\n".join(
                    f"- {z['status']}: {str(z.get('text'))[:160]} → {str(z.get('ergebnis'))[:160]}" for z in ziele[:6]) + "\n" if ziele else "")
                + ("Woran er arbeitet:\n" + "\n".join(f"- {str(v.get('text'))[:160]}" for v in vorhaben[:3]) + "\n" if vorhaben else "")
                + ("Eure letzten Gespräche (nicht wiederholen, höchstens anknüpfen):\n" + "\n".join(f"- {s['zusammenfassung'][:250]}" for s in frueher) if frueher else ""))

    # -- Gespräch -------------------------------------------------------------
    def auslosen(self, beginn: bool, ohne: int | None = None) -> tuple[str, int]:
        """Haltung und Länge der nächsten Nachricht, gezogen aus dem, was er in solchen Lagen wirklich tat."""
        alle = self._bekannt(ohne)
        rate = grundrate(alle, self._reaktionen(), beginn)
        haltung = random.choices(REAKTIONEN, [rate[r] for r in REAKTIONEN])[0] if rate else "sachlich"
        laengen = [len(m["text"].split()) for m in alle if m["beginn"] == beginn] or [12]
        return haltung, max(4, min(random.choice(laengen), profil(alle, {}).get("lang", 25)))

    async def schreiben(self, anlass: dict, verlauf: list[tuple[str, str]], *, letzte: bool = False, beschwerden: int = 0, ohne: int | None = None) -> dict:
        """Die nächste Nachricht an seiner Stelle. Die Länge hält der Controller durch, nicht der gute Wille des Modells."""
        beginn = len(verlauf) < 2
        haltung, laenge = self.auslosen(beginn, ohne)
        if beschwerden >= BESCHWERDEN_MAX and haltung == "unzufrieden":
            haltung = "sachlich"
        bisher = "\n".join(f"{'Du' if w == VON else 'Geist'}: {t[:1200]}" for w, t in verlauf)
        roh = kognition.json_aus(await self._llm([
            {"role": "system", "content": f"{ROLLE}\n\n{self._bild(verlauf[-1][1] if verlauf else anlass['lage'], beginn=beginn, ohne=ohne)}"},
            {"role": "user", "content": f"LAGE: {anlass['lage']}\n\n" + (f"BISHER:\n{bisher}\n\n" if bisher else "Du schreibst die erste Nachricht.\n\n")
             + (f"Du hast dich eben {beschwerden}-mal hintereinander beschwert. Er lässt es dann gut sein: Beschwer dich nicht noch einmal über dasselbe, "
                "sondern wechsle zu etwas anderem oder beende das Gespräch.\n" if beschwerden >= BESCHWERDEN_MAX else "")
             + (f"{HALTUNG[haltung]}\n" if verlauf and anlass["art"] == "gespraech" else "") + (f"Länge diesmal: etwa {laenge} Wörter.\n" if anlass["art"] == "gespraech" else "")
             + ("Das ist deine letzte Nachricht: Komm zum Schluss.\n" if letzte else "") + FORM}], anlass["worum"]), None)
        roh = roh if isinstance(roh, dict) else {}
        text = str(roh.get("nachricht") or "").strip()[:2000]
        grenze = max(12, profil(self._bekannt(ohne), {}).get("lang", 25)) * (3 if anlass["art"] == "hilfe" else 1)      # ein Hinweis braucht Platz
        if len(text.split()) > grenze:
            kurz = (await self._llm([{"role": "user", "content": f"Kürze diese Nachricht auf höchstens {grenze} Wörter. Behalte den wichtigsten Gedanken, "
                f"den Ton und die Anrede, lass alles Übrige weg. Antworte nur mit der Nachricht.\n\n{text}"}], "Kürzen", denken=False)).strip().strip("„“\"")
            if 0 < len(kurz.split()) < len(text.split()):
                text = kurz
        return {**roh, "nachricht": ohne_zusagen(text)}

    def antwort_empfangen(self, event: dict):
        self._warten.ereignis(event)

    def _an_mensch(self, frage: str, anlass: dict, vorlaeufig: str):
        """Offene Frage für den Menschen merken – jede nur einmal."""
        frage = " ".join(str(frage or "").split())[:400]
        worte = set(kognition.stichwoerter(frage, 12))
        if len(frage) < 8 or FREIGABE.search(frage) or any(worte and len(worte & (w := set(kognition.stichwoerter(str(f.get("frage")), 12)))) / max(1, min(len(worte), len(w))) >= 0.6
                                 for f in self._liste("fragen")):
            return
        self.z["fragen"] = (self._liste("fragen") + [{"id": uuid.uuid4().hex[:8], "frage": frage, "anlass": anlass["worum"][:200], "zeit": time.time(),
                                                      "vorlaeufig": vorlaeufig[:400]}])[-FRAGEN_MAX:]

    def _schon_in_arbeit(self, auftrag: str) -> bool:
        """Läuft das schon als Ziel oder Vorhaben? Ein zweites Mal kostet nur Tokens."""
        worte = set(kognition.stichwoerter(auftrag, 12))
        for praefix, stati in (("ziel:", ("offen", "in_arbeit", "unterbrochen")), ("vorhaben:", ("aktiv",))):
            for _, z in self.store.mem_eintraege(SHARED, praefix):
                if isinstance(z, dict) and z.get("status") in stati and worte:
                    if len(worte & set(kognition.stichwoerter(str(z.get("text")), 40))) >= max(2, len(worte) / 3):
                        return True
        return False

    async def _aufgabe(self, auftrag: str, nachricht: str, s: dict):
        """Was sie ihm aufträgt, wird ein Ziel wie jedes andere (Quelle ``vertretung``, unter denen des Menschen eingereiht)."""
        tag = time.strftime("%Y-%m-%d")
        heute = self.z.get("aufgaben") if isinstance(self.z.get("aufgaben"), dict) and self.z["aufgaben"].get("tag") == tag else {"tag": tag, "anzahl": 0}
        if len(auftrag) < 12 or auftrag.lower() == "leer" or heute["anzahl"] >= AUFGABEN_PRO_TAG or self._schon_in_arbeit(auftrag):
            return
        key = f"ziel:{kognition.neue_id()}"
        self.store.mem_set(SHARED, key, {"text": auftrag[:1000], "kategorie": "auftrag", "status": "offen", "erstellt": time.time(), "quelle": VON,
                                         "ergebnis": None, "anfrage": nachricht[:500]})
        self.z["aufgaben"] = {"tag": tag, "anzahl": heute["anzahl"] + 1}
        s.setdefault("aufgaben", []).append(auftrag[:300])
        await self.publish("ziel.neu", {"key": key, "text": auftrag[:1000]})

    async def sitzung(self, von_hand: bool = False, warten_s: float = BEGINN_S, anlass: dict | None = None) -> dict | None:
        jetzt = time.time()
        if (grund := self.grund_gegen_sitzung(jetzt, von_hand)):
            if von_hand:
                raise RuntimeError(grund)
            return None
        anlass = anlass or self.anlass(jetzt)
        sid = "v" + uuid.uuid4().hex[:10]
        self.laeuft = sid
        s = {"id": sid, "start": jetzt, "art": anlass["art"], "worum": anlass["worum"], "anlass": anlass, "von_hand": von_hand, "wechsel": 0,
             "urteile": {"passt": 0, "daneben": 0}}
        verlauf: list[tuple[str, str]] = []
        abbruch, beschwerden = "", 0
        try:
            if not isinstance(self.z.get("handbuch"), dict):
                await self.handbuch_schreiben()
            runden = WECHSEL[anlass["art"]]
            for runde in range(runden):
                if self.mensch_da() and not von_hand:
                    abbruch = "Du kamst dazu – du hast Vorrang"
                    break
                roh = await self.schreiben(anlass, verlauf, letzte=runde == runden - 1, beschwerden=beschwerden)
                text = roh["nachricht"]
                if verlauf and roh.get("urteil") in s["urteile"]:
                    s["urteile"][roh["urteil"]] += 1
                beschwerden = beschwerden + 1 if verlauf and roh.get("urteil") == "daneben" else 0
                self._an_mensch(roh.get("frage_an_mensch"), anlass, text)
                auftrag = str(roh.get("aufgabe") or "").strip()
                if not text:
                    abbruch = "" if roh.get("ende") and verlauf else "Vertretung ohne verwertbare Nachricht"
                    break
                letzte = bool(roh.get("ende")) or runde == runden - 1
                self.store.erziehung_add(sid, VON, text)
                verlauf.append((VON, text))
                s["wechsel"] = runde + 1
                antwort = await self._warten.fragen(self.publish, {"von": VON, "text": text, "vertretung": {
                    "sitzung": sid, "runde": runde + 1, "letzte": letzte, **({"zu_ziel": anlass["ziel"]} if anlass.get("ziel") else {}),
                    **({"ziel": anlass["ziel"]} if anlass.get("ziel") and not runde else {})}}, warten_s)
                if antwort is None:
                    abbruch = "Geist hat nicht geantwortet"
                    break
                self.store.erziehung_add(sid, "geist", antwort)
                verlauf.append(("geist", antwort))
                if anlass["art"] != "hilfe":             # dort geht das alte Ziel mit dem Hinweis weiter – ein zweites wäre doppelt
                    await self._aufgabe(auftrag, text, s)
                if letzte:
                    break
            if len(verlauf) > 1:
                if anlass["id"]:
                    self.z["erledigt"] = (self._liste("erledigt") + [anlass["id"]])[-ERLEDIGT_MERKEN:]
                s["zusammenfassung"] = (await self._llm([{"role": "user", "content": "\n".join(
                    f"{'Vertretung' if w == VON else 'Geist'}: {t[:800]}" for w, t in verlauf)
                    + "\n\nFasse dieses Gespräch in ein bis zwei einfachen Sätzen zusammen. Nur der Text."}], "Zusammenfassung", denken=False)).strip()[:500]
            self.fehler = ""
        except Exception as exc:  # noqa: BLE001 – LLM-Ausfall o. Ä.: Das Gespräch endet, der Controller läuft weiter
            abbruch = self.fehler = f"{type(exc).__name__}: {exc}"[:300]
        finally:
            self.laeuft = None
            s.update({"ende": time.time(), **({"abbruch": abbruch} if abbruch else {})})
            if s["wechsel"] or von_hand:             # ohne ein Wort abgebrochen: Der nächste Durchlauf versucht es von selbst neu
                self.z["sitzungen"] = (self._liste("sitzungen") + [s])[-SITZUNGEN_MERKEN:]
            self._speichern()
        log.info("Vertretung %s (%s): %d Nachrichten%s", sid, anlass["art"], s["wechsel"], f", Abbruch: {abbruch}" if abbruch else "")
        await self.publish("vertretung.sitzung", {k: s.get(k) for k in ("id", "art", "wechsel", "zusammenfassung", "abbruch")})
        return s

    def von_hand(self, wiederholen: str | None = None) -> asyncio.Task:
        anlass = None
        if wiederholen:
            alt = next((s for s in self._liste("sitzungen") if s.get("id") == wiederholen), None)
            if not alt or not alt.get("abbruch") or not isinstance(alt.get("anlass"), dict):
                raise VertretungFehler("Kein abgebrochenes Gespräch mit dieser Kennung")
            anlass = alt["anlass"]

        async def lauf():
            try:
                await self.sitzung(von_hand=True, anlass=anlass)
            except Exception as exc:  # noqa: BLE001
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
        self._hand = asyncio.create_task(lauf(), name="vertretung-hand")
        return self._hand

    # -- Treue ----------------------------------------------------------------
    async def vorhersagen(self, m: dict) -> dict | None:
        """Wie wird er reagieren? Seine Grundrate, verschoben um ihre Einschätzung der Lage; seine Nachricht kennt sie nicht."""
        basis = grundrate(self._bekannt(m["nr"]), self._reaktionen(), m["beginn"])
        d = kognition.json_aus(await self._llm([
            {"role": "system", "content": f"Du kennst einen Menschen gut und sagst seine Reaktion voraus.\n\n{self._bild(m['davor'], beginn=m['beginn'], ohne=m['nr'])}"},
            {"role": "user", "content": "\n".join(f"{w}: {t}" for w, t in m["verlauf"]) + f"\n\nWie reagiert er auf die letzte Antwort des Geistes? {ARTEN}.\n"
             "Antworte nur mit JSON, Wahrscheinlichkeiten in Prozent, "
             'Summe 100: {"zufrieden": …, "unzufrieden": …, "sachlich": …}'}], "Treue-Messung", genau=True), {})
        p = {r: max(0.0, _zahl(d.get(r))) for r in REAKTIONEN} if isinstance(d, dict) else {}
        summe = sum(p.values())
        return {r: round(LAGE_ANTEIL * v / summe + (1 - LAGE_ANTEIL) * basis[r], 3) for r, v in p.items()} if summe and basis else None

    async def treue_messen(self, n: int = TREUE_JE_LAUF) -> int:
        """Vorhersage an zurückgehaltenen Nachrichten, verglichen mit dem, was er wirklich schrieb, und mit seiner Grundrate."""
        gemessen = {p.get("nr") for p in self._liste("treue") if isinstance(p, dict) and isinstance(p.get("p"), dict)}
        offen = [m for m in self.nachrichten() if zurueckgehalten(m) and m["davor"] and m["nr"] not in gemessen]
        self.z["treue_zeit"] = time.time()
        neu = 0
        for m in offen[-n:]:
            basis = grundrate(self._bekannt(m["nr"]), self._reaktionen(), m["beginn"])
            if not basis:
                break                                     # noch nichts eingeordnet
            p, w = await self.vorhersagen(m), await self._reaktion_von(m)
            if p and w:
                self.z["treue"] = [x for x in self._liste("treue") if x.get("nr") != m["nr"]][-499:] + [
                    {"nr": m["nr"], "p": p, "basis": basis, "v": max(p, key=p.get), "w": w, "zeit": time.time()}]
                neu += 1
        self._speichern()
        return neu

    def treue(self) -> dict:
        """Fehler ihrer Vorhersage (Brier) gegen den der Grundrate, dazu die Trefferquote. Verlässlich nur, wenn der Vorsprung kein Zufall sein kann."""
        t = [x for x in self._liste("treue") if isinstance(x, dict) and isinstance(x.get("p"), dict) and isinstance(x.get("basis"), dict)][-TREUE_FENSTER:]
        if not t:
            return {"anzahl": 0, "quote": None, "grundrate": None, "fehler": None, "fehler_grundrate": None, "verlaesslich": False}

        def brier(x: dict, feld: str) -> float:
            return sum((_zahl(x[feld].get(r)) - (x["w"] == r)) ** 2 for r in REAKTIONEN)
        fehler, grund = sum(brier(x, "p") for x in t) / len(t), sum(brier(x, "basis") for x in t) / len(t)
        vorteil = [brier(x, "basis") - brier(x, "p") for x in t]
        streuung = math.sqrt(sum((v - (grund - fehler)) ** 2 for v in vorteil) / len(t) / len(t))        # Standardfehler des Vorsprungs
        return {"anzahl": len(t), "quote": round(sum(x["v"] == x["w"] for x in t) / len(t), 3),
                "grundrate": round(max(sum(x["w"] == r for x in t) for r in REAKTIONEN) / len(t), 3),
                "fehler": round(fehler, 3), "fehler_grundrate": round(grund, 3),
                "verlaesslich": len(t) >= TREUE_MIN and fehler <= grund * (1 - TREUE_VORSPRUNG) and grund - fehler > 2 * streuung}

    # -- Was der Mensch dazu sagt ----------------------------------------------
    async def frage_beantworten(self, fid: str, text: str) -> dict:
        f = next((f for f in self._liste("fragen") if f.get("id") == fid), None)
        if not f:
            raise VertretungFehler("Diese Frage gibt es nicht mehr")
        text = str(text or "").strip()
        self.z["fragen"] = [x for x in self._liste("fragen") if x is not f]
        self._speichern()
        return {"frage": f["frage"], "text": f"Zu „{f['frage'][:300]}“: {text[:2000]}" if text else ""}

    def berichtigen(self, sitzung: str, ts: float, so: str) -> dict:
        """„So hätte ich es gesagt“ – oder leer: Berichtigung zurücknehmen. Ohne Berichtigung gilt jede Nachricht als passend."""
        n = self.store.erziehung_nachrichten(sitzung)
        i = next((i for i, x in enumerate(n) if x["rolle"] == VON and abs(x["ts"] - _zahl(ts)) < 0.001), None)
        if i is None:
            raise VertretungFehler("Diese Nachricht gibt es nicht")
        so = str(so or "").strip()[:600]
        self.z["bewertet"] = [b for b in self._liste("bewertet") if b.get("ts") != n[i]["ts"]][-300:] + ([{"ts": n[i]["ts"], "so": so}] if so else [])
        self.z["korrekturen"] = [k for k in self._liste("korrekturen") if k.get("ts") != n[i]["ts"]]
        if so:
            self.z["passt"] = [x for x in self._liste("passt") if x.get("ts") != n[i]["ts"]]
            self.z["korrekturen"] = (self.z["korrekturen"] + [{"ts": n[i]["ts"], "lage": n[i - 1]["text"][-400:] if i else "(Beginn des Gesprächs)",
                                                              "statt": n[i]["text"][:400], "so": so}])[-KORREKTUREN_MAX:]
        self._speichern()
        return {"gemerkt": True}

    def offene_fragen(self) -> list[dict]:
        return [f for f in self._liste("fragen") if isinstance(f, dict)]

    def anzeige(self, n: int = 20) -> dict:
        h = self.z.get("handbuch") if isinstance(self.z.get("handbuch"), dict) else None
        bewertet = {b["ts"]: b["so"] for b in self._liste("bewertet") if isinstance(b, dict) and "ts" in b}
        jetzt = time.time()
        return {"status": {"aktiv": bool(self.aktiv()), "laeuft": self.laeuft, "heute": self.heute(jetzt), "pro_tag": self.sitzungen_pro_tag(),
                           "warum_nicht": self.grund_gegen_sitzung(jetzt), "fehler": self.fehler},
                "treue": self.treue(), "handbuch": h, "profil": profil(self._bekannt(), self._reaktionen()), "fragen": list(reversed(self._liste("fragen"))), "korrekturen": len(self._liste("korrekturen")),
                "erfahrung": {"eigene": len(self._liste("passt")), "partner": {n: len(p["passt"]) + len(p["korrekturen"]) for n, p in self._partner().items()}},
                "sitzungen": [{**{k: v for k, v in s.items() if k != "anlass"},
                               "nachrichten": [{**x, "bewertet": bewertet.get(x["ts"])} for x in self.store.erziehung_nachrichten(str(s.get("id")))]}
                              for s in reversed(self._liste("sitzungen")[-n:])]}

    async def schritt(self):
        jetzt = time.time()
        if self.aktiv() and not self.mensch_da() and not self.ist_pausiert() and not self.laeuft and self.budget_frei() \
                and getattr(getattr(self.llm, "cfg", None), "aktiv", True):
            alle = self.nachrichten()
            if len(alle) >= NACHRICHTEN_MIN:
                await self.einordnen()
            if self._handbuch_faellig(jetzt, alle):
                await self.handbuch_schreiben(jetzt)
            if isinstance(self.z.get("handbuch"), dict) and jetzt - _zahl(self.z.get("treue_zeit")) > TREUE_ABSTAND_S:
                await self.treue_messen()
        await self.sitzung()

    async def schleife(self):
        while True:
            try:
                await self.schritt()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("Vertretung: %s", self.fehler)
            await asyncio.sleep(PRUEF_ABSTAND_S)
