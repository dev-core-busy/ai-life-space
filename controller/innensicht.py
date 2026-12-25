"""Innensicht-Kern – Aktivierungszugang und Lernen in Gewichten (0.11.38).

Das aktive LLM liegt hinter einer API: seine Aktivierungen und Gewichte sind unerreichbar. Für die beiden Lücken, die
Skeptiker heute konkret benennen – Introspektion ohne privilegierten Zugang (Singh u. a. 2026) und fehlendes
fortlaufendes Lernen (Hoel 2025/26) – gibt es deshalb ein kleines eigenes Modell (Qwen2.5-0.5B-Instruct, feste
Revision, ``modelle.KATALOG["innensicht"]``). Es ist ein MESSINSTRUMENT MIT GEDÄCHTNIS, kein zweites LLM: Skripte
können es nicht befragen, es denkt und antwortet nie für den Geist (genau ein aktives LLM bleibt).

* Alle ``LESEN_S``: neue Geist-Antworten und Gedanken → Affekt aus den Aktivierungen (Valenz/Erregung, Emotionsnähe);
  neue Nachrichten des Menschen → Überraschung (nats je Token) in Messfenstern = Vorhersagefehler auf
  Wahrnehmungsebene (PP-1). Abgleich mit der Valenz aus ``antrieb`` (Kohärenz).
* Einmal am Tag: Konzeptinjektion gegen Kontrolldurchläufe (Indikator „Introspektion mit privilegiertem Zugang“).
* Nachts: Konsolidierung – LoRA auf eigener Erfahrung (Gespräche, geprüfte Ergebnisse). Übernommen nur, wenn
  zurückgehaltene eigene Texte besser vorhergesagt werden und das Allgemeine nicht leidet; sonst verworfen.
* Ergebnisse unter ``selbst:innensicht`` – schreibt nur der Controller.

Ressourcen: eigene Umgebung ``data/innensicht-venv`` (torch CPU u. a., ~1 GB), Modell ~1 GB, im Betrieb ~1,3 GB RAM,
Hilfsprozess endet nach ``LEERLAUF_S``. Standardmäßig aus (Konfiguration → System → Geist).
"""

from __future__ import annotations

import asyncio
import logging
import random
import shutil
import sys
import time
from pathlib import Path
from typing import Callable

from .auslastung import speicher
from .modelle import Modelle
from .store import SHARED, Store
from .worker import Worker, WorkerFehler

log = logging.getLogger(__name__)

SCHLUESSEL = "selbst:innensicht"
MODELL = "innensicht"
TORCH_INDEX = "https://download.pytorch.org/whl/cpu"
TORCH = "torch==2.16.0+cpu"
PAKETE = ("transformers==5.27.1", "peft==0.22.0", "safetensors==0.8.0")
LEERLAUF_S = 300
LESEN_S = 600
LESEN_JE_RUNDE = 16
WAHRNEHMUNG_FENSTER = 20          # Nachrichten des Menschen je Messfenster
FENSTER_MAX = 24
AFFEKT_FENSTER = 10
KOHAERENZ_MAX = 200
INTROSPEKTION_S = 24 * 3600
INTROSPEKTION_VERSUCHE = 12       # je Bedingung und Tag
INTROSPEKTION_TAGE = 10           # so viele Tagesläufe zählen zusammen
STAERKE = 0.5                     # Injektionsstärke relativ zur typischen Aktivierungsnorm – vorab festgelegt, nie
                                  # nachträglich an Ergebnisse angepasst (sonst wäre der Test wertlos)
KONSOLIDIEREN_STUNDE = 3
KONSOLIDIEREN_MIN = 12            # so viele neue Erfahrungstexte braucht eine Konsolidierung
KONSOLIDIEREN_TAGE = 7
SCHRITTE, LERNRATE, RANG = 40, 2e-4, 8
TRAINING_MAX_S = 2700             # höchstens 45 min Training (bf16 auf schwacher CPU: ~90 s je Schritt)
BESSER_MIN = 0.02                 # eigene Erfahrung mindestens 2 % besser vorhergesagt …
VERGESSEN_MAX = 0.02              # … und Allgemeines höchstens 2 % schlechter
KORPUS = Path(__file__).with_name("innensicht_korpus.txt")
UMGEBUNG_WIEDERHOLEN_S = 3600
START_RUHE_S = 900                # nach dem Start laden erst alle anderen: Live (2 GB) hing der Controller zweimal hintereinander daran
FREI_MIN = 600 * 2**20            # so viel Speicher muss frei sein, bevor das Modell geladen wird


def _zahl(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def pearson(paare: list) -> float | None:
    xs = [(_zahl(p[0]), _zahl(p[1])) for p in paare if isinstance(p, (list, tuple)) and len(p) == 2]
    xs = [(a, b) for a, b in xs if a is not None and b is not None]
    if len(xs) < 10:
        return None
    ma, mb = sum(a for a, _ in xs) / len(xs), sum(b for _, b in xs) / len(xs)
    va = sum((a - ma) ** 2 for a, _ in xs)
    vb = sum((b - mb) ** 2 for _, b in xs)
    if va <= 0 or vb <= 0:
        return None
    return round(sum((a - ma) * (b - mb) for a, b in xs) / (va * vb) ** 0.5, 3)


def uebernehmen(ergebnis: dict) -> tuple[bool, str]:
    """Entscheidung über eine Konsolidierung – nur messbar Besseres wird übernommen."""
    ev, en = _zahl(ergebnis.get("eigen_vorher")), _zahl(ergebnis.get("eigen_nachher"))
    av, an = _zahl(ergebnis.get("allgemein_vorher")), _zahl(ergebnis.get("allgemein_nachher"))
    if None in (ev, en, av, an) or ev <= 0 or av <= 0:
        return False, "keine vollständige Messung"
    if en > ev * (1 - BESSER_MIN):
        return False, f"eigene Erfahrung nicht genug besser vorhergesagt ({ev:.3f} → {en:.3f})"
    if an > av * (1 + VERGESSEN_MAX):
        return False, f"Allgemeines verschlechtert ({av:.3f} → {an:.3f}) – Vergessen"
    return True, f"eigene Erfahrung {ev:.3f} → {en:.3f}, Allgemeines {av:.3f} → {an:.3f}"


def erfahrung(dialog: list[dict], ziele: list[dict], seit: float) -> list[str]:
    """Texte eigener Erfahrung: Gesprächswechsel (Mensch → meine Antwort) und unabhängig geprüfte Ergebnisse."""
    texte, frage = [], None
    for e in dialog:
        d = e.get("data") if isinstance(e.get("data"), dict) else {}
        if e.get("ts", 0) < seit or d.get("von") == "pruefstand" or d.get("an") == "pruefstand":
            continue
        text = str(d.get("text") or "").strip()
        if e.get("topic") == "dialog.eingabe" and not d.get("freigabe_antwort") and text:
            frage = text
        elif e.get("topic") == "dialog.antwort" and text and frage:
            texte.append(f"Mensch: {frage[:600]}\nIch: {text[:900]}")
            frage = None
    for z in ziele:
        if (isinstance(z, dict) and z.get("status") == "erreicht" and isinstance(z.get("geprueft"), str)
                and z["geprueft"] and not z["geprueft"].startswith("nicht prüfbar")
                and _zahl(z.get("erledigt") or z.get("geaendert") or 0) and (z.get("erledigt") or z.get("geaendert")) >= seit):
            texte.append(f"Ziel: {str(z.get('text'))[:300]}\nErreicht: {str(z.get('ergebnis') or '')[:900]}")
    return texte


class Innensicht:
    def __init__(self, store: Store, modelle: Modelle, data_dir: Path, aktiv: Callable[[], bool],
                 ist_pausiert: Callable[[], bool], publish: Callable, mensch_da: Callable[[], bool] = lambda: False):
        self.store, self.modelle, self.aktiv = store, modelle, aktiv
        self.ist_pausiert, self.publish, self.mensch_da = ist_pausiert, publish, mensch_da
        self.verzeichnis = data_dir / "innensicht"
        self.venv = data_dir / "innensicht-venv"
        self.adapter = self.verzeichnis / "adapter"
        self.kandidat = self.verzeichnis / "kandidat"
        self.worker = Worker("controller.innensicht_worker", [str(modelle.pfad(MODELL)), str(self.adapter)],
                             leerlauf_s=LEERLAUF_S, timeout_s=900, name="Innensicht",
                             python=str(self.venv / "bin" / "python"))
        self.fehler = ""
        self.umgebung_zustand = ""
        self._umgebung_nach = 0.0
        self._laden_nach = 0.0

    # -- Umgebung und Modell -------------------------------------------------
    def _marke(self) -> str:
        return "\n".join((TORCH, *PAKETE))

    def umgebung_bereit(self) -> bool:
        m = self.venv / "pakete.txt"
        return (self.venv / "bin" / "python").exists() and m.exists() and m.read_text() == self._marke()

    def platz(self) -> bool:
        """Ist genug Speicher frei, um das Modell zu laden (oder ist es schon geladen)?"""
        s = speicher(None)
        if self.worker.laeuft or not s or s["gesamt"] - s["belegt"] >= FREI_MIN:
            return True
        self.fehler = f"Zu wenig freier Arbeitsspeicher ({(s['gesamt'] - s['belegt']) // 2**20} MB) – neuer Versuch in {LESEN_S // 60} Minuten"
        return False

    def bereit(self) -> bool:
        return self.aktiv() and self.umgebung_bereit() and self.modelle.vorhanden(MODELL)

    async def _pip(self, *args: str):
        proc = await asyncio.create_subprocess_exec(
            str(self.venv / "bin" / "python"), "-m", "pip", "install", "-q", "--disable-pip-version-check",
            "--no-cache-dir", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(err.decode(errors="replace").strip().splitlines()[-1:] or ["pip fehlgeschlagen"])

    async def umgebung_sicherstellen(self):
        """Eigene Umgebung mit festen Versionen (torch nur als CPU-Ausgabe) – nur wenn die Innensicht an ist."""
        if self.umgebung_bereit():
            return
        self.umgebung_zustand = "wird eingerichtet (torch CPU, transformers, peft – einmalig ~1 GB)"
        try:
            if not (self.venv / "bin" / "python").exists():
                proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "venv", str(self.venv))
                if await proc.wait() != 0:
                    raise RuntimeError("venv konnte nicht angelegt werden")
            await self._pip("--index-url", TORCH_INDEX, TORCH)
            await self._pip(*PAKETE)
            (self.venv / "pakete.txt").write_text(self._marke())
            self.umgebung_zustand = ""
        except Exception as exc:
            self.umgebung_zustand = f"fehler: {exc}"[:300]
            raise

    def status(self) -> dict:
        return {"aktiv": self.aktiv(), "bereit": self.bereit(), "umgebung": self.umgebung_bereit(),
                "umgebung_zustand": self.umgebung_zustand, "modell": "Qwen2.5-0.5B-Instruct",
                "modell_vorhanden": self.modelle.vorhanden(MODELL), "geladen": self.worker.laeuft,
                "adapter": (self.adapter / "adapter_config.json").exists(),
                "fehler": self.fehler or self.worker.fehler or self.modelle.zustand.get(MODELL, "")}

    # -- Zustand -------------------------------------------------------------
    def zustand(self) -> dict:
        z = self.store.mem_get(SHARED, SCHLUESSEL)
        return z if isinstance(z, dict) else {}

    def _speichern(self, z: dict):
        self.store.mem_set(SHARED, SCHLUESSEL, {**z, "zeit": time.time()})

    # -- Lesen ---------------------------------------------------------------
    def _neue_texte(self, seit: float) -> tuple[list[tuple[float, str]], list[tuple[float, str]]]:
        """Neue eigene Texte (Antworten, Gedanken) und neue Wahrnehmungen (Nachrichten des Menschen) seit ``seit``."""
        eigen, wahrnehmung = [], []
        for e in self.store.dialog(self.store.DIALOG_MAX):
            d = e.get("data") if isinstance(e.get("data"), dict) else {}
            ts, text = float(e.get("ts") or 0), str(d.get("text") or "").strip()
            if ts <= seit or not text or d.get("von") == "pruefstand" or d.get("an") == "pruefstand":
                continue
            if e.get("topic") == "dialog.antwort":
                eigen.append((ts, text))
            elif e.get("topic") == "dialog.eingabe" and not d.get("freigabe_antwort"):
                wahrnehmung.append((ts, text))
        strom = self.store.mem_get(SHARED, "selbst:gedankenstrom")
        for g in strom if isinstance(strom, list) else []:
            if isinstance(g, dict) and _zahl(g.get("zeit")) and g["zeit"] > seit and isinstance(g.get("gedanke"), str):
                eigen.append((float(g["zeit"]), g["gedanke"]))
        # die ÄLTESTEN zuerst – ``gelesen_bis`` rückt nur bis zum zuletzt Gelesenen vor, ein Rückstand folgt später
        alle = sorted([(ts, 0, t) for ts, t in eigen] + [(ts, 1, t) for ts, t in wahrnehmung])[:LESEN_JE_RUNDE]
        return [(ts, t) for ts, a, t in alle if a == 0], [(ts, t) for ts, a, t in alle if a == 1]

    async def lesen(self) -> dict:
        z = self.zustand()
        seit = _zahl(z.get("gelesen_bis")) or time.time() - 3600
        eigen, wahrnehmung = self._neue_texte(seit)
        if not eigen and not wahrnehmung:
            return z
        texte = [t for _, t in eigen] + [t for _, t in wahrnehmung]
        erg = (await self.worker.anfrage({"art": "lesen", "texte": texte}))["ergebnisse"]
        affekte = [r for r in erg[:len(eigen)] if isinstance(r, dict)]
        ueber = [r["ueberraschung"] for r in erg[len(eigen):] if isinstance(r, dict) and _zahl(r.get("ueberraschung"))]
        verlauf = [a for a in z.get("affekt_verlauf") or [] if isinstance(a, dict)] + [
            {"zeit": ts, "valenz": r["valenz"], "erregung": r["erregung"]} for (ts, _), r in zip(eigen, erg) if r]
        verlauf = verlauf[-AFFEKT_FENSTER * 10:]
        if affekte:
            juengste = verlauf[-AFFEKT_FENSTER:]
            z["affekt"] = {"valenz": round(sum(a["valenz"] for a in juengste) / len(juengste), 3),
                           "erregung": round(sum(a["erregung"] for a in juengste) / len(juengste), 3),
                           "emotionen": affekte[-1].get("emotionen"), "texte": len(juengste), "zeit": time.time()}
            an = self.store.mem_get(SHARED, "selbst:antrieb")
            st = an.get("stimmung") if isinstance(an, dict) and isinstance(an.get("stimmung"), dict) else {}
            if _zahl(st.get("valenz")) is not None:          # gefühlte (berechnete) gegen gemessene Valenz
                paare = [p for p in z.get("kohaerenz_paare") or [] if isinstance(p, list)]
                z["kohaerenz_paare"] = (paare + [[st["valenz"], z["affekt"]["valenz"]]])[-KOHAERENZ_MAX:]
                z["kohaerenz"] = pearson(z["kohaerenz_paare"])
            await self.publish("innensicht.affekt", {k: z["affekt"][k] for k in ("valenz", "erregung", "emotionen")})
        offen = [x for x in z.get("wahrnehmung_offen") or [] if _zahl(x) is not None] + ueber
        fenster = [x for x in z.get("wahrnehmung_fenster") or [] if _zahl(x) is not None]
        while len(offen) >= WAHRNEHMUNG_FENSTER:
            teil, offen = offen[:WAHRNEHMUNG_FENSTER], offen[WAHRNEHMUNG_FENSTER:]
            fenster.append(round(sum(teil) / len(teil), 4))
        z.update({"affekt_verlauf": verlauf, "wahrnehmung_offen": offen, "wahrnehmung_fenster": fenster[-FENSTER_MAX:],
                  "gelesen_bis": max([ts for ts, _ in eigen + wahrnehmung] + [seit])})
        self._speichern(z)
        return z

    # -- Introspektion -------------------------------------------------------
    async def introspektion(self, versuche: int = INTROSPEKTION_VERSUCHE) -> dict:
        r = await self.worker.anfrage({"art": "introspektion", "versuche": versuche, "staerke": STAERKE,
                                       "seed": random.randrange(1 << 30)})
        z = self.zustand()
        laeufe = [x for x in z.get("introspektion_laeufe") or [] if isinstance(x, dict)]
        laeufe = (laeufe + [{**{k: r.get(k) for k in ("injiziert", "kontrolle", "treffer", "fehlalarme", "benannt",
                                                       "schicht", "staerke")}, "zeit": time.time()}])[-INTROSPEKTION_TAGE:]
        summe = {k: sum(int(_zahl(x.get(k)) or 0) for x in laeufe)
                 for k in ("injiziert", "kontrolle", "treffer", "fehlalarme", "benannt")}
        z.update({"introspektion_laeufe": laeufe, "introspektion": {**summe, "laeufe": len(laeufe),
                                                                     "beispiele": r.get("beispiele", [])[:8],
                                                                     "zeit": time.time()}})
        self._speichern(z)
        return z["introspektion"]

    # -- Konsolidierung -------------------------------------------------------
    def _allgemein(self) -> list[str]:
        return [z.strip() for z in KORPUS.read_text().split("\n\n") if z.strip()] if KORPUS.exists() else []

    async def konsolidieren(self, jetzt: float | None = None) -> dict | None:
        jetzt = jetzt or time.time()
        z = self.zustand()
        seit = max(jetzt - KONSOLIDIEREN_TAGE * 86400, _zahl(z.get("konsolidiert_bis")) or 0)
        ziele = [self.store.mem_get(SHARED, k) for k in self.store.mem_keys(SHARED, "ziel:")]
        texte = erfahrung(self.store.dialog(self.store.DIALOG_MAX), ziele, seit)
        if len(texte) < KONSOLIDIEREN_MIN:
            return None
        rnd = random.Random(int(jetzt))
        rnd.shuffle(texte)
        n_held = max(3, len(texte) // 5)
        heldout, beispiele = texte[:n_held], texte[n_held:]
        shutil.rmtree(self.kandidat, ignore_errors=True)
        try:
            r = await self.worker.anfrage({"art": "konsolidieren", "beispiele": beispiele, "heldout": heldout,
                                           "allgemein": self._allgemein(), "ziel": str(self.kandidat),
                                           "schritte": SCHRITTE, "lr": LERNRATE, "rang": RANG, "seed": int(jetzt),
                                           "zeit_max_s": TRAINING_MAX_S}, timeout_s=TRAINING_MAX_S + 1800)
        finally:
            await self.worker.stop()          # das Modell im Speicher ist verändert: neu laden (mit oder ohne Adapter)
        ok, grund = uebernehmen(r)
        if ok:
            alt = self.verzeichnis / "adapter-vorher"
            shutil.rmtree(alt, ignore_errors=True)
            if self.adapter.exists():
                self.adapter.rename(alt)
            self.kandidat.rename(self.adapter)
        else:
            shutil.rmtree(self.kandidat, ignore_errors=True)
        eintrag = {**{k: r.get(k) for k in ("eigen_vorher", "eigen_nachher", "allgemein_vorher", "allgemein_nachher",
                                            "schritte", "datentyp", "verlust_anfang", "verlust_ende")},
                   "uebernommen": ok, "grund": grund, "texte": len(texte), "zeit": jetzt}
        z = self.zustand()
        z["konsolidierung"] = ([k for k in z.get("konsolidierung") or [] if isinstance(k, dict)] + [eintrag])[-30:]
        z["konsolidiert_bis"] = jetzt
        self._speichern(z)
        await self.publish("innensicht.konsolidiert", {"uebernommen": ok, "grund": grund})
        log.info("Innensicht-Konsolidierung: %s (%s)", "übernommen" if ok else "verworfen", grund)
        return eintrag

    # -- Schleife ------------------------------------------------------------
    async def schleife(self):
        loop = asyncio.get_running_loop()
        await asyncio.sleep(START_RUHE_S)
        while True:
            try:
                self.fehler = ""
                if self.aktiv() and not self.ist_pausiert() and not self.mensch_da():
                    if not self.umgebung_bereit() and loop.time() >= self._umgebung_nach:
                        self._umgebung_nach = loop.time() + UMGEBUNG_WIEDERHOLEN_S
                        await self.umgebung_sicherstellen()
                    if not self.modelle.vorhanden(MODELL) and loop.time() >= self._laden_nach:
                        self._laden_nach = loop.time() + UMGEBUNG_WIEDERHOLEN_S
                        await self.modelle.sicherstellen(MODELL)
                    if self.bereit() and self.platz():
                        await self.allein(self.runde())
                elif self.worker.laeuft:
                    await self.worker.stop()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 – die Innensicht darf den Controller nie stören
                self.fehler = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("Innensicht: %s", self.fehler)
            await asyncio.sleep(LESEN_S)

    async def allein(self, arbeit):
        """Nur, solange niemand da ist: Der Kern braucht ein halbes Gigabyte und mehrere Kerne. Live (2 GB) stockte der
        Controller dadurch mitten im Gespräch, und der Browser verlor Mikrofon und Lautsprecher."""
        lauf = asyncio.ensure_future(arbeit)
        try:
            while not (await asyncio.wait({lauf}, timeout=1))[0]:
                if self.mensch_da():
                    lauf.cancel()
                    await asyncio.wait({lauf})
                    self.worker.abbrechen()
                    return
            lauf.result()
        finally:
            lauf.cancel()

    async def runde(self):
        await self.lesen()
        z, jetzt = self.zustand(), time.time()
        if jetzt - (_zahl((z.get("introspektion") or {}).get("zeit")) or 0) > INTROSPEKTION_S:
            await self.introspektion()
        if (time.localtime(jetzt).tm_hour == KONSOLIDIEREN_STUNDE
                and jetzt - (_zahl(z.get("konsolidiert_versucht")) or 0) > 20 * 3600):
            z = self.zustand()
            z["konsolidiert_versucht"] = jetzt
            self._speichern(z)
            await self.konsolidieren(jetzt)

    async def stop(self):
        await self.worker.stop()


__all__ = ["Innensicht", "WorkerFehler", "pearson", "uebernehmen", "erfahrung"]
