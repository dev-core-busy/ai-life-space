"""Selbstmodell der Möglichkeiten – was dem Geist WIRKLICH zur Verfügung steht (0.11.38).

Live: Das Vorhaben „Webcam-Bewegungsmelder“ scheiterte viermal am ersten Meilenstein („Kamera-Stream mit cv2
initialisieren“, „Quota-Umgehung durch Chunking“) – obwohl der Controller Fotos, Bildanalyse (Personen, Gesichter)
und Bewegungsereignisse liefert und das Skript ``anwesenheit`` all das längst auswertet. Das Selbstbild kannte die
eigenen Möglichkeiten nicht; der Geist baute nach, was er hatte, und zwar auf einem Weg, den die Sandbox nie zulässt
(kein /dev, kein Netz).

Deshalb schreibt der CONTROLLER ``selbst:moeglichkeiten`` aus seinem eigenen Zustand (Konfiguration, Hardware, laufende
Skripte, Pakete) – für Skripte schreibgeschützt, damit es stimmt. Vorhabenplanung und Zielverfolgung bekommen es als
Block (``kognition.moeglichkeiten_block``); ``kognition.nachbau`` erkennt Pläne, die am Controller vorbei wollen.
"""

from __future__ import annotations

import time

SCHLUESSEL = "selbst:moeglichkeiten"

# (Kennung, was es leistet, wie man es nutzt) – die Kennung steuert die Verfügbarkeit
ANGEBOT: tuple[tuple[str, str, str], ...] = (
    ("internet", "Webseiten lesen und im Internet suchen (über den Proxy des Controllers)",
     "Werkzeuge suchen/lesen; lifespace.web.fetch(url, mode='text'), lifespace.web.search(begriff)"),
    ("llm", "Denken und Sprache über das eine aktive LLM, auch Bilder ansehen",
     "lifespace.llm.chat(...), lifespace.llm.see(jpeg, frage); Werkzeug bild_ansehen"),
    ("pakete", "Python-Pakete installieren (landen in der Paket-Umgebung der Sandbox)",
     "Werkzeug paket_installieren; lifespace.packages.install('name')"),
    ("kamera", "Foto der Kamera aufnehmen; Bildfolgen als Strom",
     "Werkzeug kamera_foto bzw. kamera_analyse; lifespace.kamera.foto(), lifespace.kamera.bilder(anzahl, fps)"),
    ("bildanalyse", "Personen und Gesichter im Kamerabild finden (Boxen, Gesichtsmerkmale) – ohne LLM, ohne Pakete",
     "Werkzeug kamera_analyse; lifespace.vision.analysieren() liefert personen/gesichter mit box [x, y, b, h]"),
    ("wiedererkennen", "Vertraute Menschen am Gesicht wiedererkennen und beim Namen nennen, auch über Tage – fertig "
     "eingebaut, braucht kein Paket (weder face_recognition noch dlib oder insightface)",
     "Skript anwesenheit: lifespace.memory.get('anwesenheit', geteilt=True), Ereignisse person.da/person.neu; Namen mit "
     "person_benennen; Gesichtsvergleich: gesichter[i]['merkmale'] und lifespace.vision.aehnlichkeit(a, b)"),
    ("bewegung", "Bewegung vor der Kamera als Ereignis (der Controller vergleicht die Bilder selbst)",
     "Ereignis kamera.bewegung {staerke} abonnieren (lifespace.events.subscribe) oder als Auslöser im Manifest"),
    ("mikrofon", "Mikrofon: Aufnahme und Transkript (Spracherkennung im Controller)",
     "lifespace.mikrofon.aufnehmen(sekunden), Ereignisse mikrofon.transkript / mikrofon.weckwort"),
    ("lautsprecher", "im Gespräch mit dem Menschen sprechen (nur der Geist; andere Skripte und Fähigkeiten sind stumm)",
     "Werkzeug sprechen, nur in Aufträgen des Menschen"),
    ("gedaechtnis", "Dauerhaftes Gedächtnis mit Stichwort- und Bedeutungssuche",
     "Werkzeuge erinnern/merken; lifespace.memory.get/set/search"),
    ("skripte", "Eigene dauerhafte Skripte anlegen und starten; Fähigkeiten (Python-Funktionen) lernen",
     "Werkzeuge skript_anlegen, faehigkeit_lernen, faehigkeit"),
    ("leinwand", "Interaktive Seiten (HTML) im Chat zeigen und Eingaben daraus empfangen",
     "Werkzeug zeichnen im Gespräch; lifespace.leinwand.erstellen/senden"),
    ("verbund", "Andere Geister im Verbund fragen und Wissen austauschen",
     "Werkzeuge geist_fragen, geist_wissen, wissen_uebernehmen"),
)


def _verfuegbar(hw: dict, verbund_aktiv: bool) -> dict[str, bool]:
    def teil(name: str) -> dict:
        v = hw.get(name) if isinstance(hw, dict) else None
        return v if isinstance(v, dict) else {}
    kamera = bool(teil("kamera").get("aktiv"))
    return {
        "kamera": kamera,
        "bildanalyse": kamera and bool(teil("vision").get("aktiv")) and bool(teil("vision").get("installiert", True)),
        "bewegung": kamera and bool(teil("kamera").get("bewegung")),
        "mikrofon": bool(teil("mikrofon").get("aktiv")) and teil("stt").get("anbieter", "keiner") != "keiner",
        "lautsprecher": bool(teil("lautsprecher").get("aktiv")),
        "verbund": verbund_aktiv,
    }


def erstellen(hw: dict, skripte: list[dict], pakete: list[str], *, verbund_aktiv: bool = False,
              innensicht: dict | None = None, llm_sieht: bool | None = None) -> dict:
    """Inventar aus dem Zustand des Controllers. ``skripte``: Einträge aus ``_scripts_view``."""
    frei = _verfuegbar(hw, verbund_aktiv)
    frei["wiedererkennen"] = frei["bildanalyse"] and any(
        isinstance(s, dict) and s.get("name") == "anwesenheit" and s.get("running") for s in skripte)
    angebot = [{"kennung": k, "was": was, "wie": wie, "verfuegbar": frei.get(k, True)} for k, was, wie in ANGEBOT]
    if llm_sieht is False:                 # live: Das Modell kann keine Bilder – jedes Ziel mit bild_ansehen scheiterte erst beim Versuch
        for a in angebot:
            if a["kennung"] == "llm":
                a.update(was="Denken und Sprache über das eine aktive LLM. Bilder kann dieses Modell NICHT ansehen",
                         wie="lifespace.llm.chat(...); für Kamerabilder stattdessen lifespace.vision.analysieren()")
    if innensicht and innensicht.get("aktiv"):
        angebot.append({"kennung": "innensicht", "verfuegbar": bool(innensicht.get("bereit")),
                        "was": "Innensicht-Kern: kleines eigenes Sprachmodell, dessen Aktivierungen gemessen werden "
                               "(Affekt meines Denkens, Überraschung über Wahrnehmungen, Introspektionstests); "
                               "nachts lernt es aus meiner Erfahrung (LoRA)",
                        "wie": "nur über den Controller; Ergebnisse unter selbst:innensicht"})
    laufende = []
    for s in skripte:
        if not isinstance(s, dict) or not s.get("name"):
            continue
        mf = s.get("manifest") if isinstance(s.get("manifest"), dict) else {}
        herkunft = s.get("herkunft") if isinstance(s.get("herkunft"), dict) else {}
        laufende.append({"name": str(s["name"]), "ziel": str(mf.get("ziel") or "")[:200],
                         "laeuft": bool(s.get("running")), "herkunft": herkunft.get("art", "")})
    return {"zeit": time.time(), "angebot": angebot, "skripte": laufende,
            "pakete": sorted({str(p) for p in pakete})[:300],
            "hinweis": "Was hier steht, gibt es schon: darauf aufbauen statt es nachzubauen. Die Sandbox hat weder "
                       "Geräte (/dev) noch Netz – Kamera, Mikrofon, Internet gehen NUR über den Controller."}
