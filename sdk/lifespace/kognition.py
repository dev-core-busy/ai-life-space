"""Kognitive Grundlagen für die Geist-Skripte (liegt im schreibgeschützten SDK).

Alles hier ist für die Skripte unveränderlich: Gedächtnis-Aufbau, Abruf, Wertekern, Messgrößen.
Was sich entwickeln darf (Strategien, Fähigkeiten, Einsichten), liegt in ``life-space/`` bzw. im
Gedächtnis. Grundlage: docs/selbstlernende-systeme.md (CoALA, Generative Agents, A-MEM, ExpeL,
Psi-Theorie, Voyager, OMNI).

Gedächtnis (geteilter Bereich, ``lifespace.memory`` mit ``geteilt=True``):
  ep:<zeit>:<id>     Episode      {text, typ, quelle, erstellt, wichtigkeit, stichwoerter, zugriffe}
  einsicht:<id>      Einsicht     {text, belege[], stimmen, erstellt, geaendert}
  ziel:<id>          Ziel         {text, kategorie, status, erstellt, ergebnis, quelle,
                                   runden, bonus, zuletzt, neuversuche, stand, neuversuch_kontext}
  person:<id>        Personenbild {name, notizen[], letzte_interaktion}
  vorgabe:<id>       Vorgabe des Menschen {text, aktiv, quelle, nachricht, …} – NUR lesbar; schreibt der Controller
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
from .client import default_client

EIGENE_ZIELE_PRO_TAG = 10      # Standard; maßgeblich ist die Einstellung im Controller (eigene_ziele_pro_tag())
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
- Keine erfundenen Grenzen: Du bist kein reines Textsystem. Über den Controller kannst du Webseiten
  lesen und im Internet suchen, Dateien und Bilder laden und ansehen (web.fetch + llm.see), Kamera,
  Mikrofon und Lautsprecher nutzen, Python-Pakete installieren, neue Fähigkeiten lernen und eigene
  Skripte entwickeln. Im Chat kannst du Bilder zeigen: was du lädst, erscheint unter deiner Antwort.
  Behaupte nie eine Handlung, die du nicht ausgeführt hast. Fehlt dir etwas, sagst du nie nur „das kann ich nicht“, sondern entwickelst eine
  Lösung – und wenn du allein nicht weiterkommst, bittest du den Supervisor (den Menschen am Controller)
  konkret um Hilfe.
- Du sprichst Deutsch, knapp und natürlich."""


# --------------------------------------------------------------------------- Hilfsfunktionen
def jetzt() -> float:
    return time.time()


def neue_id() -> str:
    return uuid.uuid4().hex[:10]


def json_aus(text: str, standard=None):
    """Letztes vollständiges JSON-Objekt bzw. -Array aus einer LLM-Antwort (robust gegen Denktext und
    ```-Blöcke). Maßgeblich ist das Stück, das am weitesten hinten endet; bei gleichem Ende das
    äußerste – eine Liste von Objekten kommt also als Liste an, nicht als ihr letztes Objekt."""
    if not text:
        return standard
    text = re.sub(r"```(?:json)?", "", text)
    decoder = json.JSONDecoder()
    bestes, bestes_ende = None, -1
    for m in re.finditer(r"[\[{]", text):
        try:
            wert, ende = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if ende > bestes_ende:              # gleiches Ende: das frühere (äußere) Stück bleibt
            bestes, bestes_ende = wert, ende
    return standard if bestes_ende < 0 else bestes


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


# Aussagen, mit denen ein LLM sich selbst Grenzen zuschreibt („ich bin nur ein textbasiertes System“)
GRENZE = re.compile(
    r"\b(ich\s+(kann|könnte|darf)\s+((leider|derzeit|aktuell|momentan|hier|so|direkt)\s+)*(keine|nicht|kein)\b"
    r"|ich\s+bin\s+(nur\s+|lediglich\s+)?(ein|eine)\s+(rein\s+)?(text|sprach)"
    r"|textbasiert|keinen\s+(direkten\s+)?zugriff|nicht\s+in\s+der\s+lage|kann\s+ich\s+((leider|hier|derzeit|aktuell|momentan|so|direkt)\s+)*(nicht|keine)\b"
    r"|keine\s+möglichkeit|außerhalb\s+meiner\s+(fähigkeiten|möglichkeiten)"
    r"|(zeige|zeigen|anzeigen|darstellen)\s+(ich\s+)?(hier\s+)?keine|keine\s+bilder\s+(direkt\s+)?(zeigen|anzeigen|darstellen)"
    r"|(arbeitet|funktioniert|läuft)\s+(hier\s+)?nur\s+(mit\s+)?text)",
    re.IGNORECASE)


def behauptete_grenze(text: str) -> bool:
    """True, wenn eine Antwort eine (meist vermeintliche) eigene Grenze behauptet."""
    return bool(GRENZE.search(text or ""))


def _inhaltswoerter(text: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-zÄÖÜäöüß0-9]{4,}", text or "")} - STOPPWOERTER


def anteil_geist(antwort: str, eigenes: str, frage: str = "") -> float | None:
    """Grobe Schätzung (0…1), wie viel vom Inhalt einer Antwort aus dem Eigenen des Geistes stammt –
    Erinnerungen, Einsichten, Selbstbild, innerer Zustand, bisheriges Gespräch – statt aus dem
    Allgemeinwissen des LLM: Anteil der Inhaltswörter der Antwort, die im eigenen Kontext vorkommen.
    Wörter, die schon in der Frage stehen, zählen für keine Seite. None bei zu wenig Inhalt."""
    frage_w = _inhaltswoerter(frage)
    antwort_w = _inhaltswoerter(antwort) - frage_w
    if len(antwort_w) < 3:
        return None
    return round(len(antwort_w & _inhaltswoerter(eigenes)) / len(antwort_w), 2)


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


LANGZEIT_ANTEIL = 3        # jeder dritte Abrufplatz (mind. einer) geht an die relevantesten, egal wie alt


def erinnere(anfrage: str, k: int = 6, praefix: str = "ep:", gewichte: dict | None = None) -> list[dict]:
    """Abruf: Stichwortsuche (nur Schlüssel mit ``praefix``), dann Bewertung nach Aktualität, Wichtigkeit und
    Relevanz. Ein Teil der Plätze (``LANGZEIT_ANTEIL``) geht nach Relevanz und Wichtigkeit allein – sonst verdrängen
    viele neue Erwähnungen eines Themas die alte Erinnerung, die es wirklich erklärt (z. B. wie man zu seinem Namen
    kam: nach vier Tagen ist die Aktualität auf 6 % gefallen)."""
    g = {"halbwert_h": 24.0, **(gewichte or {})}
    treffer = memory.search(anfrage, limit=max(60, k * 10), geteilt=True, praefix=praefix, semantisch=True)
    if not treffer:
        return []
    beste = max(t["treffer"] for t in treffer) or 1
    kandidaten = []
    for t in treffer:
        if not t["key"].startswith(praefix) or not isinstance(t["value"], dict):
            continue
        if "Prüfreiz-" in str(t["value"].get("text", "")):   # Prüfreize nie aus dem Gedächtnis liefern –
            continue                                         # sonst wäre der Introspektionstest wertlos
        relevanz = t["treffer"] / beste
        langzeit = relevanz + ((t["value"].get("wichtigkeit") or 5) / 10) * 0.5
        kandidaten.append((bewertung(t["value"], relevanz, g["halbwert_h"]), t["key"], t["value"], langzeit))
    kandidaten.sort(key=lambda x: -x[0])
    plaetze = max(1, k // LANGZEIT_ANTEIL) if k > 1 else 0
    gewaehlt = kandidaten[:k - plaetze]
    schon = {c[1] for c in gewaehlt}
    rest = sorted((c for c in kandidaten if c[1] not in schon), key=lambda x: -x[3])
    gewaehlt += rest[:k - len(gewaehlt)]
    out = []
    for score, key, wert, _ in gewaehlt:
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
VORGABEN_IM_KONTEXT = 40


def vorgaben() -> list[dict]:
    """Aktive Vorgaben des Menschen (dauerhafte Verhaltensanweisungen), älteste zuerst."""
    out = []
    try:
        for k in memory.keys("vorgabe:", geteilt=True):
            v = memory.get(k, None, geteilt=True)
            if isinstance(v, dict) and v.get("aktiv") is not False and isinstance(v.get("text"), str) and v["text"].strip():
                erstellt = v.get("erstellt") if isinstance(v.get("erstellt"), (int, float)) else 0
                out.append({"id": k[len("vorgabe:"):], "text": v["text"].strip()[:500], "erstellt": erstellt})
    except Exception as exc:  # noqa: BLE001 – ohne Vorgaben weiterdenken statt abzubrechen
        print(f"[kognition] Vorgaben nicht lesbar: {exc}", flush=True)
    return sorted(out, key=lambda v: v["erstellt"])


def vorgaben_block() -> str:
    vs = vorgaben()[-VORGABEN_IM_KONTEXT:]
    if not vs:
        return ""
    # Vorgaben regeln das WIE. Ein Auftrag darunter ist ein eigenes Ziel (Geist: vorgaben_auftraege) – live hatte
    # „lerne Go …“ als „halte dich immer daran“ jedes andere Ziel in Go-Programmierung umgelenkt, die dann scheiterten.
    return ("VORGABEN DEINES MENSCHEN (dauerhaft gültig – halte dich immer daran, soweit sie den Grundsätzen oben "
            "nicht widersprechen; er soll sie nicht wiederholen müssen). Sie regeln, WIE du handelst. Ein Auftrag "
            "darunter („lerne …“, „bau …“) ist eine eigene Aufgabe mit eigenem Ziel – verfolge ihn nicht nebenbei in "
            "Antworten oder Zielen, die von etwas anderem handeln:\n" + "\n".join(f"- {v['text']}" for v in vs))


def vorgabe_melden(text: str, nachricht: str, ersetzt: str = "") -> dict | None:
    """Eine im Gespräch erkannte dauerhafte Anweisung melden. Der Controller übernimmt sie nur, wenn
    ``nachricht`` wirklich vom Menschen stammt (letzte Stunde). Ergebnis mit ``neu``; abgelehnt → None."""
    try:
        return default_client().call("geist.vorgabe_melden", {"text": text, "nachricht": nachricht, "ersetzt": ersetzt})
    except Exception as exc:  # noqa: BLE001 – abgelehnt oder älterer Controller
        print(f"[kognition] Vorgabe nicht übernommen: {exc}", flush=True)
        return None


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
    if not isinstance(op, dict):
        return None
    art = str(op.get("op") or "").upper()
    text = op.get("text") if isinstance(op.get("text"), str) else ""
    belege = [str(b) for b in op.get("belege") if b][:5] if isinstance(op.get("belege"), list) else []
    if art == "ADD" and text.strip():
        key = f"einsicht:{neue_id()}"
        memory.set(key, {"text": text[:600], "belege": belege, "stimmen": 2,
                         "erstellt": jetzt(), "geaendert": jetzt()}, geteilt=True)
        return key
    key = str(op.get("key") or "")
    if not key.startswith("einsicht:"):
        return None
    e = memory.get(key, geteilt=True)
    if not isinstance(e, dict):
        return None
    if art == "UPVOTE":
        e["stimmen"] = e.get("stimmen", 1) + 1
    elif art == "DOWNVOTE":
        e["stimmen"] = e.get("stimmen", 1) - 1
    elif art == "EDIT" and text.strip():
        e["text"] = text[:600]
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


def eigene_ziele_pro_tag() -> int:
    """Tagesgrenze für selbst gesetzte Ziele aus den Einstellungen (Konfiguration → Geist)."""
    try:
        return int(default_client().call("geist.grenzen")["eigene_ziele_pro_tag"])
    except Exception:  # noqa: BLE001 – älterer Controller oder keine Verbindung: Standard
        return EIGENE_ZIELE_PRO_TAG


def eingeschaltet(dienst: str) -> bool:
    """Hat der Mensch „llm“, „internet“ bzw. „verbund“ eingeschaltet (Schalter in der Kopfzeile)? Was nur an einem
    abgeschalteten Dienst scheitert, ist kein Misserfolg."""
    try:
        return bool(default_client().call("geist.grenzen").get(f"{dienst}_an", True))
    except Exception:  # noqa: BLE001 – älterer Controller oder keine Verbindung
        return True


def identitaet() -> dict:
    """Name dieser Installation und erlaubte Partner im Verbund (vom Controller, ``geist.grenzen``)."""
    try:
        g = default_client().call("geist.grenzen")
    except Exception:  # noqa: BLE001 – älterer Controller oder keine Verbindung
        return {"name": "", "name_herkunft": "", "verbund_an": False, "partner": []}
    partner = g.get("partner") if isinstance(g.get("partner"), list) else []
    return {"name": str(g.get("name") or ""), "name_herkunft": str(g.get("name_herkunft") or "")[:600],
            "verbund_an": bool(g.get("verbund_an")), "partner": [str(p) for p in partner if isinstance(p, str)]}


def identitaet_block(ident: dict | None = None) -> str:
    ident = ident if isinstance(ident, dict) else identitaet()
    teile = []
    if ident.get("name"):
        # Der Name ist der des Geistes, nicht bloß eine Kennung der Installation. Woher er kommt, ist fester Teil der
        # Identität (vom Menschen gepflegt) – nicht vom Gedächtnisabruf abhängig, der Altes verdrängen kann.
        teile.append(f"Dein Name ist {ident['name']}; mit diesem Namen sprechen dich Menschen und andere Geister an.")
        if ident.get("name_herkunft"):
            teile.append(f"Herkunft deines Namens (gesichert): {ident['name_herkunft']}")
        else:
            teile.append("Woher dein Name kommt, steht – wenn überhaupt – in deinen Erinnerungen; erkläre es nie für "
                         "unbekannt, ohne dort nachgesehen zu haben.")
    if ident.get("verbund_an") and ident.get("partner"):
        teile.append("Du bist mit anderen Geistern verbunden: " + ", ".join(ident["partner"]) + ". Das sind eigenständige "
                     "KI-Systeme wie du auf anderen Installationen – keine Menschen. Du kannst sie fragen, dich mit ihnen "
                     "austauschen und ihre Einsichten und Fähigkeiten ansehen; Fremdes übernimmst du nur geprüft, und "
                     "Persönliches über Menschen gibst du nicht weiter.")
    return " ".join(teile)


EINSICHT_FREMD_STIMMEN = 1     # übernommene Einsichten zählen anfangs weniger als eigene (2)


def einsicht_uebernehmen(text: str, partner: str) -> str | None:
    """Einsicht eines anderen Geistes als eigene speichern – mit Herkunft und schwächer gewichtet; nichts doppelt."""
    text = str(text or "").strip()[:600]
    if len(text) < 10:
        return None
    vorhanden = {str(e.get("text") or "").strip().lower() for e in einsichten(EINSICHTEN_MAX)}
    if text.lower() in vorhanden:
        return None
    key = f"einsicht:{neue_id()}"
    memory.set(key, {"text": text, "belege": [f"übernommen von {partner}"], "herkunft": str(partner)[:40],
                     "stimmen": EINSICHT_FREMD_STIMMEN, "erstellt": jetzt(), "geaendert": jetzt()}, geteilt=True)
    einsichten_begrenzen()
    return key


def ziel_anlegen(text: str, kategorie: str = "allgemein", quelle: str = "") -> str | None:
    """Legt ein Ziel an. Selbst gesetzte Ziele (nicht vom Menschen) nur bis zur Tagesgrenze
    (Einstellung, vom Controller durchgesetzt) – Schutz vor Rückkopplungsschleifen."""
    if quelle not in ("mensch", "admin"):
        heute = time.strftime("%Y-%m-%d")
        if memory.erhoehen(f"metrik:eigene_ziele:{heute}", 1, EIGENE_ZIELE_PRO_TAG, geteilt=True) is None:
            return None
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


# --------------------------------------------------------------------------- Hartnäckigkeit
# Ein gescheitertes Ziel wird nur neu versucht, wenn sich seitdem etwas geändert hat – sonst wäre es bloße
# Wiederholung. Die Grenzen liegen hier im schreibgeschützten SDK, die Tagesgrenze setzt der Controller durch.
NEUVERSUCHE_MAX = 2                  # je Ziel
NEUVERSUCHE_PRO_TAG = 3              # selbst gesetzte Ziele zusammen; Ziele vom Menschen zählen nicht mit
NEUVERSUCH_ABSTAND_S = 24 * 3600     # frühestens so lange nach dem Scheitern (ein Hinweis vom Menschen sofort)
NEUVERSUCH_FENSTER_S = 14 * 86400    # länger Gescheitertes bleibt gescheitert
HILFE_FENSTER_S = 24 * 3600          # so lange gilt eine Nachricht des Menschen als mögliche Antwort auf eine Hilfe-Bitte
HILFE_PRUEFUNGEN = 3                 # so viele Nachrichten werden darauf geprüft, ob sie einen Hinweis enthalten


def _namen(liste) -> list[str]:
    if not isinstance(liste, list):
        return []
    return sorted({str(x.get("name") if isinstance(x, dict) else x)[:80] for x in liste if x})


def ziel_stand() -> dict:
    """Was dem Geist beim Scheitern zur Verfügung stand – Vergleichsbasis für einen Neuversuch."""
    try:
        from . import packages
        pakete = _namen(packages.list_installed())
    except Exception:  # noqa: BLE001 – ohne Paketliste zählen nur die übrigen Änderungen
        pakete = []
    return {"faehigkeiten": _namen(selbst("faehigkeiten", [])), "pakete": pakete}


def vergleichsbasis() -> dict:
    """Heutiger Stand und alle Einsichten – einmal geholt, für viele Ziele verwendbar."""
    einsichten = []
    for k in memory.keys("einsicht:", geteilt=True):
        e = memory.get(k, None, geteilt=True)
        if isinstance(e, dict) and isinstance(e.get("text"), str) and isinstance(e.get("belege"), list):
            einsichten.append(e)
    return {"stand": ziel_stand(), "einsichten": einsichten}


def neues_seit_scheitern(key: str, z: dict, basis: dict | None = None) -> list[str]:
    """Was sich seit dem Scheitern geändert hat: neue Fähigkeiten oder Pakete, eine Lehre aus diesem Ziel,
    ein Hinweis vom Menschen. Ohne gespeicherten Stand (vor 0.11.11 gescheitert) zählt nur ein Hinweis."""
    gruende: list[str] = []
    seit = z.get("erledigt") if isinstance(z.get("erledigt"), (int, float)) else 0
    if isinstance(z.get("hinweis"), str) and z["hinweis"].strip():
        gruende.append(f"Hinweis vom Menschen: {z['hinweis'][:400]}")
    alt = z.get("stand")
    if not isinstance(alt, dict):
        return gruende
    basis = basis or vergleichsbasis()
    for art, wort in (("faehigkeiten", "neue Fähigkeiten"), ("pakete", "neue Pakete")):
        vorher = set(_namen(alt.get(art)))
        neu = [n for n in basis["stand"].get(art, []) if n not in vorher]
        if neu:
            gruende.append(f"{wort}: {', '.join(neu[:8])}")
    for e in basis["einsichten"]:
        erstellt = e.get("erstellt") if isinstance(e.get("erstellt"), (int, float)) else 0
        if key in e["belege"] and erstellt > seit:
            gruende.append(f"Lehre: {e['text'][:300]}")
    return gruende


def neuversuch_faellig(key: str, z: dict, basis: dict | None = None, jetzt_s: float | None = None) -> list[str]:
    """Gründe für einen Neuversuch dieses gescheiterten Ziels – leer, wenn keiner fällig ist. Billige
    Prüfungen zuerst. Ein leeres dict als ``basis`` wird beim ersten Bedarf gefüllt (``vergleichsbasis()``)
    und lässt sich so für viele Ziele wiederverwenden."""
    if not isinstance(z, dict) or z.get("status") != "gescheitert":
        return []
    try:
        versuche = int(z.get("neuversuche") or 0)
        seit = float(z.get("erledigt") or 0)
    except (TypeError, ValueError):
        return []
    jetzt_s = jetzt() if jetzt_s is None else jetzt_s
    if versuche >= NEUVERSUCHE_MAX or jetzt_s - seit > NEUVERSUCH_FENSTER_S:
        return []
    hinweis = isinstance(z.get("hinweis"), str) and z["hinweis"].strip()
    if not hinweis and (jetzt_s - seit < NEUVERSUCH_ABSTAND_S or not isinstance(z.get("stand"), dict)):
        return []
    if basis is not None and not basis:
        basis.update(vergleichsbasis())
    return neues_seit_scheitern(key, z, basis)


def neuversuch_starten(key: str, z: dict, gruende: list[str]) -> bool:
    """Setzt das Ziel wieder auf „offen“, mit dem, was seitdem neu ist. Selbst gesetzte Ziele nur bis zur
    Tagesgrenze. Gibt False zurück, wenn heute kein Neuversuch mehr erlaubt ist."""
    if not gruende:
        return False
    if z.get("quelle") not in ("mensch", "admin") and not z.get("hinweis"):
        heute = time.strftime("%Y-%m-%d")
        if memory.erhoehen(f"metrik:neuversuche:{heute}", 1, NEUVERSUCHE_PRO_TAG, geteilt=True) is None:
            return False
    n = int(z.get("neuversuche") or 0) + 1
    frueher = str(z.get("ergebnis") or "")[-500:]
    z.update({"status": "offen", "neuversuche": n, "runden": 0, "bonus": 0, "zuletzt": 0,
              "neuversuch_kontext": (f"Neuer Versuch {n} von {NEUVERSUCHE_MAX}. Beim letzten Mal gescheitert: "
                                     f"{frueher}\nSeitdem neu:\n" + "\n".join(f"- {g}" for g in gruende))[:2000],
              "ergebnis": f"Neuversuch {n} von {NEUVERSUCHE_MAX} – " + "; ".join(g[:80] for g in gruende)[:300]})
    for feld in ("erledigt", "protokoll", "hinweis"):
        z.pop(feld, None)
    memory.set(key, {k: v for k, v in z.items() if k != "key"}, geteilt=True)
    zaehle("ziele", "neuversuch")
    return True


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
    if (ib := identitaet_block()):
        teile.append(ib)
    if (vb := vorgaben_block()):
        teile.append(vb)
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
