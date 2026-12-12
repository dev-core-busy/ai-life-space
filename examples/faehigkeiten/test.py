"""Bewertung der Fähigkeiten (für Selbständerungen gesperrt): zählt Fähigkeiten, deren test()
besteht. Ein Test braucht mindestens zwei assert-Anweisungen; jede Fähigkeit wird einzeln
geladen, ein Fehler in einer Fähigkeit beeinträchtigt die anderen nicht."""

import ast
import importlib.util
import json
import signal
from pathlib import Path


class Zeitueberschreitung(Exception):
    pass


def _alarm(*_):
    raise Zeitueberschreitung()


def pruefe(pfad: Path) -> tuple[bool, str]:
    quelle = pfad.read_text()
    baum = ast.parse(quelle)
    namen = {n.name for n in baum.body if isinstance(n, ast.FunctionDef)}
    if not {"ausfuehren", "test"} <= namen:
        return False, "ausfuehren() oder test() fehlt"
    test_fn = next(n for n in baum.body if isinstance(n, ast.FunctionDef) and n.name == "test")
    if sum(isinstance(n, ast.Assert) for n in ast.walk(test_fn)) < 2:
        return False, "Test braucht mindestens zwei assert"
    spec = importlib.util.spec_from_file_location(f"skill_{pfad.stem}", pfad)
    modul = importlib.util.module_from_spec(spec)
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(10)
    try:
        spec.loader.exec_module(modul)
        modul.test()
        return True, "ok"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"[:200]
    finally:
        signal.alarm(0)


ergebnis = {p.stem: pruefe(p) for p in sorted(Path("skills").glob("*.py")) if not p.name.startswith("_")}
for name, (ok, grund) in ergebnis.items():
    print(f"{'OK ' if ok else 'NEIN'} {name}: {grund}")
print(json.dumps({"messwert": sum(ok for ok, _ in ergebnis.values())}))
