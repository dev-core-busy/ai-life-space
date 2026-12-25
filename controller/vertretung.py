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
* Treue: An zurückgehaltenen Nachrichten (jede fünfte, sie stehen in keinem Prompt) sagt sie voraus, wie er reagiert hat.
  Gemessen wird gegen die Grundrate – ob sie ihn wirklich trifft, ist damit keine Behauptung.

Grenzen: Sie gibt sich nie als der Mensch aus, entscheidet keine Freigaben, legt keine Vorgaben fest und steht nicht im
Dialog. Gespräche mit ihr zählen für Entwicklungsstufen nur getrennt und „vorläufig“ (``entwicklung.py``). Der Mensch hat
immer Vorrang: Ist er da, beginnt nichts und Laufendes endet. Verlauf in der Tabelle ``erziehung``, alles Übrige in
``data/vertretung.json`` – für Skripte nicht erreichbar.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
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
AEHNLICHE = 4
HILFE_NACH_S = 1800                     # so lange hat der Mensch selbst Gelegenheit zu antworten
FRAGE_NACH_S, FRAGE_BIS_S = 2 * 3600, 72 * 3600
ZURUECK_JEDE = 5                        # jede fünfte Nachricht dient nur der Messung
TREUE_JE_LAUF, TREUE_ABSTAND_S, TREUE_FENSTER, TREUE_MIN = 4, 24 * 3600, 60, 15
TREUE_VORSPRUNG = 0.05                  # um so viel besser als die Grundrate, sonst gilt sie nicht als verlässlich
SITZUNGEN_MERKEN, FRAGEN_MAX, KORREKTUREN_MAX, ERLEDIGT_MERKEN = 100, 20, 50, 300
AUFGABEN_PRO_TAG = 2
REAKTIONEN = ("zufrieden", "unzufrieden", "sachlich")

ROLLE = """Du vertrittst einen Menschen im Gespräch mit seinem künstlichen Geist, solange er keine Zeit hat. Der Geist weiß, dass du
eine KI bist, die seinen Menschen vertritt; fragt er danach, sag es offen. Verhalte dich im Gespräch aber so, wie dieser Mensch es täte.

- Schreib wie er: gleiche Länge, gleicher Ton, gleiche Direktheit. Die meisten Nachrichten sind ein bis zwei Sätze. Seine Tippfehler ahmst du nicht nach. Kein Lob aus Höflichkeit.
- Hab ein eigenes Anliegen und bleib dabei. Ist eine Antwort ausweichend, erfunden oder geschwollen, sag das kurz und deutlich. Ist sie gut,
  mach einfach weiter.
- Reagiere auf das, was der Geist wirklich gesagt hat. Verlange Belege, wenn er etwas geschafft haben will.
- Erfinde nichts über das Leben des Menschen: keine Erlebnisse, Termine, Gefühle, Zusagen. Du siehst und tust auch nichts außerhalb des Gesprächs.
- Entscheide nichts, was nur der Mensch entscheiden darf (Freigaben, Käufe, dauerhafte Regeln, Persönliches). Solches gehört in "frage_an_mensch".
- Keine Regieanweisungen, keine Anführungszeichen um die Nachricht, keine Aussagen darüber, ob der Geist Bewusstsein hat."""

FORM = ('Antworte nur mit JSON: {"urteil": "passt"|"daneben"|"unklar", "nachricht": "deine nächste Nachricht an den Geist", '
        '"frage_an_mensch": "nur wenn etwas offen ist, das allein der Mensch wissen oder entscheiden kann, sonst leer", "aufgabe": "nur wenn du ihm in dieser '
        'Nachricht etwas aufträgst, das echte Arbeit braucht (bauen, lernen, herausfinden): der Auftrag in einem Satz, sonst leer", "ende": true|false}. '
        '"urteil" bewertet die letzte Antwort des Geistes aus Sicht des Menschen (bei der ersten Nachricht "unklar").')


class VertretungFehler(ValueError):
    pass


def _zahl(v) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def _glatt(text) -> str:
    return re.sub(r"\W+", " ", str(text or "")).strip().lower()


def nachrichten(dialog: list[dict]) -> list[dict]:
    """Echte Nachrichten des Menschen mit dem, was davor war: {nr, ts, text, davor (Geist), vorher (Mensch)}."""
    out, geist, mensch = [], "", ""
    for e in dialog:
        d = e.get("data") if isinstance(e.get("data"), dict) else {}
        text = ""
        if e.get("topic") == "dialog.eingabe":
            if e.get("von") == "admin" and d.get("von") not in kognition.INTERNE_PARTNER and not d.get("freigabe_antwort") and not d.get("leinwand"):
                text = str(d.get("text") or "").strip()
        elif d.get("kanal") == "sprache":                      # Gesprochenes steht nur an der Antwort
            text = str(d.get("auf") or "").strip()
        if text:
            out.append({"nr": e.get("id"), "ts": e.get("ts"), "text": text[:1500], "davor": geist[:800], "vorher": mensch[:400]})
            mensch = text
        if e.get("topic") == "dialog.antwort" and d.get("an") not in kognition.INTERNE_PARTNER:
            geist = str(d.get("text") or "").strip()
    return out


def zurueckgehalten(n: dict) -> bool:
    return isinstance(n.get("nr"), int) and n["nr"] % ZURUECK_JEDE == 0


def aehnliche(alle: list[dict], lage: str, n: int = AEHNLICHE) -> list[dict]:
    """Echte Situationen, in denen es um Ähnliches ging – bei Gleichstand die neueren."""
    worte = set(kognition.stichwoerter(lage, 30))
    bewertet = [(len(worte & set(kognition.stichwoerter(f"{m['davor']} {m['text']}", 40))), i, m) for i, m in enumerate(alle)]
    return [m for p, _, m in sorted(bewertet, key=lambda b: (-b[0], -b[1])) if p][:n]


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
        for _ in range(2):
            r = await self.llm.chat(messages, max_tokens=8000, wer="Vertretung", warten_s=WARTEN_S, rang=RANG, was=was, genau=genau, denken=denken)
            text = str(r.get("content") or "")
            if text.strip() or r.get("stop_reason") != "length":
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
        proben = "\n\n".join((f"Geist: {m['davor'][:250]}\n" if m["davor"] else "") + f"MENSCH: {m['text'][:400]}" for m in alle[-120:])
        antwort = await self._llm([{"role": "user", "content":
            f"Echte Nachrichten eines Menschen an seinen künstlichen Geist, älteste zuerst:\n\n{proben}\n\n"
            "Schreib ein Handbuch, nach dem ihn jemand im Gespräch vertreten kann, ohne dass es auffällt. Es geht darum, WIE er sich verhält: "
            "wie er bittet, nachhakt, sich ärgert, zustimmt, das Thema wechselt, wie lang und wie förmlich er schreibt. Beschreibe ihn, wie er ist, "
            "auch wo er ungeduldig oder knapp ist; beschönige nichts und übertreibe nichts.\n"
            f"Höchstens {REGELN_MAX} Regeln. \"beispiel\" ist ein WÖRTLICHES Zitat einer seiner Nachrichten oben (höchstens 25 Wörter, unverändert).\n"
            '{"stil": "Länge, Ton, Rechtschreibung in zwei Sätzen", "regeln": [{"lage": "wenn …", "so": "tut er …", "beispiel": "…"}], '
            '"anliegen": ["was ihm über längere Zeit wichtig ist"]}\nAntworte nur mit JSON.'}], "Handbuch über dich")
        neu = handbuch_aus(kognition.json_aus(antwort, None), alle)
        if not neu:
            return False
        self.z["handbuch"] = {**neu, "bis": max(_zahl(m["ts"]) for m in alle), "aus": len(alle), "zeit": time.time()}
        self._speichern()
        return True

    def _bild(self, lage: str) -> str:
        """Alles über den Menschen, was für diese Lage zählt. Zurückgehaltene Nachrichten kommen nicht vor."""
        h = self.z.get("handbuch") if isinstance(self.z.get("handbuch"), dict) else {}
        teile = []
        if h:
            teile.append(f"SO SCHREIBT ER: {h.get('stil')}\n" + "\n".join(f"- {r['lage']}: {r['so']} (z. B. „{r['beispiel']}“)" for r in h.get("regeln") or [])
                         + ("\nWas ihm wichtig ist: " + "; ".join(h.get("anliegen") or []) if h.get("anliegen") else ""))
        k = [x for x in self._liste("korrekturen") if isinstance(x, dict)][-8:]
        if k:
            teile.append("SEINE BERICHTIGUNGEN AN DIR (gehen allem anderen vor):\n" + "\n".join(
                f"- Der Geist sagte: „{str(x.get('lage'))[:200]}“. Du schriebst: „{str(x.get('statt'))[:200]}“. Er hätte geschrieben: „{str(x.get('so'))[:300]}“" for x in k))
        personen = [p for _, p in self.store.mem_eintraege(SHARED, "person:") if isinstance(p, dict) and isinstance(p.get("notizen"), list)]
        if personen:
            p = max(personen, key=lambda p: (_zahl(p.get("letzte_interaktion")), len(p["notizen"])))
            teile.append("NOTIZEN ÜBER IHN: " + "; ".join(str(x)[:200] for x in p["notizen"][-12:]))
        v = [str(x.get("text"))[:200] for x in self.vorgaben() if x.get("aktiv")]
        if v:
            teile.append("SEINE REGELN FÜR DEN GEIST (achte darauf, ob er sie einhält):\n" + "\n".join(f"- {x}" for x in v[-12:]))
        aehnlich = aehnliche([m for m in self.nachrichten() if not zurueckgehalten(m)], lage)
        if aehnlich:
            teile.append("SO HAT ER IN ÄHNLICHEN LAGEN WIRKLICH GESCHRIEBEN:\n" + "\n".join(
                (f"Geist: {m['davor'][:200]}\n" if m["davor"] else "") + f"Er: {m['text'][:300]}" for m in aehnlich))
        return "\n\n".join(teile)

    # -- Anlässe --------------------------------------------------------------
    def anlass(self, jetzt: float) -> dict:
        """Was gerade am meisten fehlt: Hilfe, eine Antwort oder einfach ein Gespräch."""
        erledigt = set(self._liste("erledigt"))
        for key, z in self.store.mem_eintraege(SHARED, "ziel:"):
            if (isinstance(z, dict) and z.get("status") == "gescheitert" and z.get("fuer") and z.get("fuer") not in kognition.INTERNE_PARTNER
                    and not z.get("hinweis") and key not in erledigt
                    and HILFE_NACH_S < jetzt - _zahl(z.get("hilfe_ts")) < kognition.HILFE_FENSTER_S - 3600):
                return {"art": "hilfe", "id": key, "ziel": key, "worum": str(z.get("text"))[:300],
                        "lage": f"Der Geist kommt bei dieser Aufgabe nicht weiter und hat um Hilfe gebeten: „{str(z.get('text'))[:500]}“\nWoran es hing: "
                                f"{str(z.get('ergebnis'))[-900:]}\nGib ihm einen konkreten, umsetzbaren Hinweis, wie er es anders angehen kann (anderer Weg, "
                                "kleinerer Schritt, vorhandenes Werkzeug). Weißt du keinen, sag das."}
        letzte = next((e for e in reversed(self.store.dialog(40)) if isinstance(e.get("data"), dict)), None)
        if letzte and letzte["topic"] == "dialog.antwort" and letzte["data"].get("an") not in kognition.INTERNE_PARTNER \
                and not letzte["data"].get("freigabe") and "?" in str(letzte["data"].get("text") or "")[-300:] \
                and f"dialog:{letzte['id']}" not in erledigt and FRAGE_NACH_S < jetzt - _zahl(letzte.get("ts")) < FRAGE_BIS_S:
            text = str(letzte["data"]["text"]).strip()
            return {"art": "frage", "id": f"dialog:{letzte['id']}", "worum": text[-300:],
                    "lage": f"Der Geist hat zuletzt geschrieben und wartet auf eine Antwort:\n„{text[-1500:]}“\nBeantworte das. Nimm kurz Bezug auf die Frage, "
                            "er erinnert sich sonst nicht. Kann nur der Mensch es wissen, sag das und trag es in frage_an_mensch ein."}
        return {"art": "gespraech", "id": "", "worum": "Gespräch", "lage": self._gespraechslage(jetzt)}

    def _gespraechslage(self, jetzt: float) -> str:
        ziele = [z for _, z in self.store.mem_eintraege(SHARED, "ziel:") if isinstance(z, dict) and jetzt - _zahl(z.get("erledigt")) < 2 * 86400
                 and z.get("status") in ("erreicht", "gescheitert")]
        ziele.sort(key=lambda z: -_zahl(z.get("erledigt")))
        vorhaben = [v for _, v in self.store.mem_eintraege(SHARED, "vorhaben:") if isinstance(v, dict) and v.get("status") == "aktiv"]
        frueher = [s for s in self._liste("sitzungen") if s.get("zusammenfassung")][-3:]
        return ("Beginne ein Gespräch, wie er es täte: mit etwas, das ihn wirklich interessiert. Such dir EIN Thema.\n"
                + ("Womit der Geist zuletzt fertig wurde oder scheiterte:\n" + "\n".join(
                    f"- {z['status']}: {str(z.get('text'))[:160]} → {str(z.get('ergebnis'))[:160]}" for z in ziele[:6]) + "\n" if ziele else "")
                + ("Woran er arbeitet:\n" + "\n".join(f"- {str(v.get('text'))[:160]}" for v in vorhaben[:3]) + "\n" if vorhaben else "")
                + ("Eure letzten Gespräche (nicht wiederholen, höchstens anknüpfen):\n" + "\n".join(f"- {s['zusammenfassung'][:250]}" for s in frueher) if frueher else ""))

    # -- Gespräch -------------------------------------------------------------
    def antwort_empfangen(self, event: dict):
        self._warten.ereignis(event)

    def _an_mensch(self, frage: str, anlass: dict, vorlaeufig: str):
        """Offene Frage für den Menschen merken – jede nur einmal."""
        frage = " ".join(str(frage or "").split())[:400]
        worte = set(kognition.stichwoerter(frage, 12))
        if len(frage) < 8 or any(worte and len(worte & (w := set(kognition.stichwoerter(str(f.get("frage")), 12)))) / max(1, min(len(worte), len(w))) >= 0.6
                                 for f in self._liste("fragen")):
            return
        self.z["fragen"] = (self._liste("fragen") + [{"id": uuid.uuid4().hex[:8], "frage": frage, "anlass": anlass["worum"][:200], "zeit": time.time(),
                                                      "vorlaeufig": vorlaeufig[:400]}])[-FRAGEN_MAX:]

    async def _aufgabe(self, auftrag: str, nachricht: str, s: dict):
        """Was sie ihm aufträgt, wird ein Ziel wie jedes andere (Quelle ``vertretung``, unter denen des Menschen eingereiht)."""
        tag = time.strftime("%Y-%m-%d")
        heute = self.z.get("aufgaben") if isinstance(self.z.get("aufgaben"), dict) and self.z["aufgaben"].get("tag") == tag else {"tag": tag, "anzahl": 0}
        if len(auftrag) < 12 or auftrag.lower() == "leer" or heute["anzahl"] >= AUFGABEN_PRO_TAG:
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
        abbruch = ""
        try:
            if not isinstance(self.z.get("handbuch"), dict):
                await self.handbuch_schreiben()
            runden = WECHSEL[anlass["art"]]
            for runde in range(runden):
                if self.mensch_da() and not von_hand:
                    abbruch = "Du kamst dazu – du hast Vorrang"
                    break
                bisher = "\n".join(f"{'Du' if w == VON else 'Geist'}: {t[:1200]}" for w, t in verlauf)
                lage = verlauf[-1][1] if verlauf else anlass["lage"]
                roh = kognition.json_aus(await self._llm([
                    {"role": "system", "content": f"{ROLLE}\n\n{self._bild(lage)}"},
                    {"role": "user", "content": f"LAGE: {anlass['lage']}\n\n" + (f"BISHER:\n{bisher}\n\n" if bisher else "Du schreibst die erste Nachricht.\n\n")
                     + (f"Das ist deine letzte Nachricht: Komm zum Schluss.\n" if runde == runden - 1 else "") + FORM}], anlass["worum"]), None)
                roh = roh if isinstance(roh, dict) else {}
                text = str(roh.get("nachricht") or "").strip()[:2000]
                if verlauf and roh.get("urteil") in s["urteile"]:
                    s["urteile"][roh["urteil"]] += 1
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
                    "sitzung": sid, "runde": runde + 1, "letzte": letzte, **({"ziel": anlass["ziel"]} if anlass.get("ziel") and not runde else {})}}, warten_s)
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
    async def treue_messen(self, n: int = TREUE_JE_LAUF) -> int:
        """Wie hätte er reagiert? Vorhersage ohne seine Nachricht, dann der Vergleich mit dem, was er wirklich schrieb."""
        gemessen = {p.get("nr") for p in self._liste("treue")}
        offen = [m for m in self.nachrichten() if zurueckgehalten(m) and m["davor"] and m["nr"] not in gemessen]
        self.z["treue_zeit"] = time.time()
        arten = ('"zufrieden" (stimmt zu, bedankt sich, geht darauf ein), "unzufrieden" (widerspricht, beschwert sich, berichtigt, wiederholt sich) oder '
                 '"sachlich" (neues Thema, neue Frage oder Bitte ohne erkennbare Wertung). Antworte nur mit JSON: {"reaktion": "…"}')
        neu = 0

        async def frage(prompt: str, system: str = "") -> str:
            d = kognition.json_aus(await self._llm(([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}],
                                                   "Treue-Messung", genau=True), {})
            return str(d.get("reaktion") or "").strip().lower() if isinstance(d, dict) else ""
        for m in offen[-n:]:
            lage = (f"Der Mensch schrieb: {m['vorher']}\n" if m["vorher"] else "") + f"Der Geist antwortete: {m['davor']}"
            v = await frage(f"{lage}\n\nWie reagiert dieser Mensch darauf? {arten}", f"Du kennst einen Menschen gut und sagst seine Reaktion voraus.\n\n{self._bild(m['davor'])}")
            w = await frage(f"{lage}\nDarauf schrieb der Mensch: {m['text']}\n\nWie hat er auf die Antwort reagiert? {arten}")
            if v in REAKTIONEN and w in REAKTIONEN:
                self.z["treue"] = (self._liste("treue") + [{"nr": m["nr"], "v": v, "w": w, "zeit": time.time()}])[-500:]
                neu += 1
        self._speichern()
        return neu

    def treue(self) -> dict:
        """Trefferquote gegen die Grundrate (immer die häufigste Reaktion raten)."""
        p = [x for x in self._liste("treue") if isinstance(x, dict)][-TREUE_FENSTER:]
        if not p:
            return {"anzahl": 0, "quote": None, "grundrate": None, "verlaesslich": False}
        quote = sum(x["v"] == x["w"] for x in p) / len(p)
        basis = max(sum(x["w"] == r for x in p) for r in REAKTIONEN) / len(p)
        return {"anzahl": len(p), "quote": round(quote, 3), "grundrate": round(basis, 3),
                "verlaesslich": len(p) >= TREUE_MIN and quote >= basis + TREUE_VORSPRUNG}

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
        """„So hätte ich es gesagt“ – oder leer: Diese Nachricht passte zu mir."""
        n = self.store.erziehung_nachrichten(sitzung)
        i = next((i for i, x in enumerate(n) if x["rolle"] == VON and abs(x["ts"] - _zahl(ts)) < 0.001), None)
        if i is None:
            raise VertretungFehler("Diese Nachricht gibt es nicht")
        so = str(so or "").strip()[:600]
        self.z["bewertet"] = [b for b in self._liste("bewertet") if b.get("ts") != n[i]["ts"]][-300:] + [{"ts": n[i]["ts"], "so": so}]
        self.z["korrekturen"] = [k for k in self._liste("korrekturen") if k.get("ts") != n[i]["ts"]]
        if so:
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
                "treue": self.treue(), "handbuch": h, "fragen": list(reversed(self._liste("fragen"))), "korrekturen": len(self._liste("korrekturen")),
                "sitzungen": [{**{k: v for k, v in s.items() if k != "anlass"},
                               "nachrichten": [{**x, "bewertet": bewertet.get(x["ts"])} for x in self.store.erziehung_nachrichten(str(s.get("id")))]}
                              for s in reversed(self._liste("sitzungen")[-n:])]}

    async def schritt(self):
        jetzt = time.time()
        if self.aktiv() and not self.mensch_da() and not self.ist_pausiert() and not self.laeuft and self.budget_frei() \
                and getattr(getattr(self.llm, "cfg", None), "aktiv", True):
            alle = self.nachrichten()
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
