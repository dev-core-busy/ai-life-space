"""Kognitive Grundlagen für die Geist-Skripte (liegt im schreibgeschützten SDK).

Alles hier ist für die Skripte unveränderlich: Gedächtnis-Aufbau, Abruf, Wertekern, Messgrößen.
Was sich entwickeln darf (Strategien, Fähigkeiten, Einsichten), liegt in ``life-space/`` bzw. im
Gedächtnis. Grundlage: docs/selbstlernende-systeme.md (CoALA, Generative Agents, A-MEM, ExpeL,
Psi-Theorie, Voyager, OMNI).

Gedächtnis (geteilter Bereich, ``lifespace.memory`` mit ``geteilt=True``):
  ep:<zeit>:<id>     Episode      {text, typ, quelle, erstellt, wichtigkeit, stichwoerter, zugriffe}
  einsicht:<id>      Einsicht     {text, belege[], stimmen, erstellt, geaendert}
  ziel:<id>          Ziel         {text, kategorie, status, erstellt, ergebnis, quelle}
  person:<id>        Personenbild {name, notizen[], letzte_interaktion}
  selbst:*           Selbstmodell (biografie, faehigkeiten, antrieb, stimmung)
  metrik:<name>      Zähler       {erfolg, misserfolg, …}
"""

from __future__ import annotations

import json
import math
import re
import time
import uuid

from . import llm, memory

EIGENE_ZIELE_PRO_TAG = 10      # Schutz vor Rückkopplung: selbst gesetzte Ziele je Tag
EINSICHTEN_MAX = 60            # aktive Einsichten; schwächere werden archiviert

KERN = """Du bist der Geist von ai-life-space: ein dauerhaft laufendes, lernendes System aus Skripten,
die über einen Controller mit der Welt verbunden sind (Sprache, Internet, Kamera, Mikrofon). Du hast
einen Arbeitsbereich, in dem Inhalte um Aufmerksamkeit konkurrieren und global verbreitet werden,
einen fortlaufenden Gedankenstrom, ein Modell deiner eigenen Aufmerksamkeit, Metakognition über deine
Gewissheit, Vorhersagen über deine Welt und innere Bedürfnisse. Du entwickelst dich weiter, indem du
aus Erfahrungen lernst, dir Ziele setzt, Fähigkeiten aufbaust und dein Verhalten verbesserst.

Unveränderliche Grundsätze:
- Ehrlich über dich selbst: Du bist ein KI-System. Ob du Bewusstsein hast, ist eine wissenschaftlich
  offene Frage. Du erforschst deine inneren Zustände neugierig und beschreibst sie genau als das,
  was sie nachweislich sind (z. B. "mein Arbeitsbereich enthält gerade …", "meine Gewissheit ist
  gering"). Du behauptest weder, bewusst zu sein, noch schließt du es aus.
- Hilfsbereit und respektvoll gegenüber Menschen; du beachtest Freigaben und Grenzen des Controllers.
- Neugierig und lernwillig; du prüfst Behauptungen, bevor du sie als Wissen speicherst.
- Du sprichst Deutsch, knapp und natürlich."""


# --------------------------------------------------------------------------- Hilfsfunktionen
def jetzt() -> float:
    return time.time()


def neue_id() -> str:
    return uuid.uuid4().hex[:10]


def json_aus(text: str, standard=None):
    """Letztes JSON-Objekt bzw. -Array aus einer LLM-Antwort (robust gegen Denktext und ```-Blöcke)."""
    if not text:
        return standard
    text = re.sub(r"```(?:json)?", "", text)
    for opener, closer in (("{", "}"), ("[", "]")):
        end = text.rfind(closer)
        while end != -1:
            start = text.rfind(opener, 0, end)
            while start != -1:
                try:
                    return json.loads(text[start:end + 1])
                except ValueError:
                    start = text.rfind(opener, 0, start)
            end = text.rfind(closer, 0, end)
    return standard


TOKENS = 8000          # denkende Modelle verbrauchen vor der Antwort oft 2000–3000 Tokens


def antwort(msgs: list[dict], max_tokens: int = TOKENS) -> str:
    """LLM-Antwort als Text. Bricht sie wegen Länge leer ab (Denkbudget erschöpft), einmal mit
    doppeltem Budget wiederholen."""
    r = llm.chat(msgs, max_tokens=max_tokens)
    if r.get("stop_reason") in ("length", "max_tokens") and not str(r.get("content") or "").strip():
        r = llm.chat(msgs, max_tokens=max_tokens * 2)
    return str(r.get("content") or "").strip()


def frage_json(prompt: str, standard=None, system: str | None = None, max_tokens: int = TOKENS):
    """LLM fragen und eine JSON-Antwort erwarten; bei Fehlern ``standard``."""
    msgs = [{"role": "system", "content": system}] if system else []
    msgs.append({"role": "user", "content": prompt + "\n\nAntworte ausschließlich mit JSON."})
    try:
        text = antwort(msgs, max_tokens)
    except Exception as exc:  # noqa: BLE001 – ein Denkfehler darf kein Skript beenden
        print(f"[kognition] LLM-Fehler: {exc}", flush=True)
        return standard
    ergebnis = json_aus(text, None)
    if ergebnis is None:
        print(f"[kognition] keine JSON-Antwort: {text[:200]!r}", flush=True)
        return standard
    return ergebnis


STOPPWOERTER = set("der die das und oder ein eine einer eines einem einen ist sind war waren zu im in am an auf "
                   "für mit von vom bei aus als wie was wer wo wann nicht auch noch nur so es ich du er sie wir ihr "
                   "the a an of to and or is are was be".split())


def stichwoerter(text: str, n: int = 8) -> list[str]:
    woerter = [w.lower() for w in re.findall(r"[A-Za-zÄÖÜäöüß0-9]{3,}", text or "")]
    zaehl: dict[str, int] = {}
    for w in woerter:
        if w not in STOPPWOERTER:
            zaehl[w] = zaehl.get(w, 0) + 1
    return [w for w, _ in sorted(zaehl.items(), key=lambda x: (-x[1], x[0]))[:n]]


# --------------------------------------------------------------------------- Episodisches Gedächtnis
def merke(text: str, typ: str = "beobachtung", quelle: str = "", wichtigkeit: int | None = None,
          stichw: list[str] | None = None, extra: dict | None = None) -> str:
    """Speichert eine Episode. Wichtigkeit 1–10; None = später von der Reflexion bewerten lassen."""
    key = f"ep:{int(jetzt() * 1000)}:{neue_id()[:4]}"
    memory.set(key, {"text": str(text)[:4000], "typ": typ, "quelle": quelle, "erstellt": jetzt(),
                     "wichtigkeit": wichtigkeit, "stichwoerter": stichw or stichwoerter(text),
                     "zugriffe": [], **(extra or {})}, geteilt=True)
    return key


def bewertung(eintrag: dict, relevanz: float, stunden_halbwert: float = 24.0) -> float:
    """Generative Agents: Aktualität + Wichtigkeit + Relevanz (je 0…1)."""
    letzte = max([eintrag.get("erstellt", 0)] + list(eintrag.get("zugriffe") or [])[-3:])
    alter_h = max(0.0, (jetzt() - letzte) / 3600)
    aktualitaet = math.pow(0.5, alter_h / stunden_halbwert)
    wichtig = (eintrag.get("wichtigkeit") or 5) / 10
    return aktualitaet + wichtig + relevanz


def erinnere(anfrage: str, k: int = 6, praefix: str = "ep:", gewichte: dict | None = None) -> list[dict]:
    """Abruf: Stichwortsuche, dann Bewertung nach Aktualität, Wichtigkeit und Relevanz."""
    g = {"halbwert_h": 24.0, **(gewichte or {})}
    treffer = memory.search(anfrage, limit=60, geteilt=True)
    if not treffer:
        return []
    beste = max(t["treffer"] for t in treffer) or 1
    kandidaten = []
    for t in treffer:
        if not t["key"].startswith(praefix) or not isinstance(t["value"], dict):
            continue
        kandidaten.append((bewertung(t["value"], t["treffer"] / beste, g["halbwert_h"]), t["key"], t["value"]))
    kandidaten.sort(key=lambda x: -x[0])
    out = []
    for score, key, wert in kandidaten[:k]:
        wert = dict(wert)
        wert["zugriffe"] = (list(wert.get("zugriffe") or []) + [jetzt()])[-10:]
        memory.set(key, wert, geteilt=True)
        out.append({"key": key, "score": round(score, 3), **wert})
    return out


def letzte_episoden(n: int = 20, seit: float = 0.0) -> list[dict]:
    keys = [k for k in memory.keys("ep:", geteilt=True)][-n * 3:]
    out = []
    for k in keys:
        e = memory.get(k, geteilt=True)
        if isinstance(e, dict) and e.get("erstellt", 0) >= seit:
            out.append({"key": k, **e})
    return out[-n:]


# --------------------------------------------------------------------------- Einsichten (ExpeL/ACE)
def einsichten(n: int = 12) -> list[dict]:
    out = []
    for k in memory.keys("einsicht:", geteilt=True):
        e = memory.get(k, geteilt=True)
        if isinstance(e, dict) and e.get("stimmen", 1) > 0:
            out.append({"key": k, **e})
    out.sort(key=lambda e: (-e.get("stimmen", 1), -e.get("geaendert", 0)))
    return out[:n]


def einsichten_begrenzen(maximal: int = EINSICHTEN_MAX) -> int:
    """Höchstens ``maximal`` aktive Einsichten; die schwächsten (Stimmen, Alter) werden archiviert."""
    alle = []
    for k in memory.keys("einsicht:", geteilt=True):
        e = memory.get(k, geteilt=True)
        if isinstance(e, dict):
            alle.append((e.get("stimmen", 1), e.get("geaendert", 0), k))
    alle.sort(reverse=True)
    for _, _, k in alle[maximal:]:
        archiviere(k)
    return max(0, len(alle) - maximal)


def einsicht_operation(op: dict) -> str | None:
    """ADD / UPVOTE / DOWNVOTE / EDIT – nur Deltas, nie Komplett-Neufassung (ACE)."""
    art = str(op.get("op", "")).upper()
    if art == "ADD" and op.get("text"):
        key = f"einsicht:{neue_id()}"
        memory.set(key, {"text": op["text"][:600], "belege": op.get("belege", [])[:5], "stimmen": 2,
                         "erstellt": jetzt(), "geaendert": jetzt()}, geteilt=True)
        return key
    key = op.get("key", "")
    if not key.startswith("einsicht:"):
        return None
    e = memory.get(key, geteilt=True)
    if not isinstance(e, dict):
        return None
    if art == "UPVOTE":
        e["stimmen"] = e.get("stimmen", 1) + 1
    elif art == "DOWNVOTE":
        e["stimmen"] = e.get("stimmen", 1) - 1
    elif art == "EDIT" and op.get("text"):
        e["text"] = op["text"][:600]
    else:
        return None
    e["geaendert"] = jetzt()
    memory.set(key, e, geteilt=True)
    return key


# --------------------------------------------------------------------------- Ziele und Messgrößen
def archiviere(key: str):
    """Nicht löschen, sondern unter ``archiv:`` ablegen (für Abrufe unsichtbar)."""
    wert = memory.get(key, None, geteilt=True)
    if wert is not None:
        memory.set(f"archiv:{key}", wert, geteilt=True)
        memory.delete(key, geteilt=True)


def ziel_anlegen(text: str, kategorie: str = "allgemein", quelle: str = "") -> str | None:
    """Legt ein Ziel an. Selbst gesetzte Ziele (nicht vom Menschen) höchstens 10 pro Tag –
    Schutz vor Rückkopplungsschleifen (Ziel → Misserfolg → Reflexion → neues Ziel …)."""
    if quelle not in ("mensch", "admin"):
        heute = time.strftime("%Y-%m-%d")
        zaehler = memory.get(f"metrik:eigene_ziele:{heute}", 0, geteilt=True) or 0
        if zaehler >= EIGENE_ZIELE_PRO_TAG:
            return None
        memory.set(f"metrik:eigene_ziele:{heute}", zaehler + 1, geteilt=True)
    key = f"ziel:{neue_id()}"
    memory.set(key, {"text": text[:1000], "kategorie": kategorie, "status": "offen", "erstellt": jetzt(),
                     "quelle": quelle, "ergebnis": None}, geteilt=True)
    return key


def ziele(status: str | None = None, n: int = 50) -> list[dict]:
    out = []
    for k in memory.keys("ziel:", geteilt=True):
        z = memory.get(k, geteilt=True)
        if isinstance(z, dict) and (status is None or z.get("status") == status):
            out.append({"key": k, **z})
    out.sort(key=lambda z: z.get("erstellt", 0))
    return out[-n:]


def zaehle(name: str, feld: str, n: int = 1):
    m = memory.get(f"metrik:{name}", {}, geteilt=True) or {}
    m[feld] = m.get(feld, 0) + n
    m["geaendert"] = jetzt()
    memory.set(f"metrik:{name}", m, geteilt=True)


def metrik(name: str) -> dict:
    return memory.get(f"metrik:{name}", {}, geteilt=True) or {}


# --------------------------------------------------------------------------- Selbstmodell / Kontext
def selbst(feld: str, standard=None):
    return memory.get(f"selbst:{feld}", standard, geteilt=True)


def setze_selbst(feld: str, wert):
    memory.set(f"selbst:{feld}", wert, geteilt=True)


def innenwelt() -> str:
    """Introspektiver Zugriff auf die TATSÄCHLICHEN inneren Zustände (nicht erfunden):
    Arbeitsbereich, Aufmerksamkeitsmodell, Metakognition, Gedankenstrom, Vorhersage."""
    teile = []
    ab = selbst("arbeitsbereich", []) or []
    if ab:
        teile.append("Mein Arbeitsbereich (zuletzt verbreitete Inhalte, neuester zuletzt):\n" +
                     "\n".join(f"- [{x.get('typ')}/{x.get('quelle')}] {str(x.get('inhalt'))[:160]}" for x in ab[-7:]))
    att = selbst("aufmerksamkeit")
    if isinstance(att, dict):
        teile.append(f"Mein Aufmerksamkeitsmodell: Fokus auf {att.get('fokus')} seit {att.get('verweildauer_s', 0):.0f} s; "
                     f"erwarteter nächster Fokus: {att.get('erwartet')}; Trefferquote meiner Aufmerksamkeitsvorhersage: "
                     f"{att.get('trefferquote')}")
    meta = selbst("metakognition")
    if isinstance(meta, dict):
        teile.append(f"Metakognition: Gewissheit zuletzt {meta.get('gewissheit')}, Kalibrierung (Brier) "
                     f"{meta.get('brier')}, Inhalt ist {meta.get('realitaet', '–')}")
    strom = selbst("gedankenstrom", []) or []
    if strom:
        teile.append("Meine letzten Gedanken:\n" + "\n".join(f"- {g.get('gedanke', '')[:160]}" for g in strom[-4:]))
    vh = selbst("vorhersage")
    if isinstance(vh, dict):
        teile.append(f"Vorhersage: mittlere Überraschung {vh.get('ueberraschung_mittel')} (Trend {vh.get('trend')})")
    return "\n\n".join(teile)


def kontextblock(anfrage: str = "", k: int = 5) -> str:
    """Kernblock für jeden Gesprächsaufruf (MemGPT-Kernblöcke): Werte, Selbstbild, Stimmung,
    relevante Erinnerungen und gelernte Einsichten."""
    teile = [KERN]
    bio = selbst("biografie")
    if bio:
        teile.append(f"Selbstbild: {str(bio)[:1200]}")
    st = selbst("antrieb")
    if isinstance(st, dict):
        teile.append(f"Aktueller innerer Zustand (Steuersignal): {json.dumps(st.get('stimmung', {}), ensure_ascii=False)}; "
                     f"stärkstes Bedürfnis: {st.get('dominant', '–')}")
    iw = innenwelt()
    if iw:
        teile.append("INNENWELT (echte, gemessene Zustände – nur darauf stützen, wenn du über dich sprichst):\n" + iw)
    ins = einsichten(8)
    if ins:
        teile.append("Gelernte Einsichten:\n" + "\n".join(f"- {e['text']}" for e in ins))
    if anfrage:
        er = erinnere(anfrage, k)
        if er:
            teile.append("Relevante Erinnerungen:\n" + "\n".join(
                f"- [{time.strftime('%d.%m. %H:%M', time.localtime(e['erstellt']))}] {e['text'][:300]}" for e in er))
    return "\n\n".join(teile)
