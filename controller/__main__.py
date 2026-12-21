"""Kommandozeile:  python -m controller <befehl>

  serve [--ohne-web]    Controller samt Weboberfläche starten (Vordergrund)
  status                Zustand des Controllers
  list                  Skripte in life-space/
  manifest NAME         Manifest eines Skripts
  start NAME            Skript in der Sandbox starten
  stop NAME             Skript sofort beenden (SIGKILL)
  logs NAME [-n N]      Ausgabe eines Skripts
  llm-test [PROMPT]     Testanfrage an das LLM
  pip-install SPEC      Paket in die Sandbox-venv installieren
  pip-list              Installierte Pakete
  git-status            Offene Änderungen in life-space/
  commit -m TEXT [--ohne-gedaechtnis]   Stand von life-space/ samt Lernstand committen (nur manuell)
  git-log [-n N]        Historie
  diff [COMMIT]         Offene Änderungen bzw. Änderungen eines Commits
  rollback COMMIT [--verwerfen] [--gedaechtnis]   life-space/ (und auf Wunsch den Lernstand)
                        auf einen Commit zurücksetzen
  mount-status | mount | umount   Netzlaufwerk
  optimierungen [NAME]  Historie der Selbstoptimierung
  zuruecknehmen ID      Angenommene Selbständerung zurücknehmen
  ereignis THEMA [JSON] Ereignis auslösen
  ereignisse [-n N]     Letzte Ereignisse
  audit [-t TABELLE]    Letzte Einträge im Audit-Log (ipc_log, llm_usage, package_log)
  sicherung [AKTION]    Sicherung auf ein anderes Gerät: status | liste | jetzt | probe |
                        wiederherstellen ID [--ziel NAME] [--ohne-konfiguration]
  passwort              Passwort der Weboberfläche setzen (fragt verdeckt; beendet alle Sitzungen)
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
    sub.add_parser("serve").add_argument("--ohne-web", action="store_true")
    sub.add_parser("status")
    sub.add_parser("list")
    for name in ("start", "stop", "manifest"):
        sub.add_parser(name).add_argument("name")
    sub.add_parser("llm-test").add_argument("prompt", nargs="?", default="")
    sub.add_parser("git-status")
    cm = sub.add_parser("commit")
    cm.add_argument("-m", "--nachricht", required=True)
    cm.add_argument("--ohne-gedaechtnis", action="store_true", help="Lernstand nicht mitsichern")
    gl = sub.add_parser("git-log")
    gl.add_argument("-n", type=int, default=20)
    sub.add_parser("diff").add_argument("commit", nargs="?", default="")
    rb = sub.add_parser("rollback")
    rb.add_argument("commit")
    rb.add_argument("--verwerfen", action="store_true")
    rb.add_argument("--gedaechtnis", action="store_true", help="auch den Lernstand zurücksetzen")
    for name in ("mount-status", "mount", "umount"):
        sub.add_parser(name)
    sub.add_parser("optimierungen").add_argument("name", nargs="?", default="")
    sub.add_parser("zuruecknehmen").add_argument("id", type=int)
    ev = sub.add_parser("ereignis")
    ev.add_argument("thema")
    ev.add_argument("daten", nargs="?", default="null")
    evs = sub.add_parser("ereignisse")
    evs.add_argument("-n", type=int, default=20)
    lg = sub.add_parser("logs")
    lg.add_argument("name")
    lg.add_argument("-n", type=int, default=100)
    sub.add_parser("pip-install").add_argument("spec")
    sub.add_parser("pip-list")
    au = sub.add_parser("audit")
    au.add_argument("-t", "--table", default="ipc_log")
    au.add_argument("-n", type=int, default=20)
    si = sub.add_parser("sicherung")
    si.add_argument("aktion", nargs="?", default="status", choices=("status", "liste", "jetzt", "probe", "wiederherstellen"))
    si.add_argument("id", nargs="?", default="")
    si.add_argument("--ziel", default="", help="Partner, bei dem die Sicherung liegt (sonst der eingestellte)")
    si.add_argument("--ohne-konfiguration", action="store_true", help="Einstellungen und Anmeldung behalten")
    pw = sub.add_parser("passwort")
    pw.add_argument("--gast", action="store_true", help="Passwort des Gastes (nur ansehen) statt des Admins")
    pw.add_argument("--gast-entfernen", action="store_true", help="Gast-Zugang abschalten")
    args = p.parse_args(argv)

    cfg = config_mod.load(args.config)

    if args.cmd == "serve":
        from .app import Controller
        from .sicherung import anwenden

        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
        if anwenden(cfg):                      # eine zurückgeholte Sicherung, bevor eine Datenbank offen ist
            cfg = config_mod.load(args.config)
        sys.exit(asyncio.run(Controller(cfg, web=not args.ohne_web).run_forever()) or 0)

    if args.cmd == "logs":
        print(_admin_call(cfg, "script.logs", {"name": args.name, "lines": args.n})["log"])
        return
    if args.cmd == "sicherung":
        if args.aktion == "wiederherstellen":
            if not args.id:
                sys.exit("Welche? Die Kennungen zeigt: alsctl sicherung liste")
            print(f"Gedächtnis, Dialog, Skripte{'' if args.ohne_konfiguration else ', Einstellungen'} werden durch die Sicherung "
                  f"{args.id} ersetzt.\nDer bisherige Stand bleibt 30 Tage in data/sicherung/vorher-*.")
            if input("Wiederherstellen? (ja/nein) ").strip().lower() != "ja":
                sys.exit("Nichts geändert.")
        methode, werte = {"status": ("sicherung.status", {}), "liste": ("sicherung.liste", {"ziel": args.ziel}),
                          "jetzt": ("sicherung.starten", {"was": "sichern"}), "probe": ("sicherung.starten", {"was": "proben"}),
                          "wiederherstellen": ("sicherung.wiederherstellen", {
                              "id": args.id, "ziel": args.ziel, "konfiguration": not args.ohne_konfiguration})}[args.aktion]
        print(json.dumps(_admin_call(cfg, methode, werte), indent=2, ensure_ascii=False))
        return
    if args.cmd == "passwort":
        import getpass

        if args.gast_entfernen:
            _admin_call(cfg, "anmeldung.gast_entfernen", {})
            print("Gast-Zugang entfernt.")
            return
        wer = "des Gastes (nur ansehen)" if args.gast else "für die Weboberfläche"
        neu = getpass.getpass(f"Neues Passwort {wer}: ")
        if neu != getpass.getpass("Wiederholen: "):
            sys.exit("Die Eingaben stimmen nicht überein")
        if args.gast:
            _admin_call(cfg, "anmeldung.gast_setzen", {"passwort": neu})
            print("Gast-Passwort gesetzt – Benutzername „gast“, bisherige Gast-Sitzungen sind beendet.")
            return
        _admin_call(cfg, "anmeldung.passwort_setzen", {"passwort": neu})
        print("Passwort gesetzt – alle bisherigen Sitzungen sind beendet.")
        return
    if args.cmd == "diff":
        print(_admin_call(cfg, "git.diff", {"commit": args.commit})["diff"])
        return
    calls = {
        "status": ("controller.status", {}),
        "list": ("script.list", {}),
        "start": ("script.start", {"name": getattr(args, "name", None)}),
        "stop": ("script.stop", {"name": getattr(args, "name", None)}),
        "pip-install": ("packages.install", {"spec": getattr(args, "spec", None)}),
        "pip-list": ("packages.list", {}),
        "manifest": ("script.manifest", {"name": getattr(args, "name", None)}),
        "llm-test": ("llm.test", {"prompt": getattr(args, "prompt", "")}),
        "git-status": ("git.status", {}),
        "commit": ("git.commit", {"nachricht": getattr(args, "nachricht", ""),
                                  "gedaechtnis": not getattr(args, "ohne_gedaechtnis", False)}),
        "git-log": ("git.log", {"limit": getattr(args, "n", 20)}),
        "rollback": ("git.rollback", {"commit": getattr(args, "commit", ""),
                                      "verwerfen": getattr(args, "verwerfen", False),
                                      "gedaechtnis": getattr(args, "gedaechtnis", False)}),
        "optimierungen": ("optimierung.list", {"skript": getattr(args, "name", "")}),
        "zuruecknehmen": ("optimierung.zuruecknehmen", {"id": getattr(args, "id", 0)}),
        "ereignis": ("events.publish", {"topic": getattr(args, "thema", ""),
                                        "data": json.loads(getattr(args, "daten", "null") or "null")}),
        "ereignisse": ("events.recent", {"limit": getattr(args, "n", 20)}),
        "mount-status": ("mount.status", {}),
        "mount": ("mount.mount", {}),
        "umount": ("mount.umount", {}),
        "audit": ("audit.tail", {"table": getattr(args, "table", None), "limit": getattr(args, "n", 20)}),
    }
    method, params = calls[args.cmd]
    print(json.dumps(_admin_call(cfg, method, params), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
