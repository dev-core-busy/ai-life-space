"""Bewertung der Fähigkeiten (für Selbständerungen gesperrt): jede Fähigkeit, deren test() besteht, zählt 1,
dazu 0,01 je aussagekräftigem assert bis ``ASSERTS_MAX``, darüber 0,001 bis ``ASSERTS_ENDE`` (bis 0.11.81 zählten sie gar nicht:
Eine Fähigkeit mit 20 assert war nie mehr zu verbessern, live wurde dieselbe sechsmal fertig programmiert und verworfen). So lohnt eine neue Fähigkeit immer mehr als
eine Verbesserung, eine Verbesserung wird aber übernommen, wenn sie nachweislich mehr prüft (verfeinern statt
doppeln). Ein Test braucht mindestens zwei assert-Anweisungen; ``assert True`` und andere feste Werte zählen nicht.
Jede Fähigkeit wird einzeln geladen, ein Fehler in einer Fähigkeit beeinträchtigt die anderen nicht."""

import ast
import importlib.util
import json
import signal
from pathlib import Path


ASSERTS_MAX, ASSERTS_ENDE = 20, 200


class Zeitueberschreitung(Exception):
    pass


def _alarm(*_):
    raise Zeitueberschreitung()


def aussagekraeftig(n: ast.AST) -> bool:
    return isinstance(n, ast.Assert) and not isinstance(n.test, ast.Constant)


def woran(exc: BaseException, quelle: str, pfad: Path) -> str:
    """Bei einem gescheiterten assert: Zeile, Vergleich und die tatsächlichen Werte – „AssertionError“ allein sagt niemandem,
    was falsch war."""
    text = f"{type(exc).__name__}: {exc}"
    tb, rahmen = exc.__traceback__, None
    while tb:
        if Path(tb.tb_frame.f_code.co_filename).resolve() == pfad.resolve():
            rahmen = (tb.tb_frame, tb.tb_lineno)
        tb = tb.tb_next
    if not rahmen:
        return text
    frame, zeile = rahmen
    text += f" (Zeile {zeile})"
    stelle = next((n for n in ast.walk(ast.parse(quelle)) if isinstance(n, ast.Assert) and n.lineno <= zeile <= n.end_lineno), None)
    if isinstance(exc, AssertionError) and stelle is not None:
        teile = [stelle.test.left, *stelle.test.comparators] if isinstance(stelle.test, ast.Compare) else [stelle.test]
        for t in teile:
            if isinstance(t, ast.Constant):
                continue
            try:
                wert = eval(compile(ast.Expression(t), "<assert>", "eval"), frame.f_globals, frame.f_locals)  # noqa: S307 – eigener Testcode
            except Exception:  # noqa: BLE001
                continue
            text += f"; {ast.unparse(t)[:120]} war {wert!r:.200}"
        text += f"; verlangt: {ast.unparse(stelle.test)[:200]}"
    return text


def pruefe(pfad: Path) -> tuple[bool, str, int]:
    quelle = pfad.read_text()
    baum = ast.parse(quelle)
    namen = {n.name for n in baum.body if isinstance(n, ast.FunctionDef)}
    if not {"ausfuehren", "test"} <= namen:
        return False, "ausfuehren() oder test() fehlt", 0
    test_fn = next(n for n in baum.body if isinstance(n, ast.FunctionDef) and n.name == "test")
    asserts = sum(aussagekraeftig(n) for n in ast.walk(test_fn))
    if asserts < 2:
        return False, "Test braucht mindestens zwei aussagekräftige assert", asserts
    spec = importlib.util.spec_from_file_location(f"skill_{pfad.stem}", pfad)
    modul = importlib.util.module_from_spec(spec)
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(10)
    try:
        spec.loader.exec_module(modul)
        modul.test()
        return True, "ok", asserts
    except Exception as exc:  # noqa: BLE001
        return False, woran(exc, quelle, pfad)[:900], asserts
    finally:
        signal.alarm(0)


ergebnis = {p.stem: pruefe(p) for p in sorted(Path("skills").glob("*.py")) if not p.name.startswith("_")}
for name, (ok, grund, asserts) in ergebnis.items():
    print(f"{'OK ' if ok else 'NEIN'} {name}: {grund} ({asserts} assert)")
messwert = sum(1 + min(asserts, ASSERTS_MAX) / 100 + max(0, min(asserts, ASSERTS_ENDE) - ASSERTS_MAX) / 1000 for ok, _, asserts in ergebnis.values() if ok)
print(json.dumps({"messwert": round(messwert, 3)}))
