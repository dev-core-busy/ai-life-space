"""Kommandozeile:  python -m controller <befehl>

  serve                 Controller starten (Vordergrund)
  status                Zustand des Controllers
  list                  Skripte in life-space/
  start NAME            Skript in der Sandbox starten
  stop NAME             Skript sofort beenden (SIGKILL)
  logs NAME [-n N]      Ausgabe eines Skripts
  pip-install SPEC      Paket in die Sandbox-venv installieren
  pip-list              Installierte Pakete
  audit [-t TABELLE]    Letzte Einträge im Audit-Log (ipc_log, llm_usage, package_log)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from . import config as config_mod


def _admin_call(cfg, method, params=None):
    from lifespace.client import Client, LifespaceError

    try:
        client = Client(str(cfg.admin_socket))
    except OSError:
        sys.exit(f"Controller nicht erreichbar ({cfg.admin_socket}). Läuft er? -> scripts/start.sh")
    try:
        return client.call(method, params or {}, timeout=900)
    except LifespaceError as exc:
        sys.exit(f"Fehler: {exc.message}")
    finally:
        client.close()


def main(argv=None):
    p = argparse.ArgumentParser(prog="alsctl", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", type=Path, help="Pfad zu controller.toml")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("status")
    sub.add_parser("list")
    for name in ("start", "stop"):
        sub.add_parser(name).add_argument("name")
    lg = sub.add_parser("logs")
    lg.add_argument("name")
    lg.add_argument("-n", type=int, default=100)
    sub.add_parser("pip-install").add_argument("spec")
    sub.add_parser("pip-list")
    au = sub.add_parser("audit")
    au.add_argument("-t", "--table", default="ipc_log")
    au.add_argument("-n", type=int, default=20)
    args = p.parse_args(argv)

    cfg = config_mod.load(args.config)

    if args.cmd == "serve":
        from .app import Controller

        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        asyncio.run(Controller(cfg).run_forever())
        return

    if args.cmd == "logs":
        print(_admin_call(cfg, "script.logs", {"name": args.name, "lines": args.n})["log"])
        return
    calls = {
        "status": ("controller.status", {}),
        "list": ("script.list", {}),
        "start": ("script.start", {"name": getattr(args, "name", None)}),
        "stop": ("script.stop", {"name": getattr(args, "name", None)}),
        "pip-install": ("packages.install", {"spec": getattr(args, "spec", None)}),
        "pip-list": ("packages.list", {}),
        "audit": ("audit.tail", {"table": getattr(args, "table", None), "limit": getattr(args, "n", 20)}),
    }
    method, params = calls[args.cmd]
    print(json.dumps(_admin_call(cfg, method, params), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
