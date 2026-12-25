"""Schlaf – zwei Phasen, wie sie beim Menschen dem Gedächtnis und dem Einfallsreichtum zugeschrieben werden.

* Tiefschlaf: Verwandte Erinnerungen des Tages (und nach und nach älterer Tage) werden zu EINER zusammengefasst. Die
  Quellen wandern ins Archiv und bleiben als Verweis erhalten. Übernommen wird nur, was die Quellen hergeben: Zahlen, Namen
  und Adressen prüft der Code, die Aussagen ein zweiter LLM-Aufruf. Live waren von 5400 Erinnerungen über die Hälfte
  einzelne Gedanken zum selben Thema – sie verdrängten beim Abruf, worauf es ankam.
* Traum: Zwei Erinnerungen, die nichts miteinander zu tun haben, werden verknüpft. Träume sind Vorstellungen, keine
  Erlebnisse: Sie stehen getrennt unter ``traum:`` (nie in ``ep:``) und verändern keine Erinnerung. Höchstens eine Idee je
  Nacht geht als Anregung an ``neugier`` – ob sie etwas taugt, entscheidet die Prüfung am Tag.

Startet nachts stündlich und macht weiter, wo die Stunde davor aufhörte (Token-Kontingent, Neustart).
"""

import random
import re
import time

import lifespace
from lifespace import kognition as kg

GRUPPEN_MAX = 20                   # je Nacht
GRUPPE_MIN, GRUPPE_MAX = 3, 12
AEHNLICH = 0.22                    # Überschneidung der Stichwörter
TAGE_RUECKSTAND = 3                # ältere Tage je Nacht zusätzlich, bis alles einmal verdichtet ist
TRAEUME, TRAEUME_MAX = 3, 60
FAMILIEN = {"gedanke": "gedanke", "wissen": "wissen", "lernen": "wissen", "ziel": "wissen", "wahrnehmung": "wahrnehmung"}
# Gespräche, Selbstbild und Prägendes (Wichtigkeit ≥ 9) bleiben im Wortlaut
PRAEGEND = 9
SATZ = re.compile(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ„\"(])")
GENAU = re.compile(r"https?://\S+|[A-Za-zÄÖÜäöüß]*\d[\w.,:%]*|\w+_\w+|\b[A-ZÄÖÜ]{2,}\b|\b\w+[a-zäöüß][A-ZÄÖÜ]\w*")


def zahl(v, standard=0.0) -> float:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else standard


def worte(e: dict) -> set[str]:
    return set(kg.stichwoerter(str(e.get("text")), 14))


def gruppieren(eintraege: list[dict]) -> list[list[dict]]:
    """Gleiche Familie, ähnliche Stichwörter; die größten Gruppen zuerst."""
    offen: list[tuple[str, set, list[dict]]] = []
    for e in eintraege:
        familie, w = FAMILIEN[e["typ"]], worte(e)
        beste, wert = None, AEHNLICH
        for g in offen:
            if g[0] == familie and len(g[2]) < GRUPPE_MAX and w and g[1]:
                aehnlich = len(w & g[1]) / min(len(w), len(g[1]))
                if aehnlich > wert:
                    beste, wert = g, aehnlich
        if beste is None:
            offen.append((familie, w, [e]))
        else:
            beste[2].append(e)             # verglichen wird mit dem Kern (dem ersten Eintrag), sonst wächst das Thema davon
    return sorted((g[2] for g in offen if len(g[2]) >= GRUPPE_MIN), key=len, reverse=True)


def unbelegt(text: str, quellen: list[dict]) -> list[str]:
    """Zahlen, Adressen, Kennungen und Abkürzungen, die in keiner Quelle stehen."""
    alles = " ".join(str(q.get("text")) for q in quellen).lower()
    return [g for g in (t.strip(".,:%") for t in GENAU.findall(text)) if g and g.lower() not in alles]


def verdichten(gruppe: list[dict]) -> str | None:
    """Neuer Schlüssel; „“ = verworfen; None = LLM nicht erreichbar."""
    texte = kg.erinnerungstexte(gruppe, 600)
    quellen = "\n".join(f"[{i}] {t}" for i, t in enumerate(texte))
    erg = kg.frage_json(
        f"Erinnerungen zu einem Thema:\n{quellen}\n\nFasse sie zu EINER Erinnerung zusammen (höchstens 4 Sätze, einfache Sprache, "
        "Ich-Form). Behalte, was später nützt: Ergebnisse, genaue Werte, Namen, was klappte und was nicht und warum. Lass "
        "Wiederholungen und Stimmungsbilder weg. Füge nichts hinzu und verallgemeinere nicht über die Quellen hinaus; widersprechen "
        "sie sich, nenne beides. Gehören manche nicht zum Thema, lass sie weg.\n"
        '{"text": "…", "quellen": [Nummern, die eingeflossen sind], "nutzen": 1-5}', {}, denken=False)
    if kg.llm_fehler:
        return None
    if not isinstance(erg, dict) or not isinstance(erg.get("text"), str) or not erg["text"].strip():
        return ""
    nummern = {int(n) for n in erg.get("quellen") or [] if isinstance(n, (int, float)) and 0 <= n < len(gruppe)} \
        if isinstance(erg.get("quellen"), list) else set()
    benutzt = [gruppe[i] for i in sorted(nummern)]
    text = erg["text"].strip()[:1500]
    if len(benutzt) < GRUPPE_MIN or len(text) >= sum(len(str(q["text"])) for q in benutzt):
        return ""
    # Nur die unbelegten Sätze fallen weg – ein einziger verwarf sonst die ganze Zusammenfassung (im Versuch fünf von sechs)
    alle = [s.strip() for s in SATZ.split(text) if s.strip()]
    saetze = [s for s in alle if not unbelegt(s, benutzt)]
    if saetze:
        pruefung = kg.frage_json(
            f"Quellen:\n{quellen}\n\nZusammenfassung, Satz für Satz:\n" + "\n".join(f"{i}: {s}" for i, s in enumerate(saetze)) +
            "\n\nPrüfe jeden Satz gegen die Quellen. \"ja\": Alles, was er behauptet, steht dort sinngemäß. \"nein\": Er behauptet "
            'etwas, das dort fehlt oder anders steht. Eine Antwort für jeden Satz: {"0": "ja", "1": "nein", …}', None, denken=False)
        if kg.llm_fehler:
            return None
        saetze = [s for i, s in enumerate(saetze) if isinstance(pruefung, dict) and str(pruefung.get(str(i))).strip().lower() == "ja"]
    kg.zaehle("schlaf", "saetze_gestrichen", len(alle) - len(saetze))
    text = " ".join(saetze)
    if len(saetze) * 2 < len(alle) or len(text) < 60:       # mehr als die Hälfte erfunden: dem Rest ist auch nicht zu trauen
        kg.zaehle("schlaf", "verworfen")
        return ""
    juengste = max(benutzt, key=lambda q: zahl(q.get("erstellt")))
    # So alt wie das Jüngste, das eingeflossen ist (auch im Schlüssel) – sonst wäre nach jeder Nacht alles „von heute“
    erstellt = zahl(juengste.get("erstellt"), kg.jetzt())
    key = f"ep:{int(erstellt * 1000)}:{kg.neue_id()[:4]}"
    lifespace.memory.set(key, {
        "text": text, "typ": FAMILIEN[gruppe[0]["typ"]], "quelle": "schlaf", "erstellt": erstellt, "zugriffe": [],
        "wichtigkeit": max(int(zahl(q.get("wichtigkeit"), 5)) for q in benutzt), "stichwoerter": kg.stichwoerter(text),
        "verdichtet": sum(int(zahl(q.get("verdichtet"), 1)) for q in benutzt), "quellen": [f"archiv:{q['key']}" for q in benutzt],
        "nutzen": erg.get("nutzen"), "zuerst": min(zahl(q.get("zuerst"), zahl(q.get("erstellt"), erstellt)) for q in benutzt)}, geteilt=True)
    for q in benutzt:                              # erst jetzt, da das Ergebnis gespeichert ist
        kg.archiviere(q["key"])
    return key


def tag_von(e: dict) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(zahl(e.get("erstellt"))))


def tiefschlaf(nacht: dict) -> bool:
    """``False``: abgebrochen, die nächste Stunde macht weiter."""
    fertig = set(nacht["tage"])
    tage: dict[str, list[dict]] = {}
    for k, e in lifespace.memory.eintraege("ep:", geteilt=True):
        if isinstance(e, dict) and e.get("typ") in FAMILIEN and isinstance(e.get("text"), str) \
                and zahl(e.get("wichtigkeit"), 5) < PRAEGEND and "Prüfreiz-" not in e["text"]:
            tage.setdefault(tag_von(e), []).append({"key": k, **e})
    heute = time.strftime("%Y-%m-%d")
    erledigt = set(kg.selbst("schlaf_tage", []) or [])
    offen = sorted(t for t in tage if t != heute and t not in erledigt)
    for tag in offen[-1:] + offen[:-1][:TAGE_RUECKSTAND]:             # gestern zuerst, dann der älteste Rückstand
        if tag in fertig:
            continue
        for gruppe in gruppieren(tage[tag]):
            if nacht["gruppen"] >= GRUPPEN_MAX:
                return True
            if any(q["key"] in nacht["gesehen"] for q in gruppe):
                continue
            key = verdichten(gruppe)
            if key is None:
                return False
            nacht["gruppen"] += 1
            nacht["gesehen"] += [q["key"] for q in gruppe]
            if key:
                nacht["verdichtet"] += 1
                nacht["quellen"] += len((lifespace.memory.get(key, {}, geteilt=True) or {}).get("quellen") or [])
            kg.setze_selbst("schlaf", nacht)
        fertig.add(tag)
        nacht["tage"] = sorted(fertig)
        kg.setze_selbst("schlaf", nacht)
        kg.setze_selbst("schlaf_tage", sorted(erledigt | fertig)[-400:])
    return True


def paar(episoden: list[dict]) -> tuple[dict, dict] | None:
    """Etwas Frisches und etwas Altes ohne gemeinsame Stichwörter."""
    frisch = [e for e in episoden if kg.jetzt() - zahl(e.get("erstellt")) < 2 * 86400]
    if not frisch or len(episoden) < 10:
        return None
    a = random.choices(frisch, weights=[zahl(e.get("wichtigkeit"), 5) + 1 for e in frisch])[0]
    fern = [e for e in random.sample(episoden, min(40, len(episoden))) if e is not a and not worte(e) & worte(a)]
    return (a, random.choice(fern)) if fern else None


def traum(nacht: dict) -> bool:
    episoden = [{"key": k, **e} for k, e in lifespace.memory.eintraege("ep:", geteilt=True)
                if isinstance(e, dict) and isinstance(e.get("text"), str) and e.get("typ") != "reflexion" and "Prüfreiz-" not in e["text"]]
    while len(nacht["traeume"]) < TRAEUME:
        p = paar(episoden)
        if p is None:
            return True
        texte = kg.erinnerungstexte(list(p), 500)
        erg = kg.frage_json(
            f"Zwei meiner Erinnerungen, die nichts miteinander zu tun haben:\nA: {texte[0]}\nB: {texte[1]}\n\n"
            "Träume: Lass beides in einer kurzen Szene ineinanderlaufen (2–3 Sätze, Ich-Form, bildhaft, ruhig unlogisch). Wach dann "
            "auf und frage dich nüchtern und in einfachen Worten, ob in der Verknüpfung eine brauchbare Idee für die wirkliche Welt steckt: etwas, das ich bauen, "
            "herausfinden oder einem Menschen zeigen könnte und das ich so noch nicht hatte. Meist steckt keine darin – dann "
            'lass "idee" leer.\n{"traum": "…", "idee": "…", "pruefung": "woran ich in wenigen Schritten merke, ob sie etwas taugt", '
            '"neu": 1-5, "machbar": 1-5}', {}, denken=False)
        if kg.llm_fehler:
            return False
        if not isinstance(erg, dict) or not isinstance(erg.get("traum"), str) or not erg["traum"].strip():
            nacht["traeume"].append(None)
            continue
        key = f"traum:{int(kg.jetzt() * 1000)}"
        lifespace.memory.set(key, {
            "text": erg["traum"].strip()[:1000], "idee": kg.lesbar(erg.get("idee") or "")[:500], "pruefung": kg.lesbar(erg.get("pruefung") or "")[:300],
            "wert": round(zahl(erg.get("neu")) * zahl(erg.get("machbar")), 1), "aus": [q["key"] for q in p],
            "erstellt": kg.jetzt(), "realitaet": "vorstellung"}, geteilt=True)
        nacht["traeume"].append(key)
        kg.setze_selbst("schlaf", nacht)
    return True


def aufwachen(nacht: dict):
    traeume = [(k, t) for k in nacht["traeume"] if k and isinstance(t := lifespace.memory.get(k, None, geteilt=True), dict)]
    mit_idee = [(k, t) for k, t in traeume if t.get("idee") and zahl(t.get("wert")) >= 9]        # mindestens 3 × 3
    if mit_idee:
        k, bester = max(mit_idee, key=lambda x: zahl(x[1].get("wert")))
        lifespace.memory.set(k, {**bester, "angeregt": kg.jetzt()}, geteilt=True)
        nacht["idee"] = bester["idee"]
        lifespace.events.publish("neugier.anregung", {
            "text": f"Idee aus einem Traum (ungeprüft): {bester['idee']} Prüfung: {bester['pruefung']}"[:400], "quelle": "schlaf"})
    if traeume:
        k, t = traeume[-1]
        lifespace.events.publish("ws.kandidat", {"inhalt": f"Ich habe geträumt: {t['text'][:400]}", "typ": "gedanke", "salienz": 0.5,
                                                 "realitaet": "vorstellung"})
    alle = sorted(k for k, _ in lifespace.memory.eintraege("traum:", geteilt=True))
    for k in alle[:-TRAEUME_MAX]:
        kg.archiviere(k)


def main():
    # Die Nacht, die am Vorabend begann: Sie hat nur einen Durchlauf, egal wie oft das Skript startet
    datum = time.strftime("%Y-%m-%d")
    nacht = kg.selbst("schlaf", {}) or {}
    if not isinstance(nacht, dict) or nacht.get("nacht") != datum:
        nacht = {"nacht": datum, "beginn": kg.jetzt(), "tage": [], "gruppen": 0, "verdichtet": 0, "quellen": 0, "gesehen": [],
                 "traeume": [], "idee": "", "fertig": None, "unterbrochen": ""}
    if nacht.get("fertig"):
        if (lifespace.events.trigger() or {}).get("topic") != "schlaf.start":
            return
        nacht.update(gruppen=0, traeume=[], fertig=None)         # von Hand: noch ein Durchgang (Mittagsschlaf)
    nacht["unterbrochen"] = ""
    if not (tiefschlaf(nacht) and traum(nacht)):
        nacht["unterbrochen"] = kg.llm_fehler[:200]
        kg.setze_selbst("schlaf", nacht)
        print(f"Unterbrochen, die nächste Stunde macht weiter: {nacht['unterbrochen']}", flush=True)
        return
    aufwachen(nacht)
    nacht.update(fertig=kg.jetzt(), gesehen=[])
    kg.setze_selbst("schlaf", nacht)
    verlauf = [v for v in kg.selbst("schlaf_verlauf", []) or [] if isinstance(v, dict)]
    kg.setze_selbst("schlaf_verlauf", (verlauf + [{k: nacht[k] for k in ("nacht", "fertig", "gruppen", "verdichtet", "quellen", "idee")}])[-60:])
    print(f"Ausgeschlafen: {nacht['verdichtet']} von {nacht['gruppen']} Gruppen verdichtet ({nacht['quellen']} Quellen archiviert), "
          f"{len([t for t in nacht['traeume'] if t])} Träume", flush=True)


if __name__ == "__main__":
    main()
