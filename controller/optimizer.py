"""Selbstoptimierung: ein Skript schlägt eine Änderung an sich selbst vor.

Ablauf von ``propose_change``:
1. Pfade prüfen (nur im eigenen Skriptverzeichnis), Python-Dateien auf Syntax prüfen.
2. Alte und neue Version in Probe-Verzeichnisse unter ``data/proben/`` kopieren.
3. Hat das (neue) Manifest einen ``test``: neue Version in einer Test-Sandbox prüfen, die alte
   ebenfalls (Vergleichswert). Letzte Ausgabezeile ``{"messwert": <Zahl>}`` = Messwert.
4. Übernahme nur, wenn der Test besteht und – sofern beide Messwerte vorliegen – der neue
   besser ist (``messwert_richtung``). Ohne Test: nur Syntaxprüfung („ungeprüft“).
5. Vor der Übernahme werden die betroffenen Dateien unter ``data/sicherungen/`` gesichert
   (unabhängig von Git). Wirksam wird die Änderung beim nächsten Start; das Skript kann sich
   mit ``lifespace.self.restart()`` sofort neu starten lassen.
6. Stürzt das Skript danach mehrfach ab, stellt der Controller die Sicherung automatisch wieder her.
"""

from __future__ import annotations

import ast
import asyncio
import difflib
import json
import logging
import shutil
import time
from pathlib import Path

from . import manifest as manifest_mod
from .manifest import ManifestError
from .sandbox import SandboxError, SandboxManager
from .store import Store

log = logging.getLogger(__name__)

MAX_FILES = 50
MAX_FILE_SIZE = 1024 * 1024
ROLLBACK_CRASHES = 3          # Abstürze nach einer Änderung bis zur automatischen Rücknahme
WATCH_WINDOW = 3600           # so lange (s) nach einer Übernahme wird auf Abstürze geachtet


class OptimizerError(Exception):
    pass


def _safe_rel(path: str) -> Path:
    p = Path(path or "")
    if not path or p.is_absolute() or ".." in p.parts or p.parts[0] in (".", "") \
            or any(part.startswith(".git") for part in p.parts):
        raise OptimizerError(f"Ungültiger Pfad: {path!r} (nur relative Pfade im eigenen Skriptverzeichnis)")
    return p


def parse_messwert(output: str) -> float | None:
    for line in reversed(output.strip().splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
        except ValueError:
            return None
        if isinstance(data, dict) and isinstance(data.get("messwert"), (int, float)) \
                and not isinstance(data.get("messwert"), bool):
            return float(data["messwert"])
        return None
    return None


def better(new: float, old: float, richtung: str, abstand: float = 0.0) -> bool:
    """Besser um mehr als ``abstand`` (Manifest ``messwert_abstand``: gegen Messrauschen)."""
    return new > old + abstand if richtung == "hoch" else new < old - abstand


class Optimizer:
    def __init__(self, sandbox: SandboxManager, store: Store, data_dir: Path, publish=None, approvals=None):
        self.sandbox = sandbox
        self.store = store
        self.data_dir = data_dir
        self.publish = publish            # async (topic, data) -> None
        self.approvals = approvals        # ApprovalManager (Human-in-the-Loop) oder None
        self.watch: dict[str, dict] = {}  # Skript -> {"id", "seit", "abstuerze"}
        self._locks: dict[str, asyncio.Lock] = {}

    @property
    def backup_root(self) -> Path:
        return self.data_dir / "sicherungen"

    @property
    def probe_root(self) -> Path:
        return self.data_dir / "proben"

    async def _event(self, status: str, data: dict):
        if self.publish:
            try:
                await self.publish(f"selbstoptimierung.{status}", data)
            except Exception:  # noqa: BLE001
                log.exception("Ereignis selbstoptimierung.%s", status)

    # -- Vorschlag ----------------------------------------------------------
    async def propose(self, script: str, dateien: dict | None, loeschen: list | None,
                      beschreibung: str) -> dict:
        if not script or "@" in script or not manifest_mod.NAME_RE.match(script):
            raise OptimizerError("Nur ein laufendes Skript kann sich selbst ändern")
        folder = self.sandbox.cfg.life_space_dir / script
        if not folder.is_dir():
            raise OptimizerError(f"Skriptverzeichnis {script!r} fehlt")
        dateien = dateien or {}
        loeschen = loeschen or []
        if not isinstance(dateien, dict) or not isinstance(loeschen, list):
            raise OptimizerError("dateien muss ein Objekt {pfad: inhalt}, loeschen eine Liste sein")
        if not dateien and not loeschen:
            raise OptimizerError("Keine Änderung angegeben")
        if len(dateien) + len(loeschen) > MAX_FILES:
            raise OptimizerError(f"Höchstens {MAX_FILES} Dateien je Änderung")
        changes: dict[Path, str] = {}
        for path, content in dateien.items():
            if not isinstance(content, str):
                raise OptimizerError(f"Inhalt von {path!r} muss Text sein")
            if len(content.encode()) > MAX_FILE_SIZE:
                raise OptimizerError(f"{path!r} ist zu groß (max. 1 MiB)")
            changes[_safe_rel(path)] = content
        deletions = [_safe_rel(p) for p in loeschen]
        for d in deletions:
            if not (folder / d).is_file():
                raise OptimizerError(f"Zu löschende Datei {str(d)!r} gibt es nicht")
        beschreibung = str(beschreibung or "").strip()[:2000]

        lock = self._locks.setdefault(script, asyncio.Lock())
        async with lock:
            return await self._evaluate(script, folder, changes, deletions, beschreibung)

    async def _evaluate(self, script, folder, changes, deletions, beschreibung) -> dict:
        dateien = sorted({str(p) for p in changes} | {str(p) for p in deletions})
        # Syntax
        for rel, content in changes.items():
            if rel.suffix == ".py":
                try:
                    ast.parse(content, filename=str(rel))
                except SyntaxError as exc:
                    return self._reject(script, beschreibung, dateien,
                                        f"Syntaxfehler in {rel}: Zeile {exc.lineno}: {exc.msg}")
        try:
            old_mf = manifest_mod.load(folder)
        except ManifestError as exc:
            old_mf = None
            log.warning("Altes Manifest von %s ungültig: %s", script, exc)

        probe = self.probe_root / f"{script}-{int(time.time() * 1000)}"
        old_dir, new_dir = probe / "alt", probe / "neu"
        try:
            shutil.copytree(folder, old_dir / script, symlinks=True)
            shutil.copytree(folder, new_dir / script, symlinks=True)
            for rel, content in changes.items():
                target = new_dir / script / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content)
            for rel in deletions:
                (new_dir / script / rel).unlink()
            start = old_mf.einstiegspunkt if old_mf else "main.py"
            if any(str(r) == start and r.suffix == ".py" and manifest_mod.leeres_programm(c) for r, c in changes.items()):
                return self._reject(script, beschreibung, dateien, f"{start} enthält kein Programm")
            try:
                new_mf = manifest_mod.load(new_dir / script)
            except ManifestError as exc:
                return self._reject(script, beschreibung, dateien, f"Neues Manifest ungültig: {exc}")
            # Bewertung ist gesperrt: Hat das Skript einen Test, darf eine Selbständerung weder die
            # Testdatei noch die Bewertungsfelder im Manifest ändern – sonst könnte es seinen eigenen
            # Messwert fälschen (bei der Darwin Gödel Machine beobachtet). Gemessen wird beides mit
            # dem ALTEN Test.
            if old_mf and old_mf.test:
                touched = {str(p) for p in changes} | {str(p) for p in deletions}
                if old_mf.test in touched:
                    return self._reject(script, beschreibung, dateien,
                                        f"Die Testdatei {old_mf.test} ist für Selbständerungen gesperrt")
                if (new_mf.test, new_mf.messwert_richtung, new_mf.messwert_abstand, new_mf.test_timeout) != \
                        (old_mf.test, old_mf.messwert_richtung, old_mf.messwert_abstand, old_mf.test_timeout):
                    return self._reject(script, beschreibung, dateien,
                                        "test, messwert_richtung, messwert_abstand und test_timeout im Manifest "
                                        "sind gesperrt")
                new_mf = old_mf.__class__(**{**new_mf.as_dict(), "test": old_mf.test})

            vorher = nachher = None
            ausgabe = ""
            status = "angenommen"
            grund = ""
            if new_mf.test:
                rc, ausgabe = await self.sandbox.run_probe(script, new_dir, new_mf.test, new_mf.test_timeout, new_mf)
                if rc is None:
                    return self._reject(script, beschreibung, dateien,
                                        f"Test der neuen Version: Zeitüberschreitung ({new_mf.test_timeout} s)", ausgabe)
                if rc != 0:
                    return self._reject(script, beschreibung, dateien,
                                        f"Test der neuen Version fehlgeschlagen (Exit-Code {rc})", ausgabe)
                nachher = parse_messwert(ausgabe)
                if old_mf and old_mf.test and nachher is not None:
                    rc_old, out_old = await self.sandbox.run_probe(script, old_dir, old_mf.test,
                                                                   old_mf.test_timeout, old_mf)
                    if rc_old == 0:
                        vorher = parse_messwert(out_old)
                if vorher is not None and nachher is not None \
                        and not better(nachher, vorher, new_mf.messwert_richtung, new_mf.messwert_abstand):
                    abstand = f", nötig: mindestens {new_mf.messwert_abstand:g} besser" if new_mf.messwert_abstand else ""
                    return self._reject(script, beschreibung, dateien,
                                        f"Messwert nicht besser ({nachher:g} statt {vorher:g}, "
                                        f"besser ist {new_mf.messwert_richtung}{abstand})", ausgabe, vorher, nachher)
                grund = "Test bestanden" + (" und Messwert besser" if vorher is not None and nachher is not None else "")
            else:
                status = "angenommen_ungeprueft"
                grund = "Kein Test im Manifest – nur Syntax geprüft"
            if self.approvals and self.approvals.required("selbstaenderung"):
                from .approvals import ApprovalDenied
                diff = "".join(
                    "".join(difflib.unified_diff(
                        ((old_dir / script / rel).read_text(errors="replace").splitlines(True)
                         if (old_dir / script / rel).is_file() else []),
                        ((new_dir / script / rel).read_text(errors="replace").splitlines(True)
                         if (new_dir / script / rel).is_file() else []),
                        f"a/{rel}", f"b/{rel}"))
                    for rel in sorted({str(p) for p in changes} | {str(p) for p in deletions}))
                try:
                    notiz = await self.approvals.request(
                        "selbstaenderung", script, f"{script}: {beschreibung or 'Selbständerung'}",
                        {"beschreibung": beschreibung, "dateien": dateien, "diff": diff[-20000:],
                         "messwert_vorher": vorher, "messwert_nachher": nachher, "pruefung": grund})
                except ApprovalDenied as exc:
                    return self._reject(script, beschreibung, dateien, f"Freigabe verweigert: {exc}",
                                        ausgabe, vorher, nachher)
                grund += " · von Hand freigegeben" + (f" ({notiz})" if notiz else "")
        except SandboxError as exc:
            return self._reject(script, beschreibung, dateien, f"Test konnte nicht laufen: {exc}")
        finally:
            shutil.rmtree(probe, ignore_errors=True)

        opt_id = self.store.opt_add(script, beschreibung, "in_arbeit", dateien=dateien)
        sicherung = self._backup(script, folder, opt_id, changes, deletions)
        for rel, content in changes.items():
            target = folder / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        for rel in deletions:
            (folder / rel).unlink()
        self.store.opt_update(opt_id, status=status, grund=grund, messwert_vorher=vorher,
                              messwert_nachher=nachher, sicherung=str(sicherung),
                              test_ausgabe=ausgabe[-8000:])
        self.watch[script] = {"id": opt_id, "seit": time.time(), "abstuerze": 0}
        result = {"id": opt_id, "status": status, "grund": grund,
                  "messwert_vorher": vorher, "messwert_nachher": nachher, "dateien": dateien}
        await self._event("angenommen", {"skript": script, **result})
        result["hinweis"] = "Wirksam ab dem nächsten Start – lifespace.self.restart() startet sofort neu"
        return result

    async def restart_later(self, script: str, delay: float = 0.2):
        """Neustart NACH der Antwort an das Skript (sonst stürbe es mitten im Aufruf)."""
        async def later():
            await asyncio.sleep(delay)
            try:
                if self.sandbox.runs.get(script) and self.sandbox.runs[script].running:
                    await self.sandbox.stop(script, manuell=False)
                await self.sandbox.start(script)
            except SandboxError as exc:
                log.warning("Neustart von %s: %s", script, exc)
        self.sandbox._spawn(later())          # Referenz halten (sonst kann der Task verschwinden)

    def _reject(self, script, beschreibung, dateien, grund, ausgabe="", vorher=None, nachher=None) -> dict:
        opt_id = self.store.opt_add(script, beschreibung, "abgelehnt", grund=grund, dateien=dateien,
                                    messwert_vorher=vorher, messwert_nachher=nachher,
                                    test_ausgabe=(ausgabe or "")[-8000:])
        self.sandbox._spawn(self._event("abgelehnt", {"skript": script, "id": opt_id, "grund": grund}))
        return {"id": opt_id, "status": "abgelehnt", "grund": grund, "messwert_vorher": vorher,
                "messwert_nachher": nachher, "dateien": dateien,
                "test_ausgabe": (ausgabe or "")[-4000:]}

    def _backup(self, script, folder, opt_id, changes, deletions) -> Path:
        target = self.backup_root / script / str(opt_id)
        (target / "dateien").mkdir(parents=True, exist_ok=True)
        vorhanden, neu = [], []
        for rel in list(changes) + deletions:
            src = folder / rel
            if src.is_file():
                dst = target / "dateien" / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                vorhanden.append(str(rel))
            else:
                neu.append(str(rel))
        (target / "index.json").write_text(json.dumps({"vorhanden": vorhanden, "neu": neu}, ensure_ascii=False))
        return target

    # -- Abschalten -----------------------------------------------------------
    ABGESCHALTET = "abgeschaltet"

    async def retire(self, script: str, pfade: list | None, grund: str) -> dict:
        """Eigene Dateien stilllegen (z. B. kaputte Fähigkeiten): nach ``abgeschaltet/`` im Skriptordner
        verschieben – gesichert, in der Änderungsliste sichtbar und zurücknehmbar. Ohne Test: Abschalten
        fügt keinen Code hinzu. Einstiegspunkt, Manifest und Testdatei sind ausgenommen."""
        if not script or "@" in script or not manifest_mod.NAME_RE.match(script):
            raise OptimizerError("Nur ein laufendes Skript kann eigene Dateien abschalten")
        folder = self.sandbox.cfg.life_space_dir / script
        if not folder.is_dir():
            raise OptimizerError(f"Skriptverzeichnis {script!r} fehlt")
        if not isinstance(pfade, list) or not pfade:
            raise OptimizerError("pfade muss eine nicht leere Liste sein")
        if len(pfade) > MAX_FILES:
            raise OptimizerError(f"Höchstens {MAX_FILES} Dateien je Abschaltung")
        rels = [_safe_rel(str(p)) for p in pfade]
        try:
            mf = manifest_mod.load(folder)
            gesperrt = {"skript.yaml", mf.einstiegspunkt, mf.test or ""}
        except ManifestError:
            gesperrt = {"skript.yaml"}
        for rel in rels:
            if str(rel) in gesperrt:
                raise OptimizerError(f"{rel} kann nicht abgeschaltet werden")
            if rel.parts[0] == self.ABGESCHALTET:
                raise OptimizerError(f"{rel} ist schon abgeschaltet")
            if not (folder / rel).is_file():
                raise OptimizerError(f"Datei {str(rel)!r} gibt es nicht")
        grund = str(grund or "").strip()[:500]
        dateien = sorted(str(r) for r in rels)
        lock = self._locks.setdefault(script, asyncio.Lock())
        async with lock:
            opt_id = self.store.opt_add(script, f"Abgeschaltet: {', '.join(dateien)}", "in_arbeit",
                                        dateien=dateien, grund=grund)
            sicherung = self._backup(script, folder, opt_id, {}, rels)
            verschoben = {}
            for rel in rels:
                ziel = folder / self.ABGESCHALTET / rel
                if ziel.exists():
                    ziel = ziel.with_name(f"{ziel.stem}-{opt_id}{ziel.suffix}")
                ziel.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(folder / rel), str(ziel))
                verschoben[str(rel)] = str(ziel.relative_to(folder))
            index = json.loads((sicherung / "index.json").read_text())
            (sicherung / "index.json").write_text(json.dumps({**index, "verschoben": verschoben}, ensure_ascii=False))
            self.store.opt_update(opt_id, status="abgeschaltet", sicherung=str(sicherung))
        result = {"id": opt_id, "status": "abgeschaltet", "grund": grund, "dateien": dateien, "verschoben": verschoben}
        await self._event("abgeschaltet", {"skript": script, **result})
        return result

    # -- Rücknahme ------------------------------------------------------------
    async def restore(self, opt_id: int, grund: str) -> dict:
        opt = self.store.opt_get(int(opt_id))
        if not opt:
            raise OptimizerError(f"Änderung {opt_id} gibt es nicht")
        if opt["status"] not in ("angenommen", "angenommen_ungeprueft", "abgeschaltet"):
            raise OptimizerError(f"Änderung {opt_id} hat Status {opt['status']} – nichts zurückzunehmen")
        script = opt["script"]
        backup = Path(opt["sicherung"] or "")
        index_file = backup / "index.json"
        if not index_file.is_file():
            raise OptimizerError(f"Sicherung von Änderung {opt_id} fehlt")
        index = json.loads(index_file.read_text())
        folder = self.sandbox.cfg.life_space_dir / script
        was_running = bool(self.sandbox.runs.get(script) and self.sandbox.runs[script].running)
        if was_running:
            await self.sandbox.stop(script, manuell=False)
        for rel in index["vorhanden"]:
            dst = folder / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup / "dateien" / rel, dst)
        for rel in index["neu"]:
            (folder / rel).unlink(missing_ok=True)
        for ziel in (index.get("verschoben") or {}).values():   # abgeschaltete Kopie entfernen
            (folder / _safe_rel(ziel)).unlink(missing_ok=True)
        self.store.opt_update(int(opt_id), status="zurueckgenommen", grund=grund)
        self.watch.pop(script, None)
        await self._event("zurueckgenommen", {"skript": script, "id": int(opt_id), "grund": grund})
        if was_running:
            try:
                await self.sandbox.start(script)
            except SandboxError as exc:
                log.warning("Start nach Rücknahme von %s: %s", script, exc)
        return {"id": int(opt_id), "skript": script, "status": "zurueckgenommen", "grund": grund}

    async def on_exit(self, script: str, returncode: int, manuell: bool):
        """Zählt Abstürze nach einer Übernahme; ab ROLLBACK_CRASHES automatische Rücknahme."""
        w = self.watch.get(script)
        if not w or manuell or returncode == 0:
            return
        if time.time() - w["seit"] > WATCH_WINDOW:
            self.watch.pop(script, None)
            return
        w["abstuerze"] += 1
        log.warning("Skript %s nach Änderung %d abgestürzt (%d/%d)", script, w["id"], w["abstuerze"], ROLLBACK_CRASHES)
        if w["abstuerze"] >= ROLLBACK_CRASHES:
            try:
                await self.restore(w["id"], f"Automatisch zurückgenommen: {ROLLBACK_CRASHES} Abstürze nach der Änderung")
            except OptimizerError as exc:
                log.error("Automatische Rücknahme von %s fehlgeschlagen: %s", script, exc)
