"""Controller: verbindet Sandbox, IPC, LLM, Pakete, Git, Netzlaufwerk, Audit und Weboberfläche."""

from __future__ import annotations

import asyncio
from collections import deque
import base64
import json
import time
import logging
import os
import shutil
import signal
import sqlite3
import stat
from datetime import datetime
from zoneinfo import ZoneInfo

from lifespace import kognition, protocol

from . import HOME, ROOT, __version__, netz, settings, zeitzone
from .abgleich import GELOESCHT, GESICHT, Abgleich
from .anmeldung import Anmeldung
from .approvals import ApprovalManager
from .auslastung import Auslastung
from .audit import Audit
from .config import Config
from .cron import naechster as naechster_lauf
from .einbettung import Einbettung
from .cron import parse as parse_cron
from .events import EventBus, EventError, matches as topic_matches
from .gitstore import GitError, LifeSpaceGit
from .lebenszyklus import Lebenszyklus, LebenszyklusFehler, zurueckholen
from .lernstand import Lernstaende, LernstandError
from .hardware import (AENDERUNG_SCHWELLE, HardwareError, HardwareHub, bild_aenderung, ohne_weckwort, pcm_to_wav,
                       weckwort_gefunden, weckwort_treffer)
from .internet import Blocked, InternetError, InternetProxy
from .ipc import CallContext, RpcError, RpcServer
from .llm import WARTEN_S, LLMAbgeloest, LLMError, LLMService, RateLimitExceeded
from .mount import MountError, NetworkMount
from .optimizer import Optimizer, OptimizerError
from .packages import PackageError, Packages
from .sandbox import SandboxError, SandboxManager
from .store import SHARED, SPIEGEL, Store, StoreError
from .updater import RESTART_EXIT_CODE, UpdateError, Updater
from .privat import Privatschutz
from .werkstatt import Werkstatt, WerkstattFehler
from .verbundpruefung import Verbundpruefung
from .vertretung import Vertretung, VertretungFehler
from .verbund import FAEHIGKEIT_MUSTER, CODE_MAX, Verbund, VerbundFehler, schluessel_erzeugen
from . import moeglichkeiten as moeglichkeiten_mod
from .entwicklung import BEZUG_MIN, BEZUG_QUOTE, Entwicklung, bezug
from .messung import Gespraechsmessung
from .prioritaeten import Prioritaeten, PrioritaetFehler
from .oberflaeche import Anordnung
from .erziehung import Erziehung
from .oberstufe import Oberstufe
from .schule import SchulFehler, Schule
from .sicherung import ID_MUSTER, Sicherung
from .innensicht import Innensicht
from . import vorgaben as vorgaben_mod
from .vorgaben import VorgabeFehler, Vorgaben, geschuetzt as vorgabe_geschuetzt
from . import uebersicht
from .vision import VisionFehler

log = logging.getLogger("controller")
MOUNT_CHECK_INTERVAL = 5.0
PROBE_WARTEN_S = 60.0
# Beim Beenden: so lange dürfen offene Anfragen/Live-Verbindungen bzw. abgebrochene Hintergrundaufgaben noch zu Ende kommen,
# bevor die Datenbanken schließen. Was dann noch läuft, wird abgebrochen bzw. gemeldet.
WEB_ENDE_S = 10.0
AUFGABEN_ENDE_S = 10.0
# Worin die Suche der Geist-Seite ein Ziel durchsucht (nicht in Protokoll und Stand: die nennen fast alles)
ZIEL_SUCHFELDER = ("text", "auftrag", "anfrage", "kontext", "ergebnis", "kategorie", "quelle")


def _err(exc: Exception, code: int = protocol.CONTROLLER_ERROR) -> RpcError:
    return RpcError(code, str(exc))


class Controller:
    def __init__(self, cfg: Config, *, web: bool = False):
        self.cfg = cfg
        zeitzone.anwenden(zeitzone.gespeichert(cfg.data_dir))     # Logs, Stundenregeln, Tageszähler in Ortszeit
        self._stopping = False
        self._ereignisstarts: dict[str, deque] = {}
        self._wartende_ereignisse: dict[str, deque] = {}        # kamen, während das Skript noch arbeitete
        self._fuer_geist: deque[dict] = deque(maxlen=self.FUER_GEIST_MAX)    # vom Menschen, während der Geist nicht zuhörte
        self._llm_laufend: dict[tuple, asyncio.Future] = {}   # (Verbindung, Anfrage) → laufender LLM-Aufruf eines Skripts
        self._llm_abgebrochen: set[tuple] = set()
        self.live_wecker: set[asyncio.Event] = set()          # offene Oberflächen (web.py, /api/live)
        self.dialog_nr = 0                       # zählt jede Änderung am Gespräch
        self._vision_stand: dict[str, bytes] = {}  # Skript → Graustufenbild der letzten Analyse (_hw_vision)
        self._dialog_stand = 0.0                 # Zeit der letzten gespeicherten Nachricht
        self._teil: dict | None = None           # Antwort, die gerade entsteht
        self._stimmtest: dict | None = None
        self._gespraech: dict | None = None      # Anzeige: gehört bzw. der Geist denkt gerade darüber nach
        self.audit = Audit(cfg.db_path)
        self.llm = LLMService(cfg.llm, cfg.llm_fallback)
        self.packages = Packages(cfg.venv_dir)
        self.mount = NetworkMount(cfg.netzlaufwerk, cfg.life_space_dir, cfg.data_dir)
        self.pause_datei = cfg.data_dir / "pause.json"
        self.pause = self._lade_pause()
        self.sandbox = SandboxManager(cfg, start_guard=self._start_block)
        self.auslastung = Auslastung(self._skript_wurzeln, lambda: self.llm.nutzung,
                                     pfade=lambda: {"Daten": self.cfg.data_dir, "life-space": self.cfg.life_space_dir})
        self.git = LifeSpaceGit(cfg.git_dir, cfg.life_space_dir)
        self.store = Store(cfg.data_dir / "lifespace.sqlite")
        self.vorgaben = Vorgaben(self.store)
        self.prioritaeten = Prioritaeten(self.store, cfg.data_dir)
        self.lernstaende = Lernstaende(self.store, cfg.data_dir / "lernstaende")
        self.approvals = ApprovalManager(cfg.freigabe, publish=lambda t, d: self.events.publish(t, d, von="controller"))
        self.internet = InternetProxy(cfg.internet, cfg.data_dir, self.llm, self.approvals)
        self.hardware = HardwareHub(cfg.hardware, cfg.data_dir,
                                    publish=lambda t, d: self.events.publish(t, d, von="controller"))
        self.messung = Gespraechsmessung(self.store)
        self.hardware.messen = self.messung.notieren
        self.einbettung = Einbettung(self.store, self.hardware.modelle,
                                     aktiv=lambda: self.cfg.geist.semantische_suche and not self.pause)
        self.usage: dict[str, dict[str, float]] = {}   # Skript -> Schnittstelle -> letzte Nutzung
        self.updater = Updater(cfg.aktualisierung, HOME, ROOT,
                               publish=lambda t, d: self.events.publish(t, d, von="controller"))
        self.updater.ist_pausiert = lambda: bool(self.pause)
        self.exit_code = 0
        self.events = EventBus(on_publish=self._on_event)
        self.optimizer = Optimizer(self.sandbox, self.store, cfg.data_dir,
                                   publish=lambda t, d: self.events.publish(t, d, von="controller"),
                                   approvals=self.approvals)
        self.lebenszyklus = Lebenszyklus(cfg, self.store, self.sandbox, self.optimizer,
                                         lambda t, d: self.events.publish(t, d, von="controller"))
        self.entwicklung = Entwicklung(self.store, lambda t, d: self.events.publish(t, d, von="controller"),
                                       llm_bereit=lambda: bool(self.llm.cfg.aktiv), ist_pausiert=lambda: bool(self.pause),
                                       oberstufe_stand=lambda: self.oberstufe.stand(),
                                       vertretung_treu=lambda: bool(self.vertretung.treue()["verlaesslich"]))
        self.erziehung = Erziehung(self.store, lambda t, d: self.events.publish(t, d, von="controller"), self.llm,
                                   aktiv=lambda: bool(self.cfg.geist.erzieher),
                                   sitzungen_pro_tag=lambda: self.cfg.geist.erzieher_sitzungen_pro_tag,
                                   wechsel=lambda: self.cfg.geist.erzieher_wechsel,
                                   mensch_da=lambda: self.approvals.anwesend(), ist_pausiert=lambda: bool(self.pause),
                                   erinnerungen=self.entwicklung.fragen_waehlen,
                                   lernauftraege=lambda: self.schule.auftraege(nur_aktiv=True),
                                   belegt=lambda: bool(self.schule.laeuft or self.vertretung.laeuft))
        self.schule = Schule(self.store, lambda t, d: self.events.publish(t, d, von="controller"), self.llm,
                             mensch_da=lambda: self.approvals.anwesend(), ist_pausiert=lambda: bool(self.pause),
                             belegt=lambda: bool(self.erziehung.laeuft or self.vertretung.laeuft), budget_frei=self.erziehung.budget_frei)
        self.vertretung = Vertretung(self.store, lambda t, d: self.events.publish(t, d, von="controller"), self.llm, cfg.data_dir,
                                     aktiv=lambda: bool(self.cfg.geist.vertretung), sitzungen_pro_tag=lambda: self.cfg.geist.vertretung_pro_tag,
                                     mensch_da=lambda: self.approvals.anwesend(), ist_pausiert=lambda: bool(self.pause),
                                     vorgaben=lambda: self.vorgaben.liste(), budget_frei=self.erziehung.budget_frei,
                                     belegt=lambda: bool(self.erziehung.laeuft or self.schule.laeuft or self.verbundpruefung.laeuft))
        self.oberstufe = Oberstufe(self.store, lambda t, d: self.events.publish(t, d, von="controller"), self.schule,
                                   fetch=lambda url: self.internet.fetch("schule", url),
                                   abgerufen=lambda s, url, seit: self.internet.abgerufen(s, url, seit),
                                   automatisch=lambda: bool(self.cfg.geist.erzieher))
        self.innensicht = Innensicht(self.store, self.hardware.modelle, cfg.data_dir,
                                     aktiv=lambda: bool(self.cfg.geist.innensicht), ist_pausiert=lambda: bool(self.pause),
                                     publish=lambda t, d: self.events.publish(t, d, von="controller"),
                                     mensch_da=lambda: self.approvals.anwesend() or self.hardware.browser.gespraech)
        self.sandbox.on_start = self._on_script_start
        self.sandbox.on_exit = self._on_script_exit
        self.werkstatt = Werkstatt(self.sandbox, cfg.data_dir, self._mem_get)
        self.ipc = RpcServer(
            cfg.ipc_socket, self.werkstatt.huelle(self._script_methods()), mode=0o660,
            identify=self.sandbox.identify, allow_unidentified=cfg.allow_unidentified,
            audit=self._audit_ipc, on_disconnect=self.events.unsubscribe,
        )
        self.admin_methods = self._admin_methods()
        self.admin = RpcServer(cfg.admin_socket, self.admin_methods, mode=0o600,
                               audit=lambda *a: self.audit.ipc("admin", *a[1:]))
        self.anmeldung = Anmeldung(cfg.data_dir)
        self.anordnung = Anordnung(cfg.data_dir)
        self.abgleich = Abgleich(self.store, self._faehigkeiten_mit_code, self.messung.notieren, self.hardware.sprecher.eigenes,
                                 anordnung=self.anordnung)
        self.internet.privat = Privatschutz(self._bekannte_menschen, lambda: settings.geheime_werte(self.cfg),
                                            lambda: (self.store.mem_stand(("person:", "gesicht:")), self.cfg.name, tuple(self.cfg.verbund.partner)))
        self.verbund = Verbund(cfg, self.store, lambda t, d: self.events.publish(t, d, von="controller"),
                               wissen=self._verbund_wissen, ist_pausiert=lambda: bool(self.pause), version=__version__,
                               abgleich=self.abgleich, nach_abgleich=self._nach_abgleich,
                               sicherung=lambda partner, daten: self.sicherung.lager.bearbeiten(partner, daten))
        self.sicherung = Sicherung(cfg, lambda an, methode, daten: self.verbund.anfrage(an, methode, daten), version=__version__,
                                   git_sperre=self.git._lock, ist_pausiert=lambda: bool(self.pause), jetzt=self.ortszeit,
                                   neustart=self.updater.restart_requested.set)
        self.verbundpruefung = Verbundpruefung(
            self.store, self.abgleich, self.internet.privat, lambda t, d: self.events.publish(t, d, von="controller"), self.llm,
            grund_dagegen=self._keine_verbundpruefung, gesperrt=self.internet.persoenlich_gesperrt)
        self.web_enabled = web
        self._web_server = None
        self._web_task: asyncio.Task | None = None
        self._tasks: list[asyncio.Task] = []
        self._vorlesen: asyncio.Queue[str] = asyncio.Queue(maxsize=self.VORLESEN_MAX)
        self._stop = asyncio.Event()

    # -- Lebenszyklus -------------------------------------------------------
    async def start(self):
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.ipc_dir.mkdir(parents=True, exist_ok=True)
        if self.mount.enabled and not self.mount.is_mounted():
            try:
                await self.mount.mount()
                log.info("Netzlaufwerk eingehängt: %s", self.cfg.netzlaufwerk.quelle)
            except MountError as exc:
                log.error("Netzlaufwerk konnte nicht eingehängt werden: %s – Skripte bleiben gesperrt", exc)
        if self.mount.start_block_reason() is None:
            self.sandbox.prepare_permissions()
            if self.cfg.sandbox.benutzer:
                await asyncio.to_thread(self.sandbox.waisen_beenden)
            self.sandbox.init_life_space()
            await self.git.init()
        await self.packages.ensure_venv()
        await self.ipc.start()
        await self.admin.start()
        if self.mount.enabled:
            self._tasks.append(asyncio.create_task(self._watch_mount(), name="mount-watch"))
        self._tasks.append(asyncio.create_task(self._scheduler(), name="zeitplan"))
        self._tasks.append(asyncio.create_task(self._vorlesen_schleife(), name="vorlesen"))
        self._tasks.append(asyncio.create_task(self.lernstaende_aufraeumen(), name="lernstaende-aufraeumen"))
        try:
            if n := self.store.ep_zusammenlegen(SHARED):
                log.info("Gedächtnis: %d gleichlautende Erinnerungen zusammengelegt, die älteren sind im Archiv", n)
        except Exception:  # noqa: BLE001 – Aufräumen darf den Start nie verhindern
            log.exception("Gleichlautende Erinnerungen zusammenlegen")
        try:
            if n := self.store.dialog_ansagen_entfernen():
                log.info("Dialog: %d Lautsprecher-Ansagen entfernt (gehören nicht ins Gespräch)", n)
        except Exception:  # noqa: BLE001
            log.exception("Ansagen aus dem Dialog entfernen")
        self._tasks.append(asyncio.create_task(self.updater.loop(), name="aktualisierung"))
        self._tasks.append(asyncio.create_task(self._dauerbetrieb(), name="dauerbetrieb"))
        self._tasks.append(asyncio.create_task(self._messreihen(), name="messreihen"))
        self._tasks.append(asyncio.create_task(self.auslastung.schleife(), name="auslastung"))
        self._tasks.append(asyncio.create_task(self._vorgaben_pruefen(), name="vorgaben-pruefen"))
        self._tasks.append(asyncio.create_task(self._selbstkenntnis(), name="selbstkenntnis"))
        self._tasks.append(asyncio.create_task(self.entwicklung.schleife(), name="entwicklung"))
        self._tasks.append(asyncio.create_task(self.innensicht.schleife(), name="innensicht"))
        self._tasks.append(asyncio.create_task(self.erziehung.schleife(), name="erziehung"))
        self._tasks.append(asyncio.create_task(self.schule.schleife(), name="schule"))
        self._tasks.append(asyncio.create_task(self.vertretung.schleife(), name="vertretung"))
        self._tasks.append(asyncio.create_task(self.oberstufe.schleife(), name="oberstufe"))
        self._tasks.append(asyncio.create_task(self.einbettung.schleife(), name="einbettung"))
        self._tasks.append(asyncio.create_task(self._nach_abgleich(), name="stimme-vom-verbund"))      # aus der Kopie, auch ohne Partner
        self._tasks.append(asyncio.create_task(self.verbund.pruefschleife(), name="verbund"))
        self._tasks.append(asyncio.create_task(self.verbundpruefung.schleife(), name="verbundpruefung"))
        self._tasks.append(asyncio.create_task(self.sicherung.schleife(), name="sicherung"))
        self._tasks.append(asyncio.create_task(self.lebenszyklus.schleife(), name="lebenszyklus"))
        self.internet.load_lists()
        if not self.pause:
            await self.hardware.start()
        self._tasks.append(asyncio.create_task(self.internet.update_loop(), name="blocklisten"))
        if self.web_enabled:
            await self._start_web()
        started = [] if self.pause else await self.sandbox.autostart()
        log.info("Controller %s läuft. IPC: %s  Admin: %s%s", __version__, self.cfg.ipc_socket,
                 self.cfg.admin_socket, f"  Autostart: {', '.join(started)}" if started else "")

    async def stop(self):
        """Geordnet beenden: erst alles, was noch liest oder schreibt (Weboberfläche samt ``WS /api/live``, Hintergrundaufgaben),
        dann Skripte, Geräte und Sockets, zuletzt die Datenbanken. Vorher schloss ``store.close`` die Datenbank, während eine
        offene Live-Verbindung noch den Status las („Cannot operate on a closed database“ im Log)."""
        self._stopping = True                    # keine neuen Starts mehr (Auslöser, Zeitplan, Wiederbelebung)
        self.approvals.cancel_all()              # wartende Anfragen (auch aus der Oberfläche) kommen sofort zurück
        await self._web_beenden()
        await self._aufgaben_beenden()
        await self.sandbox.stop_all()
        await self.hardware.stop()
        await self.einbettung.stop()
        await self.innensicht.stop()
        await self.ipc.close()
        await self.admin.close()
        await self.llm.close()
        await self.sicherung.aclose()
        await self.verbund.aclose()
        self.audit.close()
        self.store.close()
        await self.internet.aclose()
        self.internet.close()

    @property
    def beendet(self) -> bool:
        """Der Controller beendet sich – Weboberfläche und Schleifen hören auf, bevor die Datenbanken schließen."""
        return self._stopping

    async def _web_beenden(self):
        """Keine neuen Verbindungen, offene Live-Verbindungen schließen (1012: der Browser verbindet sich neu), laufende Anfragen
        höchstens ``WEB_ENDE_S`` zu Ende bringen lassen – und darauf WARTEN."""
        if not self._web_server:
            return
        self._web_server.should_exit = True
        for wecker in list(self.live_wecker):    # nicht erst nach ``LIVE_INTERVAL`` merken, dass Schluss ist
            wecker.set()
        if self._web_task and not self._web_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._web_task), WEB_ENDE_S + 2)
            except (TimeoutError, asyncio.CancelledError):
                log.warning("Weboberfläche endet nicht rechtzeitig – wird abgebrochen")
                self._web_server.force_exit = True
                self._web_task.cancel()
                await asyncio.gather(self._web_task, return_exceptions=True)
            except Exception:  # noqa: BLE001 – Beenden geht weiter
                log.exception("Weboberfläche beenden")

    async def _aufgaben_beenden(self):
        """Hintergrundaufgaben abbrechen und warten, bis sie wirklich fertig sind (ihr ``finally`` schreibt oft noch)."""
        aufgaben = [t for t in self._tasks if not t.done()]
        aufgaben += [t for t in (getattr(self, "_verbundlauf", None), (getattr(self, "_stimmtest", None) or {}).get("lauf"))
                     if isinstance(t, asyncio.Task) and not t.done()]
        for t in aufgaben:
            t.cancel()
        if not aufgaben:
            return
        _, offen = await asyncio.wait(aufgaben, timeout=AUFGABEN_ENDE_S)
        if offen:
            log.warning("Hintergrundaufgaben enden nicht rechtzeitig: %s", ", ".join(sorted(t.get_name() for t in offen)))

    async def run_forever(self):
        await self.start()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self._stop.set)
        restart = asyncio.create_task(self.updater.restart_requested.wait())
        stop = asyncio.create_task(self._stop.wait())
        try:
            done, _ = await asyncio.wait({restart, stop}, return_when=asyncio.FIRST_COMPLETED)
            if restart in done:
                log.info("Geplanter Neustart (Aktualisierung oder Wiederherstellung)")
                self.exit_code = RESTART_EXIT_CODE
        finally:
            restart.cancel()
            stop.cancel()
            log.info("Controller wird beendet")
            await self.stop()
        return self.exit_code

    async def _start_web(self):
        import uvicorn

        from .web import create_app

        config = uvicorn.Config(create_app(self), host=self.cfg.web.host, port=self.cfg.web.port,
                                log_level="warning", lifespan="off", timeout_graceful_shutdown=WEB_ENDE_S)
        self._web_server = uvicorn.Server(config)
        self._web_server.install_signal_handlers = lambda: None
        self._web_task = asyncio.create_task(self._web_server.serve(), name="weboberflaeche")
        log.info("Weboberfläche: http://%s:%d/", self.cfg.web.host, self.cfg.web.port)
        if not self.anmeldung.eingerichtet:
            log.warning("Weboberfläche ohne Passwort – „admin“ legt es bei der ersten Anmeldung fest")

    async def _watch_mount(self):
        """Fehlt das Netzlaufwerk, werden laufende Skripte gestoppt."""
        while True:
            await asyncio.sleep(MOUNT_CHECK_INTERVAL)
            try:
                if self.mount.start_block_reason() and self.sandbox.any_running():
                    log.error("Netzlaufwerk fehlt – alle Skripte werden gestoppt")
                    await self.sandbox.stop_all()
            except Exception:  # noqa: BLE001 – die Überwachung darf nie enden
                log.exception("Netzlaufwerk-Überwachung")

    # -- Ereignisse, Auslöser, Zeitplan -------------------------------------
    async def _on_script_start(self, name: str):
        await self.events.publish("skript.gestartet", {"name": name}, von="controller")

    async def _on_script_exit(self, name: str, returncode: int, manuell: bool):
        if name == "geist" and self._teil:           # mitten in einer Antwort: sie kommt nicht mehr
            self._teil = None
            self._live_melden()
        await self.optimizer.on_exit(name, returncode, manuell)
        if returncode != 0 and not manuell:
            self.lebenszyklus.absturz(name)
        await self.events.publish("skript.beendet", {"name": name, "returncode": returncode,
                                                     "manuell": manuell}, von="controller")
        if manuell or returncode != 0:             # gestoppt oder abgestürzt: nichts nachholen
            self._wartende_ereignisse.pop(name, None)
        else:
            await self._wartendes_ereignis(name)

    EREIGNISSTARTS_MAX = 20            # je Skript in EREIGNISSTARTS_FENSTER_S – Schutz vor Ereignisketten
    EREIGNISSTARTS_FENSTER_S = 600

    GESPRAECH_ANZEIGE_S = {"gehoert": 15, "denkt": 180, "weckt": 60, "wartet": 300}

    def _gespraech_merken(self, event: dict):
        d = event.get("data") if isinstance(event.get("data"), dict) else {}
        text, von = str(d.get("text") or "")[:300], (event.get("von") or "").split("@")[0]
        if event["topic"] == "mikrofon.transkript" and self._an_mich_gesprochen(event) and (self._gespraechsstand() or {}).get("stand") != "denkt":
            self._gespraech = {"stand": "gehoert", "text": text, "seit": event["ts"], "gesprochen": True}
        elif event["topic"] == "dialog.denkt" and von == "geist" and d.get("an") not in kognition.INTERNE_PARTNER:
            self._gespraech = {"stand": "denkt", "text": text, "seit": event["ts"], "gesprochen": d.get("kanal") == "sprache"}
        elif event["topic"] == "dialog.antwort" and d.get("an") not in kognition.INTERNE_PARTNER and not d.get("ansage"):
            self._gespraech = None               # (eine Ansage zwischendurch ist noch nicht die Antwort)
            if not d.get("rueckmeldung"):
                self._teil = None
        else:
            return
        self._live_melden()

    VORLESEN_MAX = 20          # so viele Nachrichten warten höchstens aufs Vorlesen – mehr fallen still weg

    def _vorzulesen(self, d: dict) -> bool:
        """Nachricht im Dialog an einen Menschen, die noch niemand gesprochen hat, bei eingeschaltetem Lautsprecher:
        einreihen. Der Geist spricht seine Antworten selbst Satz für Satz (``kanal``/``vorgelesen``, ``vorlesen: false``);
        Nachträge, Ergebnisse seiner Aufträge und Fragen an ihn liest der Controller vor. Was der Geist von sich aus
        meldet (``rueckmeldung`` ohne ``auf``: Vorhaben, Entwicklungsstufen), steht nur geschrieben da."""
        text = str(d.get("text") or "").strip()
        if d.get("rueckmeldung") and not str(d.get("auf") or "").strip() and d.get("vorlesen") is not True:
            return False
        if (not text or d.get("an") in kognition.INTERNE_PARTNER or d.get("kanal") == "sprache" or d.get("vorgelesen")
                or d.get("vorlesen") is False or not self.hardware.kann_sprechen()):
            return False
        try:
            self._vorlesen.put_nowait(text[:20000])
        except asyncio.QueueFull:
            return False
        return True

    async def _vorlesen_schleife(self):
        while True:
            text = await self._vorlesen.get()
            try:
                await self.hardware.sagen(text, "dialog", prioritaet=2, warten=True)
            except HardwareError as exc:
                log.info("Vorlesen nicht möglich: %s", exc)
            except Exception:  # noqa: BLE001 – die Schleife darf nicht sterben
                log.exception("Vorlesen")

    def _gespraechsstand(self) -> dict | None:
        g = self._gespraech
        return g if g and time.time() - g["seit"] < self.GESPRAECH_ANZEIGE_S[g["stand"]] else None

    @staticmethod
    def _an_mich_gesprochen(event: dict) -> bool:
        """Transkript vom Mikrofon des Controllers (nie von einem Skript nachgemacht), das an das System gerichtet ist:
        mit Weckwort, wenn eins eingestellt ist – Radio und Fernsehen im Hintergrund zählen nicht."""
        d = event.get("data") if isinstance(event.get("data"), dict) else {}
        return event.get("von") == "controller" and (d.get("angesprochen") is True or not d.get("weckwort_noetig"))

    async def _on_event(self, event: dict):
        """Startet Skripte, deren Manifest-``ausloeser`` auf das Ereignis passt."""
        self._gespraech_merken(event)
        wecken = self._fuer_geist_merken(event)      # vor dem ersten await: sonst könnte er sich dazwischen anmelden
        d = event.get("data") if isinstance(event.get("data"), dict) else {}
        if event["topic"] == "dialog.eingabe" and event.get("von") == "admin" and not d.get("freigabe_antwort") \
                and not d.get("leinwand") and self.hardware.lautsprecher.redet():
            await self.hardware.unterbrechen()       # schreibt der Mensch dazwischen, ist das auch ein Einwurf
        # Erzieher, Schule und Vertretung haben eigene Verläufe (Tabellen erziehung, schule_pruefung) – nie im Dialog
        intern = bool({"erzieher", "schule", "vertretung"} & {d.get("von"), d.get("an")})
        intern = intern or bool(d.get("ansage"))     # Ansagen (ältere Skripte): kein Gespräch, nicht in den Dialog
        if event["topic"] == "dialog.antwort" and not intern and self._vorzulesen(d):
            d["vorgelesen"] = True                   # Lautsprecher an → jede Nachricht an den Menschen ist auch zu hören
        if event["topic"] in ("dialog.eingabe", "dialog.antwort") and not intern:
            try:
                self.store.dialog_add(event, self.cfg.data_dir / "dialog-bilder")
                self._dialog_stand = event["ts"]
                self._live_melden()
            except Exception:  # noqa: BLE001 – der Verlauf darf die Zustellung nie stören
                log.exception("Gesprächsverlauf speichern")
        if event["topic"] in ("dialog.antwort", "dialog.denkt"):     # denkt: der Geist hat angefangen
            self.entwicklung.antwort_empfangen(event)
            self.erziehung.antwort_empfangen(event)
            self.schule.antwort_empfangen(event)
            self.vertretung.antwort_empfangen(event)
            self.verbundpruefung.antwort_empfangen(event)
        if event["topic"] == "dialog.eingabe" and event.get("von") == "admin" and not d.get("freigabe_antwort"):
            self.vorgaben.nachricht_merken(str(d.get("text") or ""))     # Chat der Oberfläche bzw. alsctl
        if event["topic"] in ("person.kommt", "person.da") and (event.get("von") or "").split("@")[0] == "anwesenheit":
            self.approvals.kontakt()                     # Mensch vor der Kamera: in Reichweite
        if event["topic"] == "mikrofon.transkript" and self._an_mich_gesprochen(event):
            self.approvals.kontakt()                     # Sprache: Mensch in Reichweite, evtl. Freigabe-Antwort
            mic = self.cfg.hardware.mikrofon
            text = ohne_weckwort(str((event.get("data") or {}).get("text") or ""), mic.weckwort, mic.weckwort_aehnlichkeit)
            self.vorgaben.nachricht_merken(text)
            if await self.approvals.antwort_aus_text(text, "Sprache"):
                await self._freigabe_bestaetigt(text)
        if wecken:
            await self._geist_wecken(event)
        if self._start_block():
            return
        quelle = (event.get("von") or "").split("@")[0]
        daten = event.get("data") if isinstance(event.get("data"), dict) else {}
        intern_dialog = event["topic"].startswith("dialog.") and bool({daten.get("von"), daten.get("an")} & set(kognition.INTERNE_PARTNER))
        for name in self.sandbox.discover():
            if name == quelle:
                continue            # ein Skript startet sich nicht selbst über eigene Ereignisse
            if event["topic"].startswith("skript.") and daten.get("name") == name:
                continue            # … auch nicht über Controller-Meldungen über sich selbst (Ende → Neustart)
            st = self.sandbox.states.get(name)
            if st and st.manually_stopped:
                continue
            try:
                mf = self.sandbox.manifest(name)
            except SandboxError:
                continue
            if any(topic_matches(p, event["topic"]) for p in mf.ausloeser):
                # Übungen mit Erzieher, Schule, Prüfstand und Vertretung starteten je Nachricht bis zu sieben selbst entwickelte
                # Auswerter – gedacht waren sie für das Gespräch mit dem Menschen, und der kleine Rechner hing daran
                if intern_dialog and (self.store.herkunft().get(name) or {}).get("art") == "selbst":
                    continue
                await self._durch_ereignis(name, mf, event)

    # -- Der Mensch spricht den Geist an, und der läuft gerade nicht ---------
    GEIST = "geist"
    FUER_GEIST_MAX = 20

    def _fuer_geist_merken(self, event: dict) -> bool:
        """Wartet ein Mensch auf eine Antwort, während der Geist nicht läuft, noch hochfährt oder angehalten ist? Dann muss er
        geweckt werden; was er nicht mitbekommen hat, bekommt er, sobald er zuhört (``_ev_subscribe``)."""
        d = event.get("data") if isinstance(event.get("data"), dict) else {}
        thema, von = event["topic"], event.get("von")
        if d.get("freigabe_antwort") or d.get("nur_stopp"):
            return False
        # Ohne Weckwort zählt nur die Folgefrage bzw. der Gesprächsmodus – ein Fernseher soll den Geist nicht starten
        if not (thema == "dialog.eingabe" and von == "admin" and d.get("von") not in kognition.INTERNE_PARTNER
                or thema == "mikrofon.weckwort" and von == "controller"
                or thema == "mikrofon.transkript" and von == "controller" and d.get("folgefrage") is True):
            return False
        run = self.sandbox.runs.get(self.GEIST)
        if run and run.running and self.events.hoert(self.GEIST, thema):
            return run.paused
        if self.GEIST not in self.sandbox.discover():
            return False
        self._fuer_geist.append(event)
        return True

    async def _geist_wecken(self, event: dict | None = None):
        """Startet den Geist bzw. setzt ihn fort – auch, wenn er von Hand gestoppt wurde oder nach zu vielen Abstürzen
        pausiert: Wer ihn anspricht, will eine Antwort. Eine Pause des ganzen Systems bleibt bestehen."""
        def zeigen(stand: str, grund: str = ""):
            if event:
                d = event.get("data") if isinstance(event.get("data"), dict) else {}
                self._gespraech = {"stand": stand, "text": str(d.get("text") or "")[:300], "seit": event["ts"], "grund": grund,
                                   "gesprochen": event["topic"].startswith("mikrofon.")}
                self._live_melden()
        if grund := self._start_block():
            return zeigen("wartet", grund)
        zeigen("weckt")
        run = self.sandbox.runs.get(self.GEIST)
        try:
            if run and run.running:
                if run.paused:
                    self.sandbox.resume(self.GEIST)
            elif self.GEIST not in self.sandbox._starting:
                await self.sandbox.start(self.GEIST)
                log.info("Geist gestartet: ein Mensch spricht ihn an")
        except SandboxError as exc:
            log.warning("Geist wecken: %s", exc)
            zeigen("wartet", f"Der Geist lässt sich nicht starten: {exc}")

    def _geist_nachreichen(self, conn, pattern: str):
        """Der Geist hört wieder zu: was der Mensch inzwischen gesagt oder geschrieben hat. Gesprochenes verfällt."""
        for event in [e for e in self._fuer_geist if topic_matches(pattern, e["topic"])]:
            self._fuer_geist.remove(event)
            if event["topic"] == "dialog.eingabe" or time.time() - event["ts"] <= self.EREIGNIS_VERFALL_S:
                self.events.zustellen(conn, event)

    EREIGNISSE_WARTEND = 5             # so viele merkt sich der Controller je Skript, solange es noch am vorigen arbeitet
    EREIGNIS_VERFALL_S = 120

    async def _durch_ereignis(self, name: str, mf, event: dict):
        run = self.sandbox.runs.get(name)
        if run and run.running:
            # Nur selbst entwickelte, reine Ereignis-Skripte: Dauerläufer hören selbst zu, und beim Werksstand
            # (neugier, reflexion) ist das Auslassen gewollt – jede Anregung nachzuholen kostete nur Tokens.
            if not mf.autostart and (self.store.herkunft().get(name) or {}).get("art") == "selbst":
                self._wartende_ereignisse.setdefault(name, deque(maxlen=self.EREIGNISSE_WARTEND)).append(event)
            return
        starts = self._ereignisstarts.setdefault(name, deque())
        while starts and time.time() - starts[0] > self.EREIGNISSTARTS_FENSTER_S:
            starts.popleft()
        if len(starts) >= self.EREIGNISSTARTS_MAX:
            log.warning("Auslöser %s für %s: mehr als %d Starts in %d s – ausgelassen", event["topic"], name,
                        self.EREIGNISSTARTS_MAX, self.EREIGNISSTARTS_FENSTER_S)
            return
        starts.append(time.time())
        try:
            await self.sandbox.start(name, env={
                "LIFESPACE_ANLASS": "ereignis",
                "LIFESPACE_EVENT": json.dumps(event, ensure_ascii=False, default=str)})
            log.info("Skript %s durch Ereignis %s gestartet", name, event["topic"])
        except SandboxError as exc:
            log.warning("Auslöser %s für %s: %s", event["topic"], name, exc)

    async def _wartendes_ereignis(self, name: str):
        """Das Skript ist fertig: das nächste Ereignis, das während seiner Arbeit kam."""
        warten = self._wartende_ereignisse.get(name)
        while warten:
            event = warten.popleft()
            if time.time() - float(event.get("ts") or 0) > self.EREIGNIS_VERFALL_S or self._start_block():
                continue
            try:
                mf = self.sandbox.manifest(name)
            except SandboxError:
                return
            if not mf.autostart and any(topic_matches(p, event["topic"]) for p in mf.ausloeser):
                return await self._durch_ereignis(name, mf, event)

    async def _scheduler(self):
        """Startet Skripte zu den Zeiten aus ``zeitplan`` (Prüfung zu jeder vollen Minute)."""
        while True:
            now = datetime.now()
            await asyncio.sleep(60 - now.second - now.microsecond / 1e6 + 0.05)
            try:
                await self.run_schedule(datetime.now().replace(second=0, microsecond=0))
            except Exception:  # noqa: BLE001 – der Zeitplan darf nie enden
                log.exception("Zeitplan")
            if datetime.now().minute == 0:
                await self.lernstaende_aufraeumen()

    async def lernstaende_aufraeumen(self):
        """Lernstände älter als 30 Tage lokal löschen (stündlich und beim Start)."""
        try:
            if geloescht := await asyncio.to_thread(self.lernstaende.aufraeumen):
                log.info("Lernstände älter als 30 Tage gelöscht: %s", ", ".join(geloescht))
        except Exception:  # noqa: BLE001
            log.exception("Lernstände aufräumen")
        try:
            await asyncio.to_thread(self.store.spiegel_aufraeumen)
        except Exception:  # noqa: BLE001
            log.exception("Archiv der Partnerkopien aufräumen")
        try:
            if gekuerzt := await asyncio.to_thread(self.sandbox.logs_kuerzen):
                log.info("Zu große Skript-Logs gekürzt: %s", ", ".join(gekuerzt))
            for _ in range(60):                  # in kleinen Stapeln, mit Pausen: Jeder Aufruf der Skripte schreibt ins selbe Protokoll
                if not await asyncio.to_thread(self.audit.aufraeumen):
                    break
                await asyncio.sleep(0.5)
        except Exception:  # noqa: BLE001
            log.exception("Protokolle aufräumen")

    # -- Globale Pause --------------------------------------------------------
    def _lade_pause(self) -> dict | None:
        try:
            return json.loads(self.pause_datei.read_text()) or None
        except (OSError, ValueError):
            return None

    def _start_block(self) -> str | None:
        if self._stopping:
            return "Der Controller fährt herunter"
        if self.pause:
            return "Das System ist pausiert"
        return self.mount.start_block_reason()

    async def pausieren(self, grund: str = "") -> dict:
        """Hält ALLES an: laufende Skripte werden eingefroren (Zustand bleibt), nichts startet neu,
        Hardware-Dauerdienste stoppen, die automatische Aktualisierung installiert nichts.
        Bleibt über einen Neustart des Controllers hinweg bestehen."""
        if self.pause:
            return self.pause
        angehalten = []
        for name, run in self.sandbox.runs.items():
            if run.running and not run.paused:
                try:
                    self.sandbox.pause(name)
                    angehalten.append(name)
                except SandboxError:
                    pass
        for st in self.sandbox.states.values():
            if st.restart_pending and not st.restart_pending.done():
                st.restart_pending.cancel()
        await self.hardware.stop()
        self.pause = {"seit": time.time(), "grund": grund, "skripte": angehalten}
        self.pause_datei.parent.mkdir(parents=True, exist_ok=True)
        self.pause_datei.write_text(json.dumps(self.pause))
        log.warning("System pausiert (%d Skripte angehalten)", len(angehalten))
        await self.events.publish("system.pausiert", {"skripte": angehalten}, von="controller")
        return self.pause

    async def fortsetzen(self) -> dict:
        if not self.pause:
            return {"pausiert": False}
        fortgesetzt = []
        for name in self.pause.get("skripte", []):
            run = self.sandbox.runs.get(name)
            if run and run.running and run.paused:
                self.sandbox.resume(name)
                fortgesetzt.append(name)
        dauer = time.time() - self.pause.get("seit", time.time())
        self.pause = None
        self.pause_datei.unlink(missing_ok=True)
        await self.hardware.start()
        belebt = await self.sandbox.revive(pause_s=0)          # z. B. nach Neustart während der Pause
        if self._fuer_geist:
            await self._geist_wecken()                         # während der Pause geschrieben
        log.warning("System fortgesetzt nach %.0f s", dauer)
        await self.events.publish("system.fortgesetzt", {"skripte": fortgesetzt + belebt}, von="controller")
        return {"pausiert": False, "fortgesetzt": fortgesetzt, "gestartet": belebt, "dauer_s": round(dauer)}

    # -- Messreihen für das Dashboard ---------------------------------------
    MESS_INTERVALL_S = 300

    def messwerte(self) -> dict[str, float]:
        """Aktuelle Messgrößen der Indikatoren – gelesen vom Controller, nicht von Skripten gemeldet."""
        # Alle Werte stammen aus dem geteilten Gedächtnis, das jedes Skript beschreiben kann:
        # Unerwartetes (Text statt Zahl, Liste statt Objekt) wird zu „kein Wert“, nie zu einem Fehler.
        def obj(k: str) -> dict:
            v = self.store.mem_get(SHARED, k)
            return v if isinstance(v, dict) else {}

        def zahl(v) -> float | None:
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

        ind, att, vh = obj("selbst:indikatoren"), obj("selbst:aufmerksamkeit"), obj("selbst:vorhersage")
        an, ws, meta = obj("selbst:antrieb"), obj("metrik:workspace"), obj("metrik:metakognition")
        verlauf = [t for t in (att.get("verlauf") if isinstance(att.get("verlauf"), list) else []) if isinstance(t, str)]
        grundrate = (max(verlauf.count(t) for t in set(verlauf)) / len(verlauf)) if verlauf else None
        stimmung = an.get("stimmung") if isinstance(an.get("stimmung"), dict) else {}
        bc, rek = zahl(ws.get("broadcasts")), zahl(ws.get("rekurrent")) or 0.0
        werte = {
            "indikatoren_kausal": ind.get("kausal"),
            "metakognition_brier": meta.get("brier"),
            "metakognition_brier_roh": meta.get("brier_roh"),
            "aufmerksamkeit_treffer": att.get("trefferquote"),
            "aufmerksamkeit_grundrate": grundrate,
            "vorhersage_ueberraschung": vh.get("ueberraschung_mittel"),
            "rekurrenz_quote": rek / bc if bc else None,
            "stimmung_valenz": stimmung.get("valenz"),
            "stimmung_erregung": stimmung.get("erregung"),
            "llm_tokens_stunde": self.llm.verbrauch_gesamt()["hour"]["tokens"],
            "einsichten": len(self.store.mem_keys(SHARED, "einsicht:")),
            "ziele_erreicht": sum(1 for k in self.store.mem_keys(SHARED, "ziel:")
                                  if isinstance(z := self.store.mem_get(SHARED, k), dict) and z.get("status") == "erreicht"),
        }
        bedarf = an.get("bedarf") if isinstance(an.get("bedarf"), dict) else {}
        for k, v in bedarf.items():
            werte[f"bedarf_{str(k)[:30]}"] = v
        return {k: zahl(v) for k, v in werte.items()}

    async def _messreihen(self):
        while True:
            try:
                self.store.reihe_schreiben(self.messwerte())
            except Exception:  # noqa: BLE001 – Messung darf den Controller nie stören
                log.exception("Messreihe")
            await asyncio.sleep(self.MESS_INTERVALL_S)

    SELBSTKENNTNIS_S = 600
    PAKETE_S = 1800

    async def moeglichkeiten_schreiben(self) -> dict:
        """``selbst:moeglichkeiten`` aus dem eigenen Zustand (Hardware, Skripte, Pakete) – siehe moeglichkeiten.py."""
        jetzt = time.time()
        if jetzt - getattr(self, "_pakete_zeit", 0.0) > self.PAKETE_S:
            try:
                self._pakete = [str(p.get("name")) for p in await self.packages.list() if isinstance(p, dict)]
            except Exception:  # noqa: BLE001 – ohne Paketliste geht es auch
                self._pakete = getattr(self, "_pakete", [])
            self._pakete_zeit = jetzt
        innensicht = self.innensicht.status()
        inventar = moeglichkeiten_mod.erstellen(self.hardware.status(), self._scripts_view(),
                                                getattr(self, "_pakete", []), llm_sieht=self.llm.sieht(),
                                                verbund_aktiv=bool(self.cfg.verbund.aktiv), innensicht=innensicht)
        alt = self.store.mem_get(SHARED, moeglichkeiten_mod.SCHLUESSEL)
        if not isinstance(alt, dict) or {**alt, "zeit": 0} != {**inventar, "zeit": 0}:   # nur bei Änderung (Lernstand)
            await self._mem_call(self.store.mem_set, SHARED, moeglichkeiten_mod.SCHLUESSEL, inventar)
        return inventar

    async def _selbstkenntnis(self):
        """Was der Controller über den Geist weiß und für ihn festhält: Möglichkeiten (alle 10 min)."""
        while True:
            try:
                await self.moeglichkeiten_schreiben()
            except Exception:  # noqa: BLE001 – darf den Controller nie stören
                log.exception("Möglichkeiten")
            await asyncio.sleep(self.SELBSTKENNTNIS_S)

    async def _vorgaben_pruefen(self):
        """Erfüllungsstand der Vorgaben – der Controller prüft selbst, damit sich der Geist keine Noten gibt."""
        while True:
            await asyncio.sleep(self.MESS_INTERVALL_S)
            if self.pause or not self.llm.cfg.aktiv:
                continue
            try:
                await self.vorgaben.bewerten(self.llm, self._vorgaben_dialog())
            except LLMError as exc:
                log.info("Vorgaben-Prüfung: LLM nicht verfügbar (%s)", exc)
            except Exception:  # noqa: BLE001 – die Prüfung darf den Controller nie stören
                log.exception("Vorgaben-Prüfung")

    def _vorgaben_dialog(self) -> list[dict]:
        return self.store.dialog(vorgaben_mod.BEWERTUNG_NACHRICHTEN * 2 + 20)

    async def _dauerbetrieb(self):
        """Hält Dauerläufer (autostart) am Leben – auch nach ausgeschöpften Neustarts."""
        while True:
            await asyncio.sleep(300)
            try:
                if self._start_block() is None:
                    belebt = await self.sandbox.revive()
                    if belebt:
                        log.info("Wiederbelebt: %s", ", ".join(belebt))
                    if self._fuer_geist:
                        await self._geist_wecken()             # Start war gesperrt oder gescheitert
            except Exception:  # noqa: BLE001 – der Dauerbetrieb darf nie enden
                log.exception("Dauerbetrieb")

    async def run_schedule(self, when: datetime) -> list[str]:
        started = []
        if self._start_block():
            return started
        for name in self.sandbox.discover():
            try:
                mf = self.sandbox.manifest(name)
            except SandboxError:
                continue
            if not mf.zeitplan or not parse_cron(mf.zeitplan).matches(when):
                continue
            run = self.sandbox.runs.get(name)
            if run and run.running:
                continue
            try:
                await self.sandbox.start(name, env={"LIFESPACE_ANLASS": "zeitplan"})
                started.append(name)
            except SandboxError as exc:
                log.warning("Zeitplan-Start von %s: %s", name, exc)
        return started

    # -- Methoden für Skripte ----------------------------------------------
    def _script_methods(self):
        return {
            "ping": self._ping,
            "whoami": self._whoami,
            "llm.chat": self._llm_chat,
            "llm.abbrechen": self._llm_abbrechen,
            "llm.verbrauch": self._llm_usage,
            "packages.install": self._packages_install,
            "packages.list": self._packages_list,
            "memory.get": self._mem_get,
            "memory.set": self._mem_set,
            "memory.delete": self._mem_delete,
            "memory.erhoehen": self._mem_incr,
            "memory.keys": self._mem_keys,
            "memory.eintraege": self._mem_eintraege,
            "memory.search": self._mem_search,
            "events.publish": self._ev_publish,
            "events.subscribe": self._ev_subscribe,
            "events.unsubscribe": self._ev_unsubscribe,
            "process.spawn": self._proc_spawn,
            "process.entscheiden": self._proc_entscheiden,
            "process.start": self._proc_start,
            "process.list": self._proc_list,
            "self.propose_change": self._self_propose,
            "self.restart": self._self_restart,
            "self.retire": self._self_retire,
            "werkstatt.oeffnen": self._werkstatt(lambda w, ctx, p: w.oeffnen(ctx.script, p.get("dateien"), ctx.conn)),
            "werkstatt.ausfuehren": self._werkstatt(lambda w, ctx, p: w.ausfuehren(
                ctx.script, p.get("id"), p.get("befehl"), p.get("zeit_s"), p.get("dateien"))),
            "werkstatt.lesen": self._werkstatt(lambda w, ctx, p: w.lesen(ctx.script, p.get("id"), p.get("muster"))),
            "werkstatt.manifest": self._werkstatt(lambda w, ctx, p: w.manifest(ctx.script, p.get("id"))),
            "werkstatt.schliessen": self._werkstatt(lambda w, ctx, p: w.schliessen(ctx.script, p.get("id"))),
            "geist.grenzen": self._geist_grenzen,
            "geist.vorgabe_melden": self._geist_vorgabe_melden,
            "geist.aufgaben": self._geist_aufgaben,
            "geist.aufgabe_ordnen": self._geist_aufgabe_ordnen,
            "schule.abgeben": self._schule_abgeben,
            "web.fetch": self._web_fetch,
            "web.search": self._web_search,
            "kamera.foto": self._hw_foto,
            "kamera.stream": self._hw_stream,
            "mikrofon.aufnehmen": self._hw_record,
            "mikrofon.transkribieren": self._hw_record_stt,
            "stt.transkribieren": self._hw_stt,
            "lautsprecher.abspielen": self._hw_play,
            "lautsprecher.sagen": self._hw_sagen,
            "lautsprecher.ausgesprochen": self._hw_ausgesprochen,
            "dialog.teil": self._dialog_teil,
            "vision.analysieren": self._hw_vision,
            "leinwand.erstellen": self._lw_erstellen,
            "leinwand.senden": self._lw_senden,
            "leinwand.lesen": self._lw_lesen,
            "verbund.status": self._vb_status,
            "verbund.senden": self._vb_senden,
            "verbund.wissen": self._vb_wissen,
            "verbund.gemeinsam": self._vb_gemeinsam,
            "verbund.unbeantwortet": self._vb_unbeantwortet,
        }

    def _werkstatt(self, f):
        async def aufruf(ctx, params):
            try:
                return await f(self.werkstatt, ctx, params)
            except WerkstattFehler as exc:
                raise _err(exc) from exc
        return aufruf

    # Schnittstellen-Nutzung (Live-Anzeige je Skript)
    IFACES = {"llm": "LLM", "web": "Internet", "kamera": "Kamera", "mikrofon": "Mikrofon",
              "stt": "STT", "lautsprecher": "Lautsprecher", "vision": "Bildanalyse", "verbund": "Verbund"}

    def _audit_ipc(self, script, method, status, duration_ms, detail=None):
        self.audit.ipc(script, method, status, duration_ms, detail)
        self.lebenszyklus.aufruf(script, method, status)
        iface = self.IFACES.get(method.split(".", 1)[0])
        if iface and script:
            self.usage.setdefault(script.split("@")[0], {})[iface] = time.time()

    def _in_use(self, name: str, window: float = 15.0) -> list[str]:
        now = time.time()
        return sorted(i for i, t in self.usage.get(name, {}).items() if now - t <= window)

    # Hardware
    @staticmethod
    def _hw(exc: Exception) -> RpcError:
        return RpcError(protocol.CONTROLLER_ERROR, str(exc))

    def _mark(self, ctx, iface: str):
        if ctx.script:
            self.usage.setdefault(ctx.script.split("@")[0], {})[iface] = time.time()

    async def _hw_foto(self, ctx, params):
        self._mark(ctx, "Kamera")
        try:
            jpg = await self.hardware.kamera.snapshot()
        except HardwareError as exc:
            raise self._hw(exc) from exc
        return {"jpeg_base64": base64.b64encode(jpg).decode(), "ts": self.hardware.kamera.last_ts,
                "breite": self.hardware.cfg.kamera.breite, "hoehe": self.hardware.cfg.kamera.hoehe}

    async def _hw_stream(self, ctx, params):
        """Schickt ``anzahl`` Bilder als binäre Frames (Kopf: request_id, nr, ts)."""
        anzahl = max(1, min(int(params.get("anzahl") or 10), 10000))
        fps = max(0.1, min(float(params.get("fps") or 2), 30))
        try:
            self.hardware.kamera.ensure()
        except HardwareError as exc:
            raise self._hw(exc) from exc
        q = self.hardware.kamera.fan.add()
        sent, last = 0, 0.0
        try:
            while sent < anzahl and not ctx.conn.closed:
                self._mark(ctx, "Kamera")
                frame = await asyncio.wait_for(q.get(), 10)
                if time.monotonic() - last < 1 / fps:
                    continue
                last = time.monotonic()
                sent += 1
                await ctx.conn.send_binary({"request_id": ctx.request_id, "nr": sent, "ts": time.time(),
                                            "typ": "image/jpeg"}, frame)
        except asyncio.TimeoutError as exc:
            raise RpcError(protocol.CONTROLLER_ERROR, "Kamera liefert keine Bilder") from exc
        finally:
            self.hardware.kamera.fan.remove(q)
        return {"bilder": sent}

    async def _hw_record(self, ctx, params):
        self._mark(ctx, "Mikrofon")
        try:
            pcm = await self.hardware.mikrofon.record(float(params.get("sekunden") or 3))
        except HardwareError as exc:
            raise self._hw(exc) from exc
        return {"wav_base64": base64.b64encode(pcm_to_wav(pcm)).decode(), "sekunden": len(pcm) / 32000}

    async def _hw_record_stt(self, ctx, params):
        self._mark(ctx, "Mikrofon")
        self._mark(ctx, "STT")
        try:
            pcm = await self.hardware.mikrofon.record(float(params.get("sekunden") or 5))
            text = await self.hardware.stt.transcribe(pcm_to_wav(pcm), params.get("sprache"))
        except HardwareError as exc:
            raise self._hw(exc) from exc
        return {"text": text}

    async def _hw_stt(self, ctx, params):
        try:
            audio = base64.b64decode(params.get("audio_base64") or "", validate=True)
            return {"text": await self.hardware.stt.transcribe(audio, params.get("sprache"))}
        except (HardwareError, ValueError) as exc:
            raise self._hw(exc) from exc

    # Den Lautsprecher hat allein das Gespräch mit dem Menschen (Benutzer, 25.12.: drei selbst entwickelte Skripte sprachen
    # nach JEDER Antwort Analysen und Kennzahlen – auch nach jeder Beschwerde darüber). Ein Prompt hält das nicht auf.
    SPRECHER = frozenset({"geist"})

    def _stumm(self, ctx) -> dict | None:
        """Skripte außer dem Geist (auch Probeläufe) bleiben stumm: kein Fehler, damit ihr Ablauf weitergeht, aber ein
        ehrliches Ergebnis."""
        if ctx.script is None or ctx.script in self.SPRECHER:
            return None
        return {"gesprochen": False, "stumm": True, "dauer_s": 0.0,
                "grund": "Der Lautsprecher gehört dem Gespräch mit dem Menschen – Skripte sind stumm. Ergebnisse ins "
                         "Gedächtnis schreiben oder dem Geist als Ereignis melden."}

    async def _hw_play(self, ctx, params):
        if (stumm := self._stumm(ctx)):
            return stumm
        self._mark(ctx, "Lautsprecher")
        try:
            audio = base64.b64decode(params.get("audio_base64") or "", validate=True)
            return await self.hardware.lautsprecher.play(
                audio, ctx.script or "web", int(params.get("prioritaet", 5)),
                float(params.get("lautstaerke", 1.0)), bool(params.get("warten", True)))
        except (HardwareError, ValueError) as exc:
            raise self._hw(exc) from exc

    async def _a_sagen(self, ctx, params):
        return await self._hw_sagen(ctx, {**params, "dialog": False})      # Probe aus der Oberfläche

    async def _hw_sagen(self, ctx, params):
        """Text sprechen. Der Dialog ist das Gespräch zwischen Mensch und Geist: Was ein Skript von sich aus laut sagt,
        steht dort NIE (Benutzer, 22.12.), sondern geht als Ereignis ``lautsprecher.ansage`` hinaus – sobald es zu
        hören ist (Logs, Gesprächsverlauf des Geistes). ``dialog: false``: Teil einer Antwort im Dialog, kein Ereignis."""
        if (stumm := self._stumm(ctx)):
            return stumm
        self._mark(ctx, "Lautsprecher")
        text = str(params.get("text") or "").strip()
        if not text:
            raise RpcError(protocol.INVALID_PARAMS, "text fehlt")

        async def zeigen():
            await self.events.publish("lautsprecher.ansage", {"text": text[:20000]}, von=ctx.script)
        try:
            return await self.hardware.sagen(text[:20000], ctx.script or "web", int(params.get("prioritaet", 3)),
                                             bool(params.get("warten", True)),
                                             beginn=zeigen if params.get("dialog", True) else None,
                                             sitzung=str(params.get("sitzung") or "")[:64])
        except HardwareError as exc:
            raise self._hw(exc) from exc

    async def _hw_ausgesprochen(self, ctx, params):
        return await self.hardware.ausgesprochen(str(params.get("sitzung") or "")[:64])

    async def _dialog_teil(self, ctx, params):
        """Antwort, die gerade entsteht: geht sofort an offene Oberflächen, wird nicht gespeichert und läuft nicht über
        den Ereignisbus (viele Male je Sekunde). ``dialog.antwort`` ersetzt sie durch die fertige."""
        text, taetigkeit = str(params.get("text") or "")[:20000], str(params.get("taetigkeit") or "")[:200]
        self._teil = {"text": text, "taetigkeit": taetigkeit} if text or taetigkeit else None
        self._live_melden()
        return {}

    def _live_melden(self):
        self.dialog_nr += 1
        for wecker in self.live_wecker:
            wecker.set()

    def live_dialog(self) -> dict:
        """Was die Oberfläche vom Gespräch sofort wissen soll (``WS /api/live``, Nachricht „dialog“)."""
        return {"teil": self._teil, "gespraech": self._gespraechsstand(), "stand": self._dialog_stand}

    async def _hw_vision(self, ctx, params):
        """Personen und Gesichter im übergebenen Bild bzw. im aktuellen Kamerabild.

        ``nur_bei_aenderung``: Hat sich das Kamerabild seit der letzten Analyse für dieses Skript nicht verändert,
        kommt nur ``{"unveraendert": true}`` zurück – die Erkennung kostet sonst auf kleinen Rechnern einen halben Kern."""
        grau = None
        try:
            if params.get("jpeg_base64"):
                jpg, ts = base64.b64decode(str(params["jpeg_base64"]), validate=True), time.time()
            else:
                self._mark(ctx, "Kamera")
                jpg = await self.hardware.kamera.snapshot()
                ts, grau = self.hardware.kamera.last_ts, self.hardware.kamera.graubild()
                alt = self._vision_stand.get(ctx.script)
                if params.get("nur_bei_aenderung") and grau and alt and bild_aenderung(alt, grau) < AENDERUNG_SCHWELLE:
                    return {"unveraendert": True, "ts": ts}
            self._mark(ctx, "Bildanalyse")
            out = await self.hardware.vision.analysieren(jpg, bool(params.get("personen", True)),
                                                        bool(params.get("gesichter", True)))
        except (HardwareError, VisionFehler, ValueError) as exc:
            raise self._hw(exc) from exc
        if grau:                                   # Vergleichsbild: das zuletzt wirklich analysierte, nicht das vorige
            self._vision_stand[ctx.script] = grau
        if params.get("bild"):
            out["jpeg_base64"] = base64.b64encode(jpg).decode()
        return {**out, "ts": ts}

    # Internet
    async def _web_fetch(self, ctx, params):
        try:
            return await self.internet.fetch(
                ctx.script, str(params.get("url") or ""), mode=params.get("mode", "text"),
                method=params.get("method", "GET"), headers=params.get("headers"),
                data=params.get("data"), json_body=params.get("json"))
        except Blocked as exc:
            raise RpcError(protocol.CONTROLLER_ERROR, str(exc),
                           {"blockiert": True, "domain": exc.domain, "quelle": exc.quelle}) from exc
        except InternetError as exc:
            raise _err(exc) from exc

    async def _web_search(self, ctx, params):
        try:
            return await self.internet.search(ctx.script, str(params.get("query") or ""),
                                              int(params.get("anzahl") or 10))
        except InternetError as exc:
            raise _err(exc) from exc

    # Gedächtnis
    @staticmethod
    def _ns(ctx, params) -> str:
        return SHARED if params.get("geteilt") else (ctx.script or "extern")

    async def _mem_call(self, fn, *args):
        try:
            return fn(*args)
        except StoreError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _mem_get(self, ctx, params):
        return await self._mem_call(self.store.mem_get, self._ns(ctx, params), params.get("key"),
                                    params.get("default"))

    # Was der Controller selbst misst, muss stimmen: Skripte dürfen es lesen, nie schreiben (0.11.38)
    CONTROLLER_SCHLUESSEL = frozenset({"selbst:moeglichkeiten", "selbst:entwicklung", "selbst:innensicht",
                                       "selbst:erziehung"})

    def _mem_schreibschutz(self, ctx, params):
        if self._ns(ctx, params) == SHARED and vorgabe_geschuetzt(params.get("key")):
            raise RpcError(protocol.CONTROLLER_ERROR, "Vorgaben setzt nur der Mensch – im Gespräch erkannte "
                           "über geist.vorgabe_melden (kognition.vorgabe_melden)")
        if self._ns(ctx, params) == SHARED and str(params.get("key") or "").startswith(
                ("schule:", "archiv:schule:", "oberstufe:", "archiv:oberstufe:")):
            raise RpcError(protocol.CONTROLLER_ERROR, "Lernaufträge vergibt nur der Mensch, Prüfungen führt der Controller")
        if self._ns(ctx, params) == SHARED and str(params.get("key") or "").startswith(GELOESCHT):
            raise RpcError(protocol.CONTROLLER_ERROR, "Gesichter löscht nur der Mensch im ganzen Verbund")
        if self._ns(ctx, params) == SHARED and str(params.get("key") or "") in self.CONTROLLER_SCHLUESSEL:
            raise RpcError(protocol.CONTROLLER_ERROR, f"{params.get('key')} misst und schreibt nur der Controller")

    async def _mem_set(self, ctx, params):
        self._mem_schreibschutz(ctx, params)
        ns, key = self._ns(ctx, params), params.get("key")
        if ns == SHARED and isinstance(key, str) and key.startswith("gesicht:") and self.store.mem_get(
                SHARED, GELOESCHT + key.partition(":")[2]) is not None:
            return {"ok": False, "grund": "im Verbund gelöscht"}      # Das Skript hat noch den Stand von vor dem Löschen
        erinnerung = ns == SHARED and isinstance(key, str) and key.startswith("ep:")
        await self._mem_call(self.store.ep_set if erinnerung else self.store.mem_set, ns, key, params.get("value"))
        return {"ok": True}

    async def _mem_incr(self, ctx, params):
        self._mem_schreibschutz(ctx, params)
        try:
            n = int(params.get("n", 1))
            maximum = None if params.get("maximum") is None else int(params["maximum"])
        except (TypeError, ValueError) as exc:
            raise RpcError(protocol.INVALID_PARAMS, "n und maximum müssen ganze Zahlen sein") from exc
        if str(params.get("key") or "").startswith(self.EIGENE_ZIELE_PREFIX):
            maximum = self.cfg.geist.eigene_ziele_pro_tag      # Einstellung gilt, nicht der Wert des Skripts
        elif str(params.get("key") or "").startswith(self.NEUVERSUCHE_PREFIX):
            maximum = kognition.NEUVERSUCHE_PRO_TAG            # feste Grenze aus dem SDK
        return {"wert": await self._mem_call(self.store.mem_incr, self._ns(ctx, params), params.get("key"), n, maximum)}

    async def _mem_delete(self, ctx, params):
        self._mem_schreibschutz(ctx, params)
        return {"geloescht": await self._mem_call(self.store.mem_delete, self._ns(ctx, params), params.get("key"))}

    async def _mem_keys(self, ctx, params):
        return self.store.mem_keys(self._ns(ctx, params), str(params.get("prefix") or ""))

    async def _mem_eintraege(self, ctx, params):
        letzte = params.get("letzte")
        if letzte is not None and (isinstance(letzte, bool) or not isinstance(letzte, int)):
            raise RpcError(protocol.INVALID_PARAMS, "letzte muss eine ganze Zahl sein")
        return await self._mem_call(self.store.mem_eintraege, self._ns(ctx, params), str(params.get("prefix") or ""), letzte)

    async def _mem_search(self, ctx, params):
        """Stichwortsuche (BM25); mit ``semantisch`` zusätzlich nach Bedeutung (Einbettungen, ``einbettung.py``)."""
        ns, query = self._ns(ctx, params), str(params.get("query") or "")
        limit, praefix = int(params.get("limit") or 10), str(params.get("praefix") or "")
        if params.get("verbund") and ns == SHARED and praefix in ("ep:", "einsicht:") and (andere := self.abgleich.namen()):
            return await self._mem_search_verbund(query, limit, praefix, bool(params.get("semantisch")), andere)
        bm25 = await asyncio.to_thread(self.store.mem_search, ns, query, max(limit, 30), praefix)
        if params.get("semantisch"):
            gemischt = await self.einbettung.suchen(ns, query, limit, praefix, bm25)
            if gemischt is not None:
                return gemischt
        return bm25[:limit]

    async def _mem_search_verbund(self, query: str, limit: int, praefix: str, semantisch: bool, andere: dict[str, str]) -> list[dict]:
        """Eigenes und Wissen der Partner gemeinsam bewertet; Fremdes trägt ``von``. Was ich selbst auch weiß (übernommene
        Einsichten, gemeinsame Gespräche), erscheint nur einmal – als Eigenes; die laufenden Gedanken und Selbstbeobachtungen eines anderen sind hier ohne Wert."""
        bereiche, mehr = [SHARED, *andere], limit * 2 + 30
        treffer = await asyncio.to_thread(self.store.mem_search, bereiche, query, mehr, praefix)
        if semantisch and (gemischt := await self.einbettung.suchen(bereiche, query, mehr, praefix, treffer)) is not None:
            treffer = gemischt
        text = lambda t: " ".join(str(t["value"].get("text") or "").lower().split()) if isinstance(t["value"], dict) else ""   # noqa: E731
        eigene, ich, out = {text(t) for t in treffer if t["ns"] == SHARED}, self.cfg.name.lower(), []
        for t in treffer:
            ns = t.pop("ns")
            if ns != SHARED:
                w = t["value"] if isinstance(t["value"], dict) else {}
                if not kognition.fuer_gespraech(w) or text(t) in eigene or ich and ich in (str(w.get("herkunft") or "").lower(),
                                                        str(w.get("quelle") or "").lower() if w.get("typ") == "verbund" else ""):
                    continue
                t["von"] = andere[ns]
            out.append(t)
        return out[:limit]

    # Ereignisse
    WIEDERHOLT_S = 7 * 86400   # so lange steht dieselbe Frage eines Skripts nur einmal im Dialog

    def _frage_wiederholt(self, ctx, params) -> bool:
        """Stellt ein Skript (nicht der Geist) dem Menschen dieselbe Frage noch einmal? Live fragte ein selbst entwickeltes Skript jede
        Stunde „Passt das?“ – Tag und Nacht. Antworten auf eine Nachricht (``auf``) und Meldungen ohne Frage gehen weiter durch."""
        d = params.get("data")
        if params.get("topic") != "dialog.antwort" or ctx.script == self.GEIST or not isinstance(d, dict) or str(d.get("auf") or "").strip():
            return False
        text = str(d.get("text") or "")
        return ("?" in text or "ja oder nein" in text.lower()) and self.store.dialog_gesagt(ctx.script, text, time.time() - self.WIEDERHOLT_S)

    async def _ev_publish(self, ctx, params):
        if self._frage_wiederholt(ctx, params):      # zählt auch nicht als Wirkung: Der Lebenszyklus soll es bemerken
            return {"zugestellt": 0, "wiederholt": True,
                    "grund": "Diese Frage steht schon im Dialog – sie wird nicht noch einmal gestellt. Warte auf die Antwort."}
        try:
            ev = await self.events.publish(params.get("topic"), params.get("data"), von=ctx.script,
                                           sender=ctx.conn)
        except EventError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        if ev["zugestellt"] or str(ev["topic"]).startswith("dialog."):    # ein anderes Skript oder der Mensch erreicht
            self.lebenszyklus.wirkung(ctx.script)
        return {"zugestellt": ev["zugestellt"]}

    async def _ev_subscribe(self, ctx, params):
        try:
            self.events.subscribe(ctx.conn, params.get("pattern"))
        except EventError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        if ctx.script == self.GEIST and self._fuer_geist:
            self._geist_nachreichen(ctx.conn, params["pattern"])
        return {"ok": True}

    async def _ev_unsubscribe(self, ctx, params):
        self.events.unsubscribe(ctx.conn, params.get("pattern"))
        return {"ok": True}

    # Prozesse
    async def _proc_spawn(self, ctx, params):
        import shutil as _sh

        import yaml

        from .manifest import NAME_RE, leeres_programm
        from .optimizer import _safe_rel

        name = str(params.get("name") or "")
        if not NAME_RE.match(name):
            raise RpcError(protocol.INVALID_PARAMS, f"Ungültiger Skriptname: {name!r}")
        folder = self.cfg.life_space_dir / name
        if folder.exists():
            raise RpcError(protocol.CONTROLLER_ERROR, f"Skript {name!r} gibt es schon")
        eigene = [s for s, h in self.store.herkunft().items() if h["art"] == "selbst"
                  and (self.cfg.life_space_dir / s).is_dir()]
        grenze = self.cfg.sandbox.selbst_max     # nur Notbremse – gepflegt wird über den Lebenszyklus (lebenszyklus.py)
        if grenze and len(eigene) >= grenze:
            raise RpcError(protocol.CONTROLLER_ERROR,
                           f"Höchstens {grenze} selbst entwickelte Skripte (Notbremse) – erst eines "
                           "archivieren (process.entscheiden)")
        dateien = params.get("dateien") or {}
        if not isinstance(dateien, dict) or not dateien:
            raise RpcError(protocol.INVALID_PARAMS, "dateien {pfad: inhalt} fehlt")
        try:
            rels = {_safe_rel(k): v for k, v in dateien.items()}
        except OptimizerError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        folder.mkdir(parents=True)
        try:
            for rel, content in rels.items():
                if not isinstance(content, str):
                    raise RpcError(protocol.INVALID_PARAMS, f"Inhalt von {rel} muss Text sein")
                (folder / rel).parent.mkdir(parents=True, exist_ok=True)
                (folder / rel).write_text(content)
            manifest = dict(params.get("manifest") or {})
            if not (manifest.get("autostart") or manifest.get("zeitplan") or manifest.get("ausloeser")):
                # Vollautomatik: jedes neue Skript läuft ohne menschliches Zutun
                manifest.update({"autostart": True, "neustart": manifest.get("neustart") or "bei_fehler"})
            (folder / "skript.yaml").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False))
            mf = self.sandbox.manifest(name)
            start = folder / mf.einstiegspunkt
            if start.suffix == ".py" and leeres_programm(start.read_text()):
                raise RpcError(protocol.INVALID_PARAMS, f"{mf.einstiegspunkt} enthält kein Programm")
        except (RpcError, SandboxError) as exc:
            _sh.rmtree(folder, ignore_errors=True)
            raise exc if isinstance(exc, RpcError) else _err(exc, protocol.INVALID_PARAMS)
        log.info("Skript %s von %s angelegt", name, ctx.script)
        self.store.herkunft_setzen(name, "selbst", ctx.script, mf.ziel)
        # Auch neu entwickelte Skripte gehören in die Liste der Selbständerungen
        self.store.opt_add(name, f"Neues Skript, entwickelt von {ctx.script}: {mf.ziel}", "neu_angelegt",
                           dateien=sorted(str(r) for r in rels) + ["skript.yaml"])
        await self.events.publish("skript.entwickelt", {"name": name, "von": ctx.script, "ziel": mf.ziel},
                                  von="controller")
        result = {"name": name, "manifest": mf.as_dict(), "gestartet": False}
        if params.get("starten", True):
            await self.sandbox.start(name, env={"LIFESPACE_ANLASS": f"spawn:{ctx.script}"})
            result["gestartet"] = True
        return result

    async def _proc_entscheiden(self, ctx, params):
        """Der Entwickler eines selbst entwickelten Skripts entscheidet: verbessern oder archivieren."""
        try:
            return await self.lebenszyklus.entscheiden(
                str(params.get("name") or ""), str(params.get("entscheidung") or ""), params.get("begruendung"),
                params.get("dateien"), (ctx.script or "").split("@")[0])
        except LebenszyklusFehler as exc:
            raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc

    async def _proc_start(self, ctx, params):
        try:
            run = await self.sandbox.start(str(params.get("name") or ""),
                                           env={"LIFESPACE_ANLASS": f"start:{ctx.script}"})
        except SandboxError as exc:
            raise _err(exc) from exc
        return {"name": run.name}

    async def _proc_list(self, ctx, params):
        return [{"name": s["name"], "running": s["running"], "returncode": s["returncode"],
                 "ziel": (s.get("manifest") or {}).get("ziel", "")} for s in self.sandbox.status()]

    # Selbstoptimierung
    async def _self_restart(self, ctx, params):
        if not ctx.script or "@" in ctx.script or ctx.script not in self.sandbox.runs:
            raise RpcError(protocol.CONTROLLER_ERROR, "Nur ein vom Controller gestartetes Skript kann sich neu starten")
        await self.optimizer.restart_later(ctx.script)
        return {"neustart": True}

    async def _self_propose(self, ctx, params):
        try:
            return await self.optimizer.propose(ctx.script or "", params.get("dateien"),
                                                params.get("loeschen"), params.get("beschreibung", ""))
        except OptimizerError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    EIGENE_ZIELE_PREFIX = "metrik:eigene_ziele:"
    NEUVERSUCHE_PREFIX = "metrik:neuversuche:"

    async def _geist_grenzen(self, ctx, params):
        return {"eigene_ziele_pro_tag": self.cfg.geist.eigene_ziele_pro_tag,
                "llm_an": self.cfg.llm.aktiv, "internet_an": self.cfg.internet.aktiv, "freigaben_an": self.cfg.freigabe.aktiv,
                "lautsprecher_an": self.hardware.kann_sprechen(),
                "geraete": self.hardware.bereit(), "llm_sieht": self.llm.sieht(),
                "jetzt": self.jetzt(),
                "name": self.cfg.name, "name_herkunft": self.cfg.name_herkunft, "verbund_an": self.cfg.verbund.aktiv,
                "partner": [n for n, p in self.cfg.verbund.partner.items() if p.erlaubt]}

    async def _geist_aufgaben(self, ctx, params):
        return self.prioritaeten.liste()

    async def _geist_aufgabe_ordnen(self, ctx, params):
        """Ein Skript (der Geist) verschiebt eine Aufgabe. Was der Mensch geordnet hat, nur, während er da ist – also in seinem Auftrag."""
        key, wie = str(params.get("key") or ""), {}
        a = self.prioritaeten.finde(key)
        if a and a["gesetzt"] == "mensch" and not self.approvals.anwesend():
            raise RpcError(protocol.CONTROLLER_ERROR, "Diese Aufgabe hat dein Mensch selbst eingeordnet")
        if params.get("zuerst") is True:
            wie["zuerst"] = True
        elif params.get("gewicht") is not None:
            wie["gewicht"] = params["gewicht"]
        if isinstance(params.get("pausiert"), bool):
            wie["pausiert"] = params["pausiert"]
        try:
            return self.prioritaeten.setzen(key, von="mensch" if self.approvals.anwesend() else ctx.script or "skript",
                                            grund=str(params.get("grund") or ""), **wie)
        except PrioritaetFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _schule_abgeben(self, ctx, params):
        """Facharbeit abgeben (Skript, in der Regel der Geist) – geprüft wird über die Abrufe DIESES Skripts."""
        try:
            return self.oberstufe.abgeben(str(params.get("id") or ""), str(params.get("text") or ""), ctx.script or "")
        except SchulFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _geist_vorgabe_melden(self, ctx, params):
        try:
            v = self.vorgaben.melden(params.get("text"), str(params.get("nachricht") or ""), von=ctx.script or "",
                                     ersetzt=str(params.get("ersetzt") or ""))
        except VorgabeFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        if v.get("neu"):
            await self.events.publish("vorgabe.neu", {"id": v["id"], "text": v["text"]}, von="controller")
        return v

    # Verbund (andere Installationen, controller/verbund.py)
    @staticmethod
    def _vb_fehler(exc: VerbundFehler) -> RpcError:
        return RpcError(protocol.CONTROLLER_ERROR, str(exc), {"status": exc.status})

    async def _vb_status(self, ctx, params):
        st = self.verbund.status()
        return {**st, "partner": [{k: p[k] for k in ("name", "erlaubt", "erreichbar", "fehler", "kontakt", "wartend", "letzte_nachricht")}
                                  for p in st["partner"]]}

    async def _vb_unbeantwortet(self, ctx, params):
        return {"liste": await asyncio.to_thread(self.verbund.unbeantwortet)}

    async def _vb_senden(self, ctx, params):
        try:
            return await self.verbund.senden(str(params.get("an") or ""), params.get("text"),
                                             antwort_auf=params.get("antwort_auf") or None, ende=bool(params.get("ende")),
                                             von=(ctx.script or "").split("@")[0])
        except VerbundFehler as exc:
            raise self._vb_fehler(exc) from exc

    async def _vb_wissen(self, ctx, params):
        try:
            return await self.verbund.wissen_holen(str(params.get("von") or ""), str(params.get("art") or "einsichten"),
                                                   str(params.get("suche") or ""), str(params.get("name") or ""),
                                                   faden=params.get("faden"))
        except VerbundFehler as exc:
            raise self._vb_fehler(exc) from exc

    async def _vb_gemeinsam(self, ctx, params):
        """Personen, Vorgaben, Einsichten oder Gesichter aller Partner auf einmal (aus den Kopien, ohne Eintrag im Verlauf)."""
        art = str(params.get("art") or "")
        if art == "gesichter":
            return {"liste": await asyncio.to_thread(self.abgleich.gesichter)}
        if art not in ("personen", "vorgaben", "einsichten"):
            raise RpcError(protocol.INVALID_PARAMS, "art muss personen, vorgaben, einsichten oder gesichter sein")
        return await asyncio.to_thread(lambda: {"liste": [
            {**e, "von": name} for name in self.abgleich.namen().values() for e in self._verbund_wissen(art, {"von": name})["liste"]]})

    async def _nach_abgleich(self):
        await self.hardware.stimme_vom_verbund(await asyncio.to_thread(self.abgleich.stimmen))

    def _bekannte_menschen(self) -> list[tuple[str, list[str]]]:
        """Alle Menschen, die dieser oder ein verbundener Geist kennt, mit den Notizen über sie (für ``privat.py``)."""
        geister = {n.lower() for n in (self.cfg.name, *self.cfg.verbund.partner)}
        out = []
        for ns in (SHARED, *self.abgleich.bereiche()):
            for k in self.store.mem_keys(ns, "person:") + self.store.mem_keys(ns, "gesicht:"):
                e = self.store.mem_get(ns, k)
                if not isinstance(e, dict):
                    continue
                name = str(e.get("name") or (k.partition(":")[2] if k.startswith("person:") else ""))
                out.append(("" if name.lower() in geister else name,
                            [str(n) for f in ("notizen", "notizen_alt") if isinstance(e.get(f), list) for n in e[f]]))
        return out

    def _faehigkeiten_mit_code(self) -> dict[str, dict]:
        """Eigene Fähigkeiten samt Quelltext. Den Ordner können Skripte beschreiben: Verweise werden nie verfolgt – sonst
        ließe sich darüber jede Datei des Controllers lesen und an die Partner schicken."""
        liste = self.store.mem_get(SHARED, "selbst:faehigkeiten", [])
        ordner = self.cfg.life_space_dir / "faehigkeiten" / "skills"
        if not isinstance(liste, list) or os.path.realpath(ordner) != os.path.join(
                os.path.realpath(self.cfg.life_space_dir), "faehigkeiten", "skills"):
            return {}
        out = {}
        for f in liste:
            name = f.get("name") if isinstance(f, dict) else None
            if not isinstance(name, str) or not FAEHIGKEIT_MUSTER.match(name):
                continue
            try:
                fd = os.open(ordner / f"{name}.py", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as fh:
                    st = os.fstat(fh.fileno())
                    if not stat.S_ISREG(st.st_mode) or st.st_size > CODE_MAX:
                        continue
                    code = fh.read(CODE_MAX + 1).decode(errors="replace")
            except OSError:
                continue
            out[name] = {"name": name, "beschreibung": str(f.get("beschreibung") or "")[:500], "code": code}
        return out

    def _verbund_wissen(self, art: str, daten: dict) -> dict:
        """Antwort auf eine Wissensabfrage: ohne ``von`` das eigene Wissen (für einen Partner), mit ``von`` dessen Wissen
        aus der Kopie hier. Im Verbund gibt es keine Geheimnisse – nach außen schützt ``privat.py``."""
        von = str(daten.get("von") or "")
        ns = SPIEGEL + von.lower() if von else SHARED
        suche, text = [w for w in str(daten.get("suche") or "").lower().split() if len(w) > 2], str(daten.get("suche") or "").strip()

        def eintraege(praefix):
            return [e for k in self.store.mem_keys(ns, praefix) if isinstance(e := self.store.mem_get(ns, k), dict)]

        def passt(*teile):
            return not suche or any(w in " ".join(map(str, teile)).lower() for w in suche)
        if art == "einsichten":
            liste = [{"text": e["text"][:600], "stimmen": e.get("stimmen", 1)} for e in eintraege("einsicht:")
                     if isinstance(e.get("text"), str) and isinstance(e.get("stimmen", 1), int) and e.get("stimmen", 1) > 0
                     and passt(e["text"])]
            return {"liste": sorted(liste, key=lambda e: -e["stimmen"])[:20]}
        if art == "vorgaben":
            liste = [{"text": e["text"][:500], "erstellt": e.get("erstellt") or 0} for e in eintraege("vorgabe:")
                     if isinstance(e.get("text"), str) and e["text"].strip() and e.get("aktiv") is not False and passt(e["text"])]
            return {"liste": sorted(liste, key=lambda e: e["erstellt"])[-40:]}
        if art == "personen":
            # Alles, was über einen Menschen notiert ist – im Verbund wird Persönliches nicht zurückgehalten
            liste = [{"name": str(e.get("name") or "")[:80], "notizen": n[-200:]} for e in eintraege("person:")
                     if (n := [str(x)[:500] for f in ("notizen_alt", "notizen") for x in e.get(f) or [] if isinstance(x, str)])
                     and passt(e.get("name"), *n)]
            return {"liste": liste[:50]}
        if art == "erinnerungen":
            treffer = self.store.mem_search(ns, text, 12, "ep:") if text else \
                [{"value": self.store.mem_get(ns, k)} for k in self.store.mem_keys(ns, "ep:")[-12:]]
            return {"liste": [{"text": e["text"][:800], "typ": str(e.get("typ") or ""), "erstellt": e.get("erstellt") or 0}
                              for t in treffer if isinstance(e := t["value"], dict) and isinstance(e.get("text"), str)]}
        faehigkeiten = {k.partition(":")[2]: self.store.mem_get(ns, k) for k in self.store.mem_keys(ns, "faehigkeit:")} if von \
            else self._faehigkeiten_mit_code()
        if art == "faehigkeiten":
            return {"liste": [{"name": n[:41], "beschreibung": str(f.get("beschreibung") or "")[:200]}
                              for n, f in faehigkeiten.items() if passt(n, f.get("beschreibung"))][:50]}
        name = str(daten.get("name") or "")
        f = faehigkeiten.get(name)
        return {"name": name, "beschreibung": str(f.get("beschreibung") or "")[:200], "code": f["code"]} if f else {"name": name, "code": ""}

    async def _self_retire(self, ctx, params):
        try:
            return await self.optimizer.retire(ctx.script or "", params.get("pfade"), params.get("grund", ""))
        except OptimizerError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _ping(self, ctx: CallContext, params):
        return {"pong": True, "version": __version__}

    async def _whoami(self, ctx: CallContext, params):
        return {"script": ctx.script}

    async def _llm_usage(self, ctx: CallContext, params):
        """Interozeption: Verbrauch und Limits des LLM (ohne Zugangsdaten)."""
        # Springt das Fallback bei erschöpftem Kontingent ein, zählen beide zusammen (0 = eines davon ohne Grenze)
        alle = [self.cfg.llm.limits] + ([self.cfg.llm_fallback.limits] if self.llm.ausweichen else [])
        return {"verbrauch": self.llm.verbrauch_gesamt(), "aktiv": self.llm.last_used,
                "limits": {k: sum(getattr(x, k) for x in alle) if all(getattr(x, k) for x in alle) else 0 for k in ("requests_per_hour", "requests_per_day",
                                                         "tokens_per_hour", "tokens_per_day")}}

    async def _llm_chat(self, ctx: CallContext, params):
        stream = bool(params.get("stream"))

        async def on_delta(text: str):
            await ctx.notify("llm.delta", {"text": text})

        # Vorrang (Reserve der Limits) nur, solange ein Mensch in Reichweite ist – sonst könnte jedes Skript ihn
        # beanspruchen und die Reserve wäre wieder vom Hintergrund aufgebraucht.
        vorrang = bool(params.get("vorrang")) and self.approvals.anwesend()
        sofort = vorrang and params.get("sofort") is True       # er wartet jetzt: Hintergrundarbeit tritt zurück
        denken = params.get("denken") if isinstance(params.get("denken"), bool) else None
        kennung = (ctx.conn, ctx.request_id)
        aufgabe, zweck, warten = params.get("aufgabe"), params.get("zweck"), params.get("warten_s")
        name = str(ctx.script or "").split("@")[0]
        rang = self.prioritaeten.rang(name, aufgabe, zweck, entwickelt=self.store.herkunft().get(name, {}).get("art") == "selbst")
        rang += self.werkstatt.rang_zuschlag(name)
        a = self.prioritaeten.finde(aufgabe) if isinstance(aufgabe, str) else None
        warten = WARTEN_S if isinstance(warten, bool) or not isinstance(warten, (int, float)) else max(0.0, min(WARTEN_S, float(warten)))
        if "@probe" in str(ctx.script or ""):                    # Probeläufe haben selbst eine knappe Frist
            warten = min(warten, PROBE_WARTEN_S)

        async def aufrufen():
            while True:
                try:
                    return await self.llm.chat(
                        params.get("messages"), params.get("tools"), params.get("max_tokens"), on_delta if stream else None,
                        vorrang=vorrang, wer=ctx.script, denken=denken, sofort=sofort, genau=params.get("genau") is True, skript=True,
                        warten_s=warten, rang=rang, was=a["text"][:60] if a else "")
                except LLMAbgeloest:                             # Einstellung geändert, während er wartete: beim neuen Dienst anstellen
                    continue
        lauf = asyncio.ensure_future(aufrufen())
        self._llm_laufend[kennung] = lauf
        try:
            result = await lauf
        except asyncio.CancelledError:
            if kennung in self._llm_abgebrochen:     # nur dieser Aufruf – nicht der Controller wird beendet
                raise RpcError(protocol.CONTROLLER_ERROR, "LLM-Aufruf abgebrochen") from None
            raise
        except ValueError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        except RateLimitExceeded as exc:
            raise RpcError(protocol.RATE_LIMITED, str(exc), {"frei_in_s": exc.frei_in_s, "fenster": exc.fenster}) from exc
        except LLMError as exc:
            raise _err(exc, protocol.UPSTREAM_ERROR) from exc
        finally:
            self._llm_laufend.pop(kennung, None)
            self._llm_abgebrochen.discard(kennung)
        u = result["usage"]
        self.audit.llm_usage(ctx.script, u["input_tokens"], u["output_tokens"])
        self.werkstatt.gewartet(name, result.get("gewartet_s") or 0.0)
        return result

    async def _llm_abbrechen(self, ctx: CallContext, params):
        """Einen eigenen laufenden LLM-Aufruf (dieselbe Verbindung) einstellen."""
        kennung = (ctx.conn, params.get("anfrage"))
        lauf = self._llm_laufend.get(kennung)
        if lauf is None or lauf.done():
            return {"abgebrochen": False}
        self._llm_abgebrochen.add(kennung)
        lauf.cancel()
        return {"abgebrochen": True}

    async def _a_packages_install(self, ctx: CallContext, params):
        return await self._packages_install(ctx, params, von_hand=True)

    async def _packages_install(self, ctx: CallContext, params, von_hand: bool = False):
        spec = params.get("spec", "")
        try:
            result = await self.packages.install(spec, von_hand)
        except PackageError as exc:
            self.audit.package(ctx.script, str(spec), "error", str(exc))
            raise _err(exc) from exc
        self.audit.package(ctx.script, result["spec"], "ok", result["output"])
        return result

    async def _packages_list(self, ctx: CallContext, params):
        return await self.packages.list()

    # -- Verwaltung (Admin-Socket und Weboberfläche, nie in der Sandbox) ----
    def _admin_methods(self):
        return {
            "controller.status": self._a_status,
            "script.list": self._a_list,
            "script.manifest": self._a_manifest,
            "script.start": self._a_start,
            "script.stop": self._a_stop,
            "script.pause": self._a_pause,
            "system.pause": self._a_sys_pause,
            "system.fortsetzen": self._a_sys_resume,
            "script.resume": self._a_resume,
            "update.status": self._a_upd_status,
            "anmeldung.status": self._a_anm_status,
            "anmeldung.passwort_setzen": self._a_anm_setzen,
            "anmeldung.gast_setzen": self._a_anm_gast_setzen,
            "anmeldung.gast_entfernen": self._a_anm_gast_entfernen,
            "update.pruefen": self._a_upd_check,
            "update.installieren": self._a_upd_install,
            "geist.zustand": self._a_geist,
            "geist.entwicklung_pruefen": self._a_entwicklung_pruefen,
            "geist.innensicht": self._a_innensicht,
            "geist.erziehung": self._a_erziehung,
            "geist.vertretung": self._a_vertretung, "geist.vertretung_setzen": self._a_vertretung_setzen,
            "schule.liste": self._a_schule_liste,
            "schule.setzen": self._a_schule_setzen,
            "schule.entfernen": self._a_schule_entfernen,
            "schule.pruefen": self._a_schule_pruefen,
            "oberstufe.liste": self._a_oberstufe_liste,
            "oberstufe.facharbeit_setzen": self._a_facharbeit_setzen,
            "oberstufe.facharbeit_entfernen": self._a_facharbeit_entfernen,
            "oberstufe.starten": self._a_oberstufe_starten,
            "dashboard.daten": self._a_dashboard,
            "oberflaeche.anordnung_setzen": self._a_anordnung_setzen,
            "geist.ziel": self._a_geist_ziel,
            "aufgaben.liste": self._a_aufgaben,
            "aufgaben.setzen": self._a_aufgabe_setzen,
            "aufgaben.streichen": self._a_aufgabe_streichen,
            "geist.aufraeumen": self._a_geist_cleanup,
            "geist.vorgaben": self._a_vorgaben,
            "geist.vorgabe_setzen": self._a_vorgabe_setzen,
            "geist.vorgabe_entfernen": self._a_vorgabe_entfernen,
            "geist.vorgaben_pruefen": self._a_vorgaben_pruefen,
            "geist.vorhaben_wiederholen": self._a_vorhaben_wiederholen,
            "geist.einbettung": self._a_einbettung,
            "freigabe.offen": self._a_fg_pending,
            "freigabe.liste": self._a_fg_list,
            "freigabe.entscheiden": self._a_fg_decide,
            "script.logs": self._a_logs,
            "llm.status": self._a_llm,
            "llm.test": self._a_llm_test,
            "llm.models": self._a_llm_models,
            "packages.install": self._a_packages_install,
            "packages.list": self._packages_list,
            "audit.tail": self._a_audit,
            "git.status": self._a_git_status,
            "git.commit": self._a_git_commit,
            "git.log": self._a_git_log,
            "git.diff": self._a_git_diff,
            "git.rollback": self._a_git_rollback,
            "mount.status": self._a_mount_status,
            "mount.mount": self._a_mount,
            "mount.umount": self._a_umount,
            "config.get": self._a_config_get,
            "config.set": self._a_config_set,
            "optimierung.list": self._a_opt_list,
            "optimierung.zuruecknehmen": self._a_opt_restore,
            "lebenszyklus.pruefen": self._a_lz_pruefen,
            "events.recent": self._a_events_recent,
            "dialog.verlauf": self._a_dialog_verlauf,
            "dialog.loeschen": self._a_dialog_loeschen,
            "gespraech.messung": self._a_gespraech_messung,
            "verbund.messung": self._a_vb_messung,
            "verbund.wissen_pruefen": self._a_vb_wissen_pruefen,
            "gespraech.berichtigen": self._a_gespraech_berichtigen,
            "leinwand.laden": self._a_lw_laden,
            "leinwand.nachrichten": self._a_lw_nachrichten,
            "leinwand.zustand": self._a_lw_zustand,
            "leinwand.fehler": self._a_lw_fehler,
            "events.publish": self._a_events_publish,
            "memory.overview": self._a_mem_overview,
            "zeitplan.ausfuehren": self._a_run_schedule,
            "internet.status": self._a_inet_status,
            "netzfilter.ziele_setzen": self._a_netz_ziele,
            "internet.verlauf": self._a_inet_history,
            "internet.urteile": self._a_inet_verdicts,
            "internet.urteil_setzen": self._a_inet_set_verdict,
            "internet.pruefen": self._a_inet_check,
            "internet.listen_aktualisieren": self._a_inet_update,
            "web.fetch": self._web_fetch,
            "web.search": self._web_search,
            "hardware.status": self._a_hw_status,
            "kamera.foto": self._hw_foto,
            "mikrofon.test": self._a_mic_test,
            "mikrofon.weckwort_pruefen": self._a_weckwort_pruefen,
            "mikrofon.weckwort_test": self._a_weckwort_test,
            "stimme.anlernen": self._a_stimme_anlernen,
            "stimme.loeschen": self._a_stimme_loeschen,
            "stimme.test": self._a_stimme_test,
            "lautsprecher.testton": self._a_testtone,
            "lautsprecher.stopp": self._a_speaker_stop,
            "lautsprecher.sagen": self._a_sagen,
            "vision.analysieren": self._hw_vision,
            "modelle.laden": self._a_modelle_laden,
            "personen.liste": self._a_personen,
            "personen.benennen": self._a_person_benennen,
            "personen.loeschen": self._a_person_loeschen,
            "stt.transkribieren": self._hw_stt,
            "stt.zertifikat_holen": self._a_stt_cert,
            "verbund.status": self._a_vb_status,
            "verbund.verlauf": self._a_vb_verlauf,
            "verbund.pruefen": self._a_vb_pruefen,
            "verbund.schluessel_erzeugen": self._a_vb_schluessel,
            "sicherung.status": self._a_si_status,
            "sicherung.liste": self._a_si_liste,
            "sicherung.starten": self._a_si_starten,
            "sicherung.wiederherstellen": self._a_si_wiederherstellen,
        }

    # -- Sicherung auf ein anderes Gerät ------------------------------------
    async def _a_si_status(self, ctx, params):
        return await asyncio.to_thread(self.sicherung.status)

    async def _a_si_liste(self, ctx, params):
        """Sicherungen dieser Installation beim Partner (``ziel``, sonst das eingestellte)."""
        try:
            return await self.sicherung.liste(str(params.get("ziel") or ""))
        except VerbundFehler as exc:
            raise _err(exc) from exc

    async def _a_si_starten(self, ctx, params):
        """``was``: sichern (jetzt) oder proben (zurückholen und prüfen, ändert nichts)."""
        was = params.get("was") or "sichern"
        if was not in ("sichern", "proben"):
            raise RpcError(protocol.INVALID_PARAMS, "was: sichern oder proben")
        try:
            return self.sicherung.starten(was)
        except VerbundFehler as exc:
            raise _err(exc) from exc

    async def _a_si_wiederherstellen(self, ctx, params):
        """Ersetzt den ganzen Stand durch eine Sicherung (``id``, ``ziel``, ``konfiguration``) und startet neu."""
        if not ID_MUSTER.match(str(params.get("id") or "")):
            raise RpcError(protocol.INVALID_PARAMS, "id der Sicherung fehlt (siehe sicherung.liste)")
        try:
            return self.sicherung.starten("wiederherstellen", id=params["id"], ziel=str(params.get("ziel") or ""),
                                          konfiguration=params.get("konfiguration") is not False)
        except VerbundFehler as exc:
            raise _err(exc) from exc

    async def _a_vb_status(self, ctx, params):
        return self.verbund.status()

    async def _a_vb_verlauf(self, ctx, params):
        try:
            limit = int(params.get("limit") or 200)
        except (TypeError, ValueError):
            limit = 200
        return self.store.verbund_verlauf(str(params.get("partner") or ""), limit, str(params.get("faden") or ""))

    async def _a_vb_pruefen(self, ctx, params):
        namen = [str(params["name"])] if params.get("name") else list(self.cfg.verbund.partner)
        return [await self.verbund.pruefen(n) for n in namen]

    def _keine_verbundpruefung(self) -> str | None:
        if self.pause:
            return "Das System ist pausiert"
        if not self.llm.cfg.aktiv:
            return "Das LLM ist abgeschaltet"
        if self.erziehung.laeuft or self.schule.laeuft or self.vertretung.laeuft:
            return "Der Geist wird gerade unterrichtet oder geprüft"
        if self.approvals.anwesend():
            return "Ein Mensch ist da – er hat Vorrang"
        return None if self.erziehung.budget_frei() else "Das LLM-Kontingent ist für längere Zeit verbraucht"

    async def _a_vb_messung(self, ctx, params):
        """Ziel 2: Stand je Kriterium und die letzten Prüffragen."""
        return await asyncio.to_thread(self.verbundpruefung.stand)

    async def _a_vb_wissen_pruefen(self, ctx, params):
        """Von Hand: dem Geist jetzt einige Fragen stellen, deren Antwort nur ein Partner kennt (läuft im Hintergrund)."""
        if self.verbundpruefung.laeuft:
            raise RpcError(protocol.CONTROLLER_ERROR, "Es läuft schon eine Prüfung")
        if self.pause or not self.llm.cfg.aktiv:
            raise RpcError(protocol.CONTROLLER_ERROR, self._keine_verbundpruefung() or "")
        if not self.abgleich.namen():
            raise RpcError(protocol.CONTROLLER_ERROR, "Es gibt noch kein abgeglichenes Wissen eines Partners")

        async def lauf():
            try:
                await self.verbundpruefung.pruefen()
                self.verbundpruefung.fehler = ""
            except Exception as exc:  # noqa: BLE001 – steht in der Anzeige
                self.verbundpruefung.fehler = str(exc)[:300]
        self._verbundlauf = asyncio.create_task(lauf(), name="verbundpruefung-von-hand")
        return {"gestartet": True}

    async def _a_vb_schluessel(self, ctx, params):
        """Neuer zufälliger Schlüssel (64 Hex-Zeichen) – auf beiden Seiten beim jeweiligen Partner eintragen."""
        return {"schluessel": schluessel_erzeugen()}

    async def _a_stt_cert(self, ctx, params):
        """Zertifikat des STT-Servers holen; gespeichert wird erst mit bestätigtem Fingerabdruck."""
        import hashlib
        import ssl
        from urllib.parse import urlsplit

        u = urlsplit(str(params.get("url") or self.cfg.hardware.stt.url or ""))   # Formularwert vor gespeichertem
        if u.scheme not in ("wss", "https") or not u.hostname:
            raise RpcError(protocol.INVALID_PARAMS, "STT-Adresse muss mit wss:// oder https:// beginnen")
        port = u.port or 443
        try:
            pem = await asyncio.to_thread(ssl.get_server_certificate, (u.hostname, port), timeout=10)
        except OSError as exc:
            raise RpcError(protocol.CONTROLLER_ERROR, f"Server nicht erreichbar: {exc}") from exc
        fp = "sha256:" + hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
        out = {"host": u.hostname, "port": port, "fingerprint": fp, "gespeichert": False}
        if params.get("bestaetigen") != fp:
            return out
        target = self.cfg.config_path.parent / "stt-cert.pem"
        target.write_text(pem)
        target.chmod(0o600)
        await self._a_config_set(ctx, {"stt": {"cert_file": f"config/{target.name}"}})
        return {**out, "gespeichert": True, "datei": f"config/{target.name}"}

    async def _a_hw_status(self, ctx, params):
        return self.hardware.status()

    def _weckwort_bewerten(self, text: str, params: dict) -> dict:
        """Weckwort-Prüfung mit den Werten aus dem Formular (noch ungespeichert) oder der Konfiguration."""
        mic = self.cfg.hardware.mikrofon
        weckwort = str(params["weckwort"]) if isinstance(params.get("weckwort"), str) else mic.weckwort
        try:
            schwelle = float(params["aehnlichkeit"]) if params.get("aehnlichkeit") is not None else mic.weckwort_aehnlichkeit
        except (TypeError, ValueError):
            raise RpcError(protocol.INVALID_PARAMS, "aehnlichkeit muss eine Zahl sein") from None
        schwelle = min(1.0, max(0.5, schwelle))
        return {**weckwort_treffer(text, weckwort), "schwelle": schwelle, "eingestellt": bool(weckwort.strip()),
                "erkannt": weckwort_gefunden(text, weckwort, schwelle)}

    WECKWORT_TEST_S = (5, 60, 20)                # kürzester, längster, Standard

    async def _a_weckwort_test(self, ctx, params):
        """Weckwort-Test über das Mikrofon: hört zu, bis das Weckwort gesprochen wird oder die Zeit um ist. Das Gehörte
        geht nur an den Test (der Geist antwortet nicht). Bewertet wird mit den Formularwerten."""
        kurz, lang, std = self.WECKWORT_TEST_S
        try:
            sekunden = min(lang, max(kurz, float(params.get("sekunden") or std)))
        except (TypeError, ValueError):
            sekunden = std
        self._weckwort_bewerten("", params)            # ungültige Formularwerte vor dem Lauschen melden
        gehoert: list[dict] = []
        loop = asyncio.get_running_loop()
        try:
            async with self.hardware.test_lauschen() as q:
                ende = loop.time() + sekunden
                while (rest := ende - loop.time()) > 0:
                    try:
                        text = await asyncio.wait_for(q.get(), rest)
                    except asyncio.TimeoutError:
                        break
                    if not text:
                        continue
                    gehoert.append({"text": text, **self._weckwort_bewerten(text, params)})
                    if gehoert[-1]["erkannt"]:
                        break
        except HardwareError as exc:
            raise self._hw(exc) from exc
        return {"sekunden": sekunden, "gehoert": gehoert, "erkannt": any(g["erkannt"] for g in gehoert),
                "fehler": self.hardware.mikrofon.fehler}

    async def _a_stimme_anlernen(self, ctx, params):
        """Eigene Stimme einsprechen: nimmt ``sekunden`` lang auf. Gespeichert wird nur das Stimmprofil, nicht der Ton."""
        try:
            sekunden = min(60.0, max(10.0, float(params.get("sekunden") or 25)))
        except (TypeError, ValueError):
            raise RpcError(protocol.INVALID_PARAMS, "sekunden muss eine Zahl sein") from None
        self._stimmtest_beenden()
        try:
            return await self.hardware.stimme_anlernen(sekunden)
        except HardwareError as exc:
            raise self._hw(exc) from exc

    async def _a_stimme_loeschen(self, ctx, params):
        self._stimmtest_beenden()
        self.hardware.stimme_loeschen()
        return {"geloescht": True}

    STIMMTEST_S = 180

    def zeitzone_merken(self, zone: str):
        """Der Container läuft in UTC; die Ortszeit des Menschen kennt sein Browser. Sie gilt für den ganzen Controller
        und jede danach gestartete Sandbox (``controller/zeitzone.py``)."""
        if not zeitzone.gueltig(zone):
            return
        datei = self.cfg.data_dir / zeitzone.DATEI
        try:
            if not datei.is_file() or datei.read_text() != zone:
                datei.write_text(zone)
        except OSError:
            pass
        if zeitzone.anwenden(zone):
            log.info("Zeitzone %s übernommen", zone)

    def ortszeit(self) -> datetime:
        try:
            return datetime.now(ZoneInfo((self.cfg.data_dir / "zeitzone").read_text()))
        except (OSError, ValueError, KeyError):
            return datetime.now()

    def jetzt(self) -> str:
        """„Sonntag, 20. Dezember 2026, 09:20 Uhr“ – Ortszeit des Menschen."""
        d = self.ortszeit()
        tag = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")[d.weekday()]
        monat = ("Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember")[d.month - 1]
        return f"{tag}, {d.day}. {monat} {d.year}, {d:%H:%M} Uhr"

    def _stimmtest_beenden(self):
        if self._stimmtest and not self._stimmtest["lauf"].done():
            self._stimmtest["lauf"].cancel()

    async def _a_stimme_test(self, ctx, params):
        """Live-Test: ``aktion`` start | stand | stopp. Solange er läuft, bekommt der Geist nichts vom Mikrofon."""
        aktion = params.get("aktion") or "stand"
        if aktion == "start":
            if not self.hardware.sprecher.eingerichtet:
                raise RpcError(protocol.INVALID_PARAMS, "Erst die eigene Stimme einsprechen")
            self._stimmtest_beenden()
            t = {"gehoert": [], "fehler": "", "ende": time.time() + self.STIMMTEST_S}

            async def lauf():
                try:
                    async with asyncio.timeout(self.STIMMTEST_S), self.hardware.test_lauschen(stimme=True) as q:
                        while True:
                            t["gehoert"].append(await q.get())
                except TimeoutError:
                    pass
                except HardwareError as exc:
                    t["fehler"] = str(exc)
            t["lauf"] = asyncio.create_task(lauf())
            self._stimmtest = t
            await asyncio.sleep(0.05)
        elif aktion == "stopp":
            self._stimmtest_beenden()
            await asyncio.sleep(0)
        elif aktion != "stand":
            raise RpcError(protocol.INVALID_PARAMS, "aktion muss start, stand oder stopp sein")
        t = self._stimmtest
        if not t:
            return {"laeuft": False, "gehoert": [], "fehler": "", "rest_s": 0}
        laeuft = not t["lauf"].done()
        return {"laeuft": laeuft, "gehoert": t["gehoert"][-100:], "rest_s": max(0, round(t["ende"] - time.time())) if laeuft else 0,
                "fehler": t["fehler"] or self.hardware.sprecher.fehler or self.hardware.mikrofon.fehler}

    async def _a_weckwort_pruefen(self, ctx, params):
        """Weckwort-Erkennung an einem Satz ausprobieren (Oberfläche: Konfiguration → Hardware → Mikrofon)."""
        return self._weckwort_bewerten(str(params.get("text") or "")[:1000], params)

    async def _a_mic_test(self, ctx, params):
        try:
            pcm = await self.hardware.mikrofon.record(float(params.get("sekunden") or 3))
            from .hardware import rms
            out = {"sekunden": len(pcm) / 32000, "pegel": round(rms(pcm)),
                   "wav_base64": base64.b64encode(pcm_to_wav(pcm)).decode()}
            if self.hardware.cfg.stt.anbieter:
                out["text"] = await self.hardware.stt.transcribe(pcm_to_wav(pcm))
                out["weckwort"] = self._weckwort_bewerten(out["text"], params)
            return out
        except HardwareError as exc:
            raise self._hw(exc) from exc

    async def _a_testtone(self, ctx, params):
        import math
        import struct
        pcm = b"".join(struct.pack("<h", int(6000 * math.sin(2 * math.pi * 440 * i / 16000))) for i in range(16000))
        try:
            return await self.hardware.lautsprecher.play(pcm_to_wav(pcm), "web", 1, 1.0, False)
        except HardwareError as exc:
            raise self._hw(exc) from exc

    async def _a_speaker_stop(self, ctx, params):
        redete = await self.hardware.unterbrechen()              # auch eingereihte und gerade entstehende Sätze
        return {"gestoppt": await self.hardware.lautsprecher.stop_current() or redete}

    async def _a_modelle_laden(self, ctx, params):
        """Modell im Hintergrund laden (Fortschritt über hardware.status → modelle)."""
        from .modelle import KATALOG
        name = str(params.get("name") or "")
        if name not in KATALOG:
            raise RpcError(protocol.INVALID_PARAMS, f"Unbekanntes Modell: {name}")

        async def laden():
            try:
                await self.hardware.modelle.sicherstellen(name)
            except Exception:  # noqa: BLE001 – Fehler steht im Modellzustand
                log.exception("Modell %s laden", name)
        self._tasks.append(asyncio.create_task(laden(), name=f"modell-{name}"))
        return {"gestartet": name}

    # Personen: Gesichtsdaten des Skripts „anwesenheit“ im geteilten Gedächtnis (gesicht:<id>), dazu die der Partner
    async def _a_personen(self, ctx, params):
        out, hier = [], self.store.mem_keys(SHARED, "gesicht:")
        fremd = {k: p for p in self.abgleich.gesichter() if (k := f"gesicht:{p['id']}") not in hier}
        for k, p in [*((k, self.store.mem_get(SHARED, k)) for k in hier), *fremd.items()]:
            if not isinstance(p, dict):
                continue
            merkmale = p.get("merkmale")
            out.append({"id": k.split(":", 1)[1], "von": p.get("von", "") if k in fremd else "", "name": str(p.get("name") or ""),
                        "bild": p.get("bild") if isinstance(p.get("bild"), str) else "",
                        "erstellt": p.get("erstellt"), "zuletzt": p.get("zuletzt"),
                        "gesehen": p.get("gesehen") if isinstance(p.get("gesehen"), int) else 0,
                        "proben": len(merkmale) if isinstance(merkmale, list) else 0})
        out.sort(key=lambda p: -(p["zuletzt"] if isinstance(p["zuletzt"], (int, float)) else 0))
        zustand = self.store.mem_get(SHARED, "anwesenheit")
        return {"personen": out, "anwesenheit": zustand if isinstance(zustand, dict) else None}

    def _gesicht(self, params) -> tuple[str, dict]:
        pid = str(params.get("id") or "")
        p = self.store.mem_get(SHARED, f"gesicht:{pid}") if pid else None
        if not isinstance(p, dict):
            raise RpcError(protocol.INVALID_PARAMS, f"Unbekannte Person: {pid}")
        return f"gesicht:{pid}", p

    async def _a_person_benennen(self, ctx, params):
        key, p = self._gesicht(params)
        p["name"] = str(params.get("name") or "").strip()[:80]
        p["benannt_von"], p["benannt"] = "mensch", time.time()
        self.store.mem_set(SHARED, key, p)
        return {"id": key.split(":", 1)[1], "name": p["name"]}

    async def _a_person_loeschen(self, ctx, params):
        """Gesichtsdaten wirklich löschen (biometrische Daten – kein Archiv), hier und bei allen Partnern."""
        pid = str(params.get("id") or "")
        if not GESICHT.match(f"gesicht:{pid}") or all(self.store.mem_get(ns, f"gesicht:{pid}") is None
                                                     for ns in (SHARED, *self.abgleich.bereiche())):
            raise RpcError(protocol.INVALID_PARAMS, f"Unbekannte Person: {pid}")
        self.abgleich.gesicht_loeschen(pid)
        return {"geloescht": pid}

    WEB_ABFRAGEN = frozenset({"controller.status", "events.recent", "script.logs", "geist.zustand", "geist.vorgaben", "dashboard.daten",
                              "dialog.verlauf", "freigabe.offen", "update.status", "audit.tail", "llm.verbrauch",
                              "leinwand.laden", "leinwand.nachrichten", "leinwand.zustand", "mikrofon.weckwort_pruefen",
                              "verbund.status", "verbund.verlauf", "sicherung.status"})

    async def call_admin(self, method: str, params: dict | None = None):
        """Direkter Aufruf (Weboberfläche) mit Audit."""
        import time

        from .ipc import CallContext as Ctx, Connection

        handler = self.admin_methods.get(method)
        if handler is None:
            raise RpcError(protocol.METHOD_NOT_FOUND, f"Unbekannte Methode: {method}")
        started = time.monotonic()
        status, detail = "ok", None
        try:
            return await handler(Ctx(Connection(None, None, "web"), None), params or {})
        except RpcError as exc:
            status, detail = "error", exc.message
            raise
        except Exception as exc:  # noqa: BLE001 – als verständlicher RPC-Fehler statt HTTP 500
            status, detail = "error", f"{type(exc).__name__}: {exc}"
            log.exception("Web-Aufruf %s", method)
            raise RpcError(protocol.CONTROLLER_ERROR, detail) from exc
        finally:
            # Reine Abfragen der Oberfläche (alle paar Sekunden) würden das Audit-Log überfluten
            if status != "ok" or method not in self.WEB_ABFRAGEN:
                self.audit.ipc("web", method, status, int((time.monotonic() - started) * 1000), detail)

    async def _a_status(self, ctx, params):
        return {
            "version": __version__,
            "pause": self.pause,
            "code": str(ROOT),
            "life_space": str(self.cfg.life_space_dir),
            "data": str(self.cfg.data_dir),
            "ipc_socket": str(self.cfg.ipc_socket),
            "bwrap": shutil.which("bwrap") is not None,
            "llm": self.llm.status(),
            "internet": self.internet.kurzstatus(),
            "netzlaufwerk": self.mount.status(),
            "auslastung": self.auslastung.stand(),
            "skripte_gesperrt": self._start_block(),
            "hardware": self.hardware.status(),
            "gespraech": self._gespraechsstand(),
            "name": self.cfg.name,
            "verbund": self.verbund.status(),
            "sicherung": self.sicherung.kurz(),
            "anordnung": self.anordnung.lesen(),
            "freigaben": self.approvals.pending(),
            "freigabe_aktiv": self.cfg.freigabe.aktiv,
            "scripts": self._scripts_view(),
        }

    def _skript_wurzeln(self) -> dict[int, str]:
        """PID → Skript für die CPU-Messung: laufende Skripte und Probeläufe (Werkstatt, Selbstoptimierung)."""
        out = {run.proc.pid: name for name, run in list(self.sandbox.runs.items()) if run.running}
        out.update({pid: str(k).split("@")[0] for pid, k in list(self.sandbox.probes.items())})
        return out

    def _scripts_view(self) -> list[dict]:
        """Skriptliste mit Startart (dauerhaft, Zeitplan, Ereignis, nur von Hand) und Herkunft
        (Werksstand, selbst entwickelt, von Hand angelegt)."""
        herkunft = self.store.herkunft()
        lebenszyklus = self.store.lz_alle()
        werk = {d.name for d in self.cfg.examples_dir.iterdir() if d.is_dir()} if self.cfg.examples_dir.is_dir() else set()
        out = []
        for s in self.sandbox.status():
            mf = s.get("manifest") or {}
            start = []
            if mf.get("autostart"):
                start.append({"art": "dauerhaft"})
            if mf.get("zeitplan"):
                try:
                    n = naechster_lauf(parse_cron(mf["zeitplan"]), datetime.now())
                    start.append({"art": "zeitplan", "ausdruck": mf["zeitplan"],
                                  "naechster": n.timestamp() if n else None})
                except ValueError:
                    pass
            if mf.get("ausloeser"):
                start.append({"art": "ereignis", "themen": mf["ausloeser"]})
            if not start:
                start.append({"art": "manuell"})
            lz = lebenszyklus.get(s["name"]) or {}
            out.append({**s, "start": start, "schnittstellen": self._in_use(s["name"]),
                        "lebenszyklus": {k: lz.get(k) for k in ("status", "befund", "verbesserungen")} if lz else None,
                        "herkunft": herkunft.get(s["name"]) or {"art": "werksstand" if s["name"] in werk else "manuell"}})
        return out

    async def _a_list(self, ctx, params):
        return self._scripts_view()

    async def _a_manifest(self, ctx, params):
        try:
            return self.sandbox.manifest(params.get("name", "")).as_dict()
        except SandboxError as exc:
            raise _err(exc) from exc

    async def _a_start(self, ctx, params):
        try:
            run = await self.sandbox.start(params.get("name", ""))
        except SandboxError as exc:
            raise _err(exc) from exc
        return {"name": run.name, "pid": run.proc.pid}

    async def _a_stop(self, ctx, params):
        if params.get("name") == self.GEIST:
            self._fuer_geist.clear()             # der Mensch will Ruhe: Liegengebliebenes startet ihn nicht wieder
        try:
            run = await self.sandbox.stop(params.get("name", ""))
        except SandboxError as exc:
            raise _err(exc) from exc
        return {"name": run.name, "returncode": run.returncode}

    async def _a_sys_pause(self, ctx, params):
        return await self.pausieren(str(params.get("grund") or ""))

    async def _a_sys_resume(self, ctx, params):
        return await self.fortsetzen()

    async def _a_pause(self, ctx, params):
        try:
            run = self.sandbox.pause(params.get("name", ""))
        except SandboxError as exc:
            raise _err(exc) from exc
        return {"name": run.name, "pausiert": True}

    async def _a_resume(self, ctx, params):
        try:
            run = self.sandbox.resume(params.get("name", ""))
        except SandboxError as exc:
            raise _err(exc) from exc
        return {"name": run.name, "pausiert": False}

    # Nur über den lokalen Admin-Socket (web.NUR_ADMIN_SOCKET sperrt sie in /api/rpc).
    async def _a_anm_status(self, ctx, params):
        return {"eingerichtet": self.anmeldung.eingerichtet, "gast_eingerichtet": self.anmeldung.gast_eingerichtet}

    async def _a_anm_gast_setzen(self, ctx, params):
        """Passwort des Gastes (nur ansehen, nichts ändern); beendet bisherige Gast-Sitzungen."""
        try:
            self.anmeldung.setze_gast_passwort(params.get("passwort"))
        except ValueError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        return {"ok": True}

    async def _a_anm_gast_entfernen(self, ctx, params):
        self.anmeldung.gast_entfernen()
        return {"ok": True}

    async def _a_anm_setzen(self, ctx, params):
        try:
            self.anmeldung.setze_passwort(params.get("passwort"))
        except ValueError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        return {"ok": True}

    async def _a_upd_status(self, ctx, params):
        return self.updater.status()

    async def _a_upd_check(self, ctx, params):
        try:
            return await self.updater.check()
        except UpdateError as exc:
            self.updater.letzter_fehler = str(exc)
            raise _err(exc) from exc

    async def _a_upd_install(self, ctx, params):
        try:
            return await self.updater.check_and_install(force=bool(params.get("erzwingen")), von_hand=True)
        except UpdateError as exc:
            raise _err(exc) from exc

    async def _a_geist(self, ctx, params):
        """Innerer Zustand der Geist-Skripte aus dem geteilten Gedächtnis (nur lesend)."""
        g = lambda k, d=None: self.store.mem_get(SHARED, k, d)  # noqa: E731
        keys = self.store.mem_keys(SHARED)
        def sammle(prefix, n):
            out = []
            for k in [k for k in keys if k.startswith(prefix)][-n:]:
                v = g(k)
                if isinstance(v, dict):
                    out.append({"key": k, **v})
            return out
        # Suche und Filter wirken vor dem Kürzen – sonst fände man nur unter den 20 neuesten Einträgen etwas
        suche = str(params.get("suche") or "").strip().lower()[:200]
        n = 50 if suche else 20
        def passt(eintrag, felder=None) -> bool:
            if not suche:
                return True
            if isinstance(eintrag, dict) and felder:
                eintrag = [eintrag.get(f) for f in felder]
            try:
                return suche in json.dumps(eintrag, ensure_ascii=False, default=str).lower()
            except (TypeError, ValueError):
                return False
        def liste(k):                                    # fremdbeschreibbar: nur Listen von Objekten
            v = g(k, [])
            return [x for x in v if isinstance(x, dict) and passt(x)] if isinstance(v, list) else []
        einsichten = sorted([e for e in sammle("einsicht:", 200) if passt(e, ("text",))],
                            key=lambda e: -(e.get("stimmen") if isinstance(e.get("stimmen"), (int, float)) else 1))[:n]
        ziele = sammle("ziel:", 500)
        if params.get("ziele_archiv"):
            ziele += [{**z, "archiviert": True} for z in sammle("archiv:ziel:", 2000)]
        filter_ = params.get("ziele_filter")
        if filter_ in ("erreicht", "nicht_erreicht"):
            ziele = [z for z in ziele if (z.get("status") == "erreicht") == (filter_ == "erreicht")]
        if params.get("ziele_quelle") == "mensch":       # Aufträge des Menschen (Chat, „Ziel vorgeben“)
            ziele = [z for z in ziele if z.get("quelle") in ("mensch", "admin")]
        ziele = [z for z in ziele if passt(z, ZIEL_SUCHFELDER)]
        ziele = sorted(ziele, key=lambda z: -(z.get("erstellt") if isinstance(z.get("erstellt"), (int, float)) else 0))[:n]
        vorhaben = sorted([v for v in sammle("vorhaben:", 200) if passt(v)],
                          key=lambda v: (v.get("status") != "aktiv",
                                         -(v.get("erstellt") if isinstance(v.get("erstellt"), (int, float)) else 0)))[:n]
        evo = sorted([e for e in sammle("evo:strategie:", 200) if passt(e)],
                     key=lambda e: -(e.get("erstellt") if isinstance(e.get("erstellt"), (int, float)) else 0))[:15]
        return {"antrieb": g("selbst:antrieb"), "biografie": g("selbst:biografie"),
                "offene_fragen": g("selbst:offene_fragen"), "bilanz": g("selbst:bilanz"),
                "kalibrierung": g("selbst:kalibrierung"), "faehigkeiten": liste("selbst:faehigkeiten"),
                "einsichten": einsichten, "ziele": ziele, "evolution": evo, "suche": suche, "vorhaben": vorhaben,
                "arbeitsbereich": liste("selbst:arbeitsbereich"), "gedankenstrom": liste("selbst:gedankenstrom"),
                "aufmerksamkeit": g("selbst:aufmerksamkeit"), "metakognition": g("selbst:metakognition"),
                "vorhersage": g("selbst:vorhersage"), "indikatoren": g("selbst:indikatoren"),
                "indikatoren_verlauf": g("selbst:indikatoren_verlauf", []),
                "entwicklung": self._entwicklung_anzeige(), "moeglichkeiten": g("selbst:moeglichkeiten"),
                "innensicht": self._innensicht_anzeige(), "erziehung": self.erziehung.anzeige(10),
                "vertretung": self.vertretung.anzeige(10),
                "schlaf": {"stand": g("selbst:schlaf"), "verlauf": liste("selbst:schlaf_verlauf")[-14:],
                           "traeume": [t for _, t in self.store.mem_eintraege(SHARED, "traum:", 12) if isinstance(t, dict)]},
                "zahlen": self._gedaechtnis_zahlen(keys)}

    def _entwicklung_anzeige(self) -> dict | None:
        e = self.store.mem_get(SHARED, "selbst:entwicklung")
        if not isinstance(e, dict):
            return None
        intern = e.get("intern") if isinstance(e.get("intern"), dict) else {}
        return {**{k: v for k, v in e.items() if k != "intern"},
                "erinnerungen": (intern.get("erinnerungen") or [])[-10:], "fehler": self.entwicklung.fehler}

    def _innensicht_anzeige(self) -> dict | None:
        i = self.store.mem_get(SHARED, "selbst:innensicht")
        i = {k: v for k, v in (i if isinstance(i, dict) else {}).items()
             if k not in ("affekt_verlauf", "kohaerenz_paare", "wahrnehmung_offen", "introspektion_laeufe")}
        return {**i, "status": self.innensicht.status()}

    async def _a_innensicht(self, ctx, params):
        """Innensicht-Kern: Zustand, oder von Hand ``art`` = lesen | introspektion | konsolidieren anstoßen."""
        art = (params or {}).get("art")
        if art:
            if not self.innensicht.bereit():
                raise RpcError(-32000, "Innensicht ist aus oder noch nicht eingerichtet")
            if art == "lesen":
                await self.innensicht.lesen()
            elif art == "introspektion":
                await self.innensicht.introspektion()
            elif art == "konsolidieren":
                if await self.innensicht.konsolidieren() is None:
                    raise RpcError(-32000, "Zu wenig neue eigene Erfahrung für eine Konsolidierung")
            else:
                raise RpcError(-32602, "art: lesen, introspektion oder konsolidieren")
        return self._innensicht_anzeige()

    async def _a_erziehung(self, ctx, params):
        """KI-Erzieher: Status und letzte Sitzungen; ``starten: true`` beginnt sofort eine Sitzung (auch wenn er aus
        ist oder die Tagesgrenze erreicht ist – nur nicht, wenn schon eine läuft, das LLM aus ist oder das Kontingent
        knapp). Die Sitzung läuft im Hintergrund weiter."""
        if (params or {}).get("starten") or (params or {}).get("wiederholen"):
            alt = None
            if (params or {}).get("wiederholen"):              # abgebrochene Sitzung: dieselbe Stufe noch einmal
                try:
                    alt = self.erziehung.wiederholbar(str(params["wiederholen"]))
                    self.erziehung.stufe_von(alt)
                except (ValueError, RuntimeError) as exc:
                    raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc
            if (grund := self.erziehung.grund_gegen_sitzung(von_hand=True)):
                raise RpcError(-32000, grund)
            self.erziehung.von_hand(alt)
            await asyncio.sleep(0)
        return self.erziehung.anzeige(int((params or {}).get("n") or 20))

    async def _a_vertretung(self, ctx, params):
        """Vertretung des Menschen: Stand, Fragen an dich, Gespräche; ``starten``/``wiederholen`` beginnt jetzt eines (im Hintergrund)."""
        p = params or {}
        if p.get("starten") or p.get("wiederholen"):
            if (grund := self.vertretung.grund_gegen_sitzung(von_hand=True)):
                raise RpcError(protocol.CONTROLLER_ERROR, grund)
            try:
                self.vertretung.von_hand(str(p["wiederholen"]) if p.get("wiederholen") else None)
            except VertretungFehler as exc:
                raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc
            await asyncio.sleep(0)
        return self.vertretung.anzeige(int(p.get("n") or 20))

    async def _a_vertretung_setzen(self, ctx, params):
        """Nur der Mensch: ``frage`` + ``text`` beantwortet eine offene Frage (geht als seine Nachricht an den Geist; leerer Text
        verwirft sie), ``sitzung`` + ``ts`` + ``so`` berichtigt eine Nachricht der Vertretung (leer: passte zu mir)."""
        try:
            if params.get("frage"):
                r = await self.vertretung.frage_beantworten(str(params["frage"]), params.get("text"))
                if r["text"]:
                    await self._a_events_publish(ctx, {"topic": "dialog.eingabe", "data": {"text": r["text"], "von": "mensch"}})
                return {"gesendet": bool(r["text"])}
            return self.vertretung.berichtigen(str(params.get("sitzung") or ""), params.get("ts"), params.get("so"))
        except VertretungFehler as exc:
            raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc

    async def _a_schule_liste(self, ctx, params):
        """Lernaufträge mit Prüfungen (Fragen, Musterlösungen, Antworten, Urteile) und Stand der Prüfungen."""
        return self.schule.anzeige()

    async def _a_schule_setzen(self, ctx, params):
        """Lernauftrag anlegen (ohne ``id``: ``art`` schwerpunkt|aufgabe, ``text``, ``kriterium``) oder ändern."""
        params = params or {}
        try:
            if not params.get("id"):
                return await self.schule.anlegen(params.get("art"), params.get("text"), params.get("kriterium") or "")
            aktiv = params.get("aktiv")
            return await self.schule.aendern(str(params["id"]), text=params.get("text"), kriterium=params.get("kriterium"),
                                             aktiv=None if aktiv is None else bool(aktiv))
        except SchulFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _a_schule_entfernen(self, ctx, params):
        """Lernauftrag archivieren (``archiv:schule:<id>``, behaltene zählen weiter für die Stufe)."""
        if not self.schule.entfernen(str((params or {}).get("id") or "")):
            raise RpcError(protocol.INVALID_PARAMS, "Lernauftrag nicht gefunden")
        return {"ok": True}

    async def _a_schule_pruefen(self, ctx, params):
        """Prüfung sofort im Hintergrund beginnen (unabhängig von Fälligkeit, Tageszeit und Tagesgrenze)."""
        aid = str((params or {}).get("id") or "")
        if not self.schule._get(aid):
            raise RpcError(protocol.INVALID_PARAMS, "Lernauftrag nicht gefunden")
        if (grund := self.schule.grund_gegen_pruefung(von_hand=True)):
            raise RpcError(-32000, grund)
        self.schule.von_hand(aid)
        await asyncio.sleep(0)
        return self.schule.status()

    async def _a_oberstufe_liste(self, ctx, params):
        """Stand der Oberstufe: kritisches Prüfen (Aufgaben mit Lösung), Facharbeiten mit Belegen und Gutachten."""
        return self.oberstufe.anzeige()

    async def _a_facharbeit_setzen(self, ctx, params):
        """Facharbeit vergeben: ``thema``, optional ``hinweis`` – oder ``wiederholen`` (id einer nicht abgegebenen bzw.
        nicht bestandenen). Der Geist bekommt ein Rechercheziel (Frist 7 Tage)."""
        try:
            if (params or {}).get("wiederholen"):             # dasselbe Thema noch einmal (nicht abgegeben/bestanden)
                return await self.oberstufe.facharbeit_wiederholen(str(params["wiederholen"]))
            return await self.oberstufe.facharbeit_anlegen((params or {}).get("thema"), (params or {}).get("hinweis") or "")
        except SchulFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _a_facharbeit_entfernen(self, ctx, params):
        if not self.oberstufe.facharbeit_entfernen(str((params or {}).get("id") or "")):
            raise RpcError(protocol.INVALID_PARAMS, "Facharbeit nicht gefunden")
        return {"ok": True}

    async def _a_oberstufe_starten(self, ctx, params):
        """Von Hand: ``art`` = kritik (eine Aufgabe stellen) oder bewerten (``id`` einer abgegebenen Facharbeit)."""
        art, fid = str((params or {}).get("art") or ""), str((params or {}).get("id") or "")
        if art not in ("kritik", "bewerten"):
            raise RpcError(protocol.INVALID_PARAMS, "art: kritik oder bewerten")
        if art == "bewerten" and (self.oberstufe._get(fid) or {}).get("status") not in ("abgegeben", "bewertet"):
            raise RpcError(protocol.INVALID_PARAMS, "Keine abgegebene Facharbeit")
        if (grund := self.schule.grund_gegen_pruefung(von_hand=True)):
            raise RpcError(-32000, grund)
        self.oberstufe.von_hand(art, fid)
        await asyncio.sleep(0)
        return self.oberstufe.anzeige()

    async def _a_entwicklung_pruefen(self, ctx, params):
        """Entwicklungsstufen sofort neu bewerten (sonst stündlich)."""
        return self._entwicklung_anzeige() if self.entwicklung.pruefen() else None

    @staticmethod
    def _gedaechtnis_zahlen(keys: list[str]) -> dict:
        return {"episoden": sum(k.startswith("ep:") for k in keys),
                "einsichten": sum(k.startswith("einsicht:") for k in keys),
                "ziele": sum(k.startswith("ziel:") for k in keys),
                "personen": sum(k.startswith("person:") for k in keys)}

    async def _a_dashboard(self, ctx, params):
        stunden = max(1, min(int(params.get("stunden", 24)), 24 * 30))
        g = lambda k, d=None: self.store.mem_get(SHARED, k, d)  # noqa: E731
        return {"jetzt": self.messwerte(), "reihen": self.store.reihen(time.time() - stunden * 3600),
                "indikatoren": g("selbst:indikatoren"), "indikatoren_verlauf": g("selbst:indikatoren_verlauf", []),
                "antrieb": g("selbst:antrieb"), "pause": self.pause,
                "aufmerksamkeit": g("selbst:aufmerksamkeit"), "metakognition": g("selbst:metakognition"),
                "vorhersage": g("selbst:vorhersage"), "zahlen": self._gedaechtnis_zahlen(self.store.mem_keys(SHARED)),
                "uebersicht": uebersicht.daten(self.store, vorgaben_liste=self.vorgaben.liste(),
                                               freigaben=len(self.approvals.pending()), fragen=len(self.vertretung.offene_fragen()),
                                               schulauftraege=len(self.schule.auftraege(nur_aktiv=True)))}

    async def _a_anordnung_setzen(self, ctx, params):
        """Reihenfolge der Dashboard-Kacheln bzw. volle Breite speichern – gilt für jeden Browser und im ganzen Verbund."""
        try:
            return await asyncio.to_thread(self.anordnung.setzen, params, self.cfg.name)
        except ValueError as exc:
            raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc

    async def _a_vorhaben_wiederholen(self, ctx, params):
        """Ein aufgegebenes Vorhaben wieder aufnehmen (nur der Mensch); neugier legt den nächsten Meilenstein an."""
        try:
            r = uebersicht.wiederholen(self.store, str(params.get("key") or ""))
        except ValueError as exc:
            raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc
        await self.events.publish("vorhaben.wiederholt", r, von="admin")
        return r

    async def _a_geist_cleanup(self, ctx, params):
        """Gedächtnis aufräumen: Ziele bestimmter Herkunft (außer erreichten) und überzählige
        Einsichten nach ``archiv:`` verschieben – nichts wird gelöscht."""
        quellen = set(params.get("ziele_quellen") or [])
        max_einsichten = int(params.get("einsichten_max", 60))
        def archiv(k):
            v = self.store.mem_get(SHARED, k)
            self.store.mem_set(SHARED, f"archiv:{k}", v)
            self.store.mem_delete(SHARED, k)
        ziele = 0
        for k in self.store.mem_keys(SHARED, "ziel:"):
            z = self.store.mem_get(SHARED, k)
            if isinstance(z, dict) and z.get("quelle") in quellen and z.get("status") != "erreicht":
                archiv(k)
                ziele += 1
        eins = []
        for k in self.store.mem_keys(SHARED, "einsicht:"):
            e = self.store.mem_get(SHARED, k)
            if isinstance(e, dict):
                eins.append((e.get("stimmen", 1), e.get("geaendert", 0), k))
        eins.sort(reverse=True)
        for _, _, k in eins[max_einsichten:]:
            archiv(k)
        return {"ziele_archiviert": ziele, "einsichten_archiviert": max(0, len(eins) - max_einsichten)}

    async def _a_geist_ziel(self, ctx, params):
        """Ein Ziel von außen vorgeben (wie neugier es selbst täte) – oder mit ``wiederholen`` ein gescheitertes noch
        einmal (neues Ziel von dir mit demselben Text; das alte bleibt mit ``wiederholt_durch`` stehen)."""
        import uuid
        if params.get("wiederholen"):
            try:
                r = uebersicht.ziel_wiederholen(self.store, str(params["wiederholen"]))
            except ValueError as exc:
                raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc
            await self.events.publish("ziel.neu", {"key": r["key"], "text": r["text"]}, von="admin")
            return r
        text = str(params.get("text") or "").strip()
        if not text:
            raise RpcError(protocol.INVALID_PARAMS, "text fehlt")
        key = f"ziel:{uuid.uuid4().hex[:10]}"
        self.store.mem_set(SHARED, key, {"text": text[:1000], "kategorie": str(params.get("kategorie") or "vorgabe"),
                                         "status": "offen", "erstellt": time.time(), "quelle": "mensch",
                                         "ergebnis": None})
        if params.get("zuerst") is True:
            self.prioritaeten.setzen(key, zuerst=True)
        await self._aufgabe_melden(key)
        return {"key": key}

    async def _aufgabe_melden(self, key: str):
        """Der Geist soll sich die Aufgabe gleich ansehen – es sei denn, sie ruht oder wartet auf etwas."""
        a = self.prioritaeten.finde(key)
        ziel = (a.get("ziel") or (a["key"] if a["art"] == "ziel" else None)) if a else None
        if ziel and not a["pausiert"] and not (a["wartet"] and a["wartet"]["bis"] > time.time()):
            await self.events.publish("ziel.neu", {"key": ziel, "text": a["text"], "gewicht": a["gewicht"]}, von="admin")

    async def _a_aufgaben(self, ctx, params):
        """Prioritätenliste und was gerade vor dem LLM-Kontingent wartet."""
        st = self.llm.status()
        return {"aufgaben": self.prioritaeten.liste(), "jetzt": time.time(),
                "llm": {k: st.get(k) for k in ("schlange", "sperre", "eingeschaltet", "gewartet")}}

    async def _a_aufgabe_setzen(self, ctx, params):
        wie = {k: params[k] for k in ("gewicht", "vor", "nach", "pausiert") if params.get(k) is not None}
        wie.update({k: True for k in ("zuerst", "automatisch") if params.get(k) is True})
        if not wie:
            raise RpcError(protocol.INVALID_PARAMS, "nichts zu ändern (zuerst, vor, nach, gewicht, automatisch oder pausiert)")
        key = str(params.get("key") or "")
        try:
            r = self.prioritaeten.setzen(key, von="mensch", grund=str(params.get("grund") or ""), **wie)
        except PrioritaetFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        if wie.get("zuerst") or wie.get("pausiert") is False:
            await self._aufgabe_melden(key)
        return r

    async def _a_aufgabe_streichen(self, ctx, params):
        try:
            return self.prioritaeten.streichen(str(params.get("key") or ""))
        except PrioritaetFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _a_vorgaben(self, ctx, params):
        return self.vorgaben.liste(str(params.get("suche") or "")[:200])

    async def _a_vorgabe_setzen(self, ctx, params):
        """Vorgabe anlegen (ohne ``id``) oder Text bzw. ``aktiv`` ändern."""
        try:
            if not params.get("id"):
                return self.vorgaben.anlegen(params.get("text"), quelle="oberflaeche")
            aktiv = params.get("aktiv")
            return self.vorgaben.aendern(str(params["id"]), text=params.get("text"),
                                         aktiv=None if aktiv is None else bool(aktiv))
        except VorgabeFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _a_einbettung(self, ctx, params):
        """Stand der semantischen Gedächtnissuche (Modell, Anzahl Vektoren, Fehler)."""
        return self.einbettung.status()

    async def _a_vorgaben_pruefen(self, ctx, params):
        """Erfüllungsstand jetzt prüfen (ohne 30-Minuten-Abstand)."""
        try:
            return await self.vorgaben.bewerten(self.llm, self._vorgaben_dialog(), erzwingen=True)
        except LLMError as exc:
            raise RpcError(protocol.CONTROLLER_ERROR, f"LLM nicht verfügbar: {exc}") from exc

    async def _a_vorgabe_entfernen(self, ctx, params):
        try:
            return self.vorgaben.entfernen(str(params.get("id") or ""))
        except VorgabeFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _a_fg_pending(self, ctx, params):
        return self.approvals.pending()

    async def _a_fg_list(self, ctx, params):
        return self.approvals.recent(int(params.get("limit", 100)))

    async def _a_fg_decide(self, ctx, params):
        try:
            return await self.approvals.decide(int(params.get("id") or 0), bool(params.get("erlaubt")),
                                               str(params.get("notiz") or ""))
        except (KeyError, ValueError) as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _a_logs(self, ctx, params):
        try:
            return {"log": self.sandbox.tail_log(params.get("name", ""), int(params.get("lines", 100)))}
        except SandboxError as exc:
            raise _err(exc) from exc

    async def _a_llm(self, ctx, params):
        return self.llm.status()

    async def _a_llm_test(self, ctx, params):
        """``rolle`` (default/fallback): genau dieses LLM; ohne Angabe das, das gerade an der Reihe ist."""
        prompt, rolle = str(params.get("prompt") or "Antworte nur mit: OK"), params.get("rolle")
        if rolle not in (None, "default", "fallback"):
            raise RpcError(protocol.INVALID_PARAMS, "rolle: default oder fallback")
        try:
            r = await self.llm.testen(rolle, prompt, params.get("max_tokens")) if rolle else await self.llm.chat([{"role": "user", "content": prompt}], max_tokens=params.get("max_tokens"),
                                    wer="Verbindungstest")
        except (LLMError, ValueError) as exc:
            raise _err(exc, protocol.UPSTREAM_ERROR) from exc
        return {"antwort": r["content"].strip(), "usage": r["usage"], "stop_reason": r["stop_reason"],
                "llm": r.get("llm"), "model": r.get("model")}

    async def _a_llm_models(self, ctx, params):
        try:
            return await self.llm.models(str(params.get("rolle") or "default"))
        except LLMError as exc:
            raise _err(exc) from exc

    async def _a_audit(self, ctx, params):
        try:
            return self.audit.tail(params.get("table", "ipc_log"), int(params.get("limit", 50)))
        except ValueError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    # Git
    def _git_ready(self):
        if grund := self.mount.start_block_reason():
            raise RpcError(protocol.CONTROLLER_ERROR, grund)

    async def _a_git_status(self, ctx, params):
        self._git_ready()
        await self.git.init()
        return await self.git.status()

    async def _a_git_commit(self, ctx, params):
        """Commit von life-space/; mit ``gedaechtnis`` (Standard) wird der Lernstand – das
        Gedächtnis der Skripte – daneben gesichert. Hat sich nur der Lernstand geändert, entsteht
        ein Commit ohne Dateiänderung."""
        self._git_ready()
        mit_gedaechtnis = params.get("gedaechtnis", True) is not False
        tmp = None
        try:
            leer = False
            if mit_gedaechtnis:
                leer = self.lernstaende.geaendert()
                tmp, kennung = await asyncio.to_thread(self.lernstaende.vorbereiten)
            r = await self.git.commit(str(params.get("nachricht") or ""), leer_erlaubt=leer)
            if tmp and r.get("commit"):
                r["gedaechtnis"] = await asyncio.to_thread(self.lernstaende.festlegen, tmp, kennung, r["commit"])
                tmp = None
            return r
        except (GitError, LernstandError, OSError, sqlite3.Error) as exc:
            raise _err(exc) from exc
        finally:
            if tmp:
                self.lernstaende.verwerfen(tmp)

    async def _a_git_log(self, ctx, params):
        self._git_ready()
        eintraege = await self.git.log(int(params.get("limit", 20)))
        for e in eintraege:
            e["gedaechtnis"] = self.lernstaende.hat(e["commit"])
        return eintraege

    async def _a_git_diff(self, ctx, params):
        self._git_ready()
        try:
            return {"diff": await self.git.diff(params.get("commit") or None)}
        except GitError as exc:
            raise _err(exc) from exc

    async def _a_git_rollback(self, ctx, params):
        self._git_ready()
        if self.sandbox.any_running():
            raise RpcError(protocol.CONTROLLER_ERROR, "Rollback nur, wenn kein Skript läuft")
        mit_gedaechtnis = bool(params.get("gedaechtnis"))
        try:
            h = await self.git.resolve(str(params.get("commit") or ""))
            if mit_gedaechtnis and not self.lernstaende.hat(h):
                raise LernstandError(f"Zu Commit {h[:10]} gibt es keinen gesicherten Lernstand")
            r = await self.git.rollback(h, bool(params.get("verwerfen")))
            if mit_gedaechtnis:
                r["gedaechtnis"] = await asyncio.to_thread(self.lernstaende.wiederherstellen, h)
            return r
        except (GitError, LernstandError, OSError, sqlite3.Error) as exc:
            raise _err(exc) from exc

    # Netzlaufwerk
    async def _a_mount_status(self, ctx, params):
        return self.mount.status()

    async def _a_mount(self, ctx, params):
        try:
            st = await self.mount.mount()
        except MountError as exc:
            raise _err(exc) from exc
        self.sandbox.init_life_space()
        await self.git.init()
        return st

    async def _a_umount(self, ctx, params):
        if self.sandbox.any_running():
            raise RpcError(protocol.CONTROLLER_ERROR, "Aushängen nur, wenn kein Skript läuft")
        try:
            return await self.mount.umount()
        except MountError as exc:
            raise _err(exc) from exc

    # Selbstoptimierung, Ereignisse, Gedächtnis
    async def _a_opt_list(self, ctx, params):
        return self.store.opt_list(params.get("skript") or None, int(params.get("limit", 100)))

    async def _a_opt_restore(self, ctx, params):
        try:
            opt = self.store.opt_get(int(params.get("id") or 0))
            if opt and opt["status"] == "archiviert":            # archiviertes Skript zurückholen
                zurueckholen(self.cfg, self.store, opt)
                self.store.opt_update(opt["id"], status="zurueckgenommen", grund="Manuell zurückgeholt")
                await self.events.publish("skript.zurueckgeholt", {"name": opt["script"]}, von="controller")
                return {"id": opt["id"], "skript": opt["script"], "status": "zurueckgenommen"}
            return await self.optimizer.restore(int(params.get("id") or 0), "Manuell zurückgenommen")
        except (OptimizerError, LebenszyklusFehler, ValueError) as exc:
            raise _err(exc) from exc

    async def _a_lz_pruefen(self, ctx, params):
        """Lebenszyklus der selbst entwickelten Skripte: Stand und (mit ``jetzt``) sofort eine Prüfrunde."""
        aenderungen = await self.lebenszyklus.pruefen() if params.get("jetzt") else []
        return {"aenderungen": aenderungen, "stand": self.store.lz_alle()}

    async def _a_dialog_verlauf(self, ctx, params):
        return self.store.dialog_ordnen(self.store.dialog(int(params.get("limit", self.store.DIALOG_MAX))))

    async def _a_dialog_loeschen(self, ctx, params):
        """Eintrag aus dem Gesprächsverlauf der Oberfläche entfernen (das Gedächtnis des Geistes bleibt)."""
        try:
            ok = self.store.dialog_loeschen(params.get("id"), bool(params.get("nur_frage")),
                                            self.cfg.data_dir / "dialog-bilder")
        except StoreError as exc:
            raise _err(exc) from exc
        if not ok:
            raise _err(StoreError("Eintrag nicht gefunden"))
        return {"geloescht": params.get("id")}

    async def _a_gespraech_messung(self, ctx, params):
        """Ziel 1: Stand je Kriterium und die letzten Stimmurteile."""
        n, quote = bezug(self.entwicklung.daten(self.entwicklung.zustand())["dialog_proben"])
        passend = {"anzahl": n, "stand": f"{quote * 100:.0f} %" if n else "noch nichts gemessen", "mindestens": BEZUG_MIN,
                   "ziel": f"mindestens {BEZUG_QUOTE * 100:.0f} %", "erfuellt": None if n < BEZUG_MIN else quote >= BEZUG_QUOTE}
        b = self.hardware.browser
        return await asyncio.to_thread(self.messung.stand, passend, b.gespraech_seit if b.gespraech else 0.0)

    async def _a_gespraech_berichtigen(self, ctx, params):
        if not isinstance(params.get("ich"), bool) or not self.messung.berichtigen(params.get("nr"), params["ich"]):
            raise _err(StoreError("Eintrag nicht gefunden"))
        return {"nr": params["nr"], "ich": params["ich"]}

    # Leinwände (controller/leinwand.py): Skripte zeichnen, die Oberfläche zeigt sie isoliert an
    def _lw(self, fn, *args):
        try:
            return fn(*args)
        except (StoreError, TypeError, ValueError) as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    def _lw_vorhanden(self, lid) -> dict:
        info = self._lw(self.store.leinwand, lid)
        if info is None:
            raise RpcError(protocol.INVALID_PARAMS, f"Unbekannte Leinwand: {lid}")
        return info

    async def _lw_erstellen(self, ctx, params):
        """Neue Leinwand (HTML-Dokument); erscheint im Chat, wenn ihre ID in ``dialog.antwort`` unter
        ``leinwaende`` steht. ``ersetzt``: ID einer eigenen Leinwand, deren neue Fassung dies ist,
        ``zustand_uebernehmen``: mit deren gespeichertem Zustand beginnen."""
        lid = self._lw(self.store.leinwand_anlegen, (ctx.script or "").split("@")[0] or None,
                       str(params.get("titel") or ""), str(params.get("schnittstelle") or ""), params.get("html"),
                       params.get("ersetzt") or None, params.get("zustand_uebernehmen") is True)
        return {"id": lid, "url": f"/api/leinwand/{lid}"}

    async def _lw_senden(self, ctx, params):
        """Nachricht an eine Leinwand (z. B. eigener Spielzug); die Oberfläche stellt sie zu."""
        lid = params.get("id")
        self._lw_vorhanden(lid)
        return {"seq": self._lw(self.store.leinwand_nachricht, lid, params.get("nachricht"))}

    async def _lw_lesen(self, ctx, params):
        info = self._lw_vorhanden(params.get("id"))
        if params.get("mit_html"):
            info = self._lw(self.store.leinwand, info["id"], True)
        nach = self._lw(int, params.get("nach") or 0)
        info["nachrichten"] = self.store.leinwand_nachrichten(info["id"], max(0, nach))[-20:]
        return info

    async def _a_lw_laden(self, ctx, params):
        info = self._lw_vorhanden(params.get("id"))
        return {"id": info["id"], "titel": info["titel"], "zustand": info["zustand"], "seq": info["zustand_seq"],
                "fehler": info["fehler"], "ersetzt": info["ersetzt"], "ersetzt_durch": info["ersetzt_durch"],
                "nachrichten": self.store.leinwand_nachrichten(info["id"], info["zustand_seq"])}

    async def _a_lw_nachrichten(self, ctx, params):
        """``nach: {id: seq}`` → neue Nachrichten je Leinwand (Abgleich der angezeigten Leinwände)."""
        nach = params.get("nach")
        if not isinstance(nach, dict):
            raise RpcError(protocol.INVALID_PARAMS, "nach: {id: seq} erwartet")
        out = {}
        for lid, seq in list(nach.items())[:50]:
            try:
                neu = self.store.leinwand_nachrichten(lid, int(seq or 0), 100)
            except (StoreError, TypeError, ValueError):
                continue
            if neu:
                out[lid] = neu
        return out

    async def _a_lw_zustand(self, ctx, params):
        try:
            seq = int(params.get("seq") or 0)
        except (TypeError, ValueError) as exc:
            raise RpcError(protocol.INVALID_PARAMS, "seq muss eine Zahl sein") from exc
        return {"gespeichert": self._lw(self.store.leinwand_zustand, params.get("id"), params.get("zustand"), seq)}

    async def _a_lw_fehler(self, ctx, params):
        return {"gespeichert": self._lw(self.store.leinwand_fehler, params.get("id"), str(params.get("text") or ""))}

    async def _a_events_recent(self, ctx, params):
        return list(self.events.recent)[-int(params.get("limit", 100)):][::-1]

    async def _freigabe_bestaetigt(self, text: str):
        await self.events.publish("dialog.antwort", {"text": "Danke, ist notiert.", "an": "mensch",
                                                     "anteil_geist": None}, von="controller")

    async def _a_events_publish(self, ctx, params):
        data = params.get("data")
        if params.get("topic") == "dialog.eingabe":
            # Chat aus der Oberfläche: Mensch ist da; „ja“/„nein“ auf eine offene Freigabefrage entscheidet sie
            self.approvals.kontakt()
            text = str((data or {}).get("text") or "") if isinstance(data, dict) else ""
            if await self.approvals.antwort_aus_text(text, "Chat"):
                data = {**data, "freigabe_antwort": True}        # Geist beantwortet das nicht noch einmal
                ev = await self.events.publish("dialog.eingabe", data, von="admin")
                await self._freigabe_bestaetigt(text)
                return {"zugestellt": ev["zugestellt"]}
        elif params.get("topic") == "leinwand.eingabe":
            self.approvals.kontakt()             # Mensch bedient eine Leinwand: da, aber kein Gespräch (nie im Dialog)
        try:
            ev = await self.events.publish(params.get("topic"), data, von="admin")
        except EventError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        return {"zugestellt": ev["zugestellt"]}

    async def _a_mem_overview(self, ctx, params):
        return self.store.mem_overview()

    async def _a_run_schedule(self, ctx, params):
        when = datetime.fromisoformat(params["zeit"]) if params.get("zeit") else datetime.now()
        return {"gestartet": await self.run_schedule(when.replace(second=0, microsecond=0))}

    # Internet
    async def _a_inet_status(self, ctx, params):
        st = self.internet.status()
        if st["netzfilter"].get("filter") == "an":
            st["netzfilter"] = {**st["netzfilter"], "bedarf": await netz.bedarf(self.cfg)}
        return st

    async def _a_netz_ziele(self, ctx, params):
        """Freigaben des Netzfilters im internen Netz ersetzen; es entscheidet der Root-Prozess anhand des Passworts."""
        try:
            return await netz.filter_aendern({"aktion": "ziele", "ziele": params.get("ziele"), "passwort": params.get("passwort")})
        except netz.FilterFehler as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _a_inet_history(self, ctx, params):
        return self.internet.history(int(params.get("limit", 200)), params.get("status") or None,
                                     params.get("skript") or None, params.get("suche") or None)

    async def _a_inet_verdicts(self, ctx, params):
        return self.internet.verdicts(int(params.get("limit", 500)))

    async def _a_inet_set_verdict(self, ctx, params):
        domain = str(params.get("domain") or "").strip().lower()
        urteil = params.get("urteil")
        if not domain:
            raise RpcError(protocol.INVALID_PARAMS, "domain fehlt")
        if urteil in (None, "", "entfernen"):
            return {"entfernt": self.internet.verdict_delete(domain)}
        if urteil not in ("erlaubt", "blockiert"):
            raise RpcError(protocol.INVALID_PARAMS, "urteil muss erlaubt, blockiert oder leer sein")
        self.internet.verdict_set(domain, urteil, "manuell", str(params.get("begruendung") or "Manuell festgelegt"))
        return {"domain": domain, "urteil": urteil}

    async def _a_inet_check(self, ctx, params):
        from .internet import domain_of
        try:      # Prüfung aus der Oberfläche: nur nachsehen, keine Freigabe-Anfrage auslösen
            return await self.internet._check(domain_of(str(params.get("url") or "")))
        except InternetError as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc

    async def _a_inet_update(self, ctx, params):
        return await self.internet.update_lists(force=True)

    # Konfiguration
    async def _a_config_get(self, ctx, params):
        return settings.current(self.cfg)

    async def _a_config_set(self, ctx, params):
        try:
            (new_llm, new_fb, new_nl, new_inet, new_hw, new_fg, new_up, new_gs, new_sb, new_si, new_herkunft, new_name,
             new_verbund) = settings.save(self.cfg, params)
        except (ValueError, TypeError) as exc:
            raise _err(exc, protocol.INVALID_PARAMS) from exc
        if (new_llm, new_fb) != (self.cfg.llm, self.cfg.llm_fallback):
            # Nur bei geänderter LLM-Konfiguration neu aufbauen – und den alten Dienst erst schließen,
            # wenn laufende (oft minutenlange) Aufrufe fertig sein können.
            old_llm = self.llm
            self.llm = LLMService(new_llm, new_fb)
            self.llm.uebernehmen(old_llm)

            async def spaeter_schliessen():
                try:
                    await asyncio.sleep(900)
                finally:                         # auch beim Beenden des Controllers (``_aufgaben_beenden``)
                    await old_llm.close()
            self._tasks.append(asyncio.create_task(spaeter_schliessen(), name="alten-llm-dienst-schliessen"))
        self.cfg.llm = new_llm
        self.cfg.llm_fallback = new_fb
        self.internet.llm = self.erziehung.llm = self.vertretung.llm = self.schule.llm = self.verbundpruefung.llm = self.llm   # nie den alten Dienst behalten
        listen_neu = list(new_inet.blocklisten) != list(self.cfg.internet.blocklisten)
        eingeschaltet = new_inet.aktiv and not self.cfg.internet.aktiv
        self.cfg.internet = new_inet
        self.internet.konfigurieren(new_inet)
        if listen_neu:                       # geänderte Blocklisten sofort wirksam, nicht erst nach Stunden
            await self.internet.listen_laden()
        if listen_neu or eingeschaltet:      # fehlende oder veraltete Listen gleich holen
            self.internet.listen_geaendert.set()
        self.cfg.aktualisierung = new_up
        self.updater.cfg = new_up
        self.cfg.freigabe = new_fg
        self.approvals.cfg = new_fg
        self.cfg.geist = new_gs
        self.cfg.sandbox = new_sb            # Limits gelten für jeden folgenden Start (laufende Skripte behalten ihre)
        self.cfg.sicherung = new_si
        self.cfg.name = new_name
        self.cfg.name_herkunft = new_herkunft
        self.cfg.verbund = new_verbund
        self.cfg.hardware = new_hw
        await self.hardware.reconfigure(new_hw)
        self.cfg.netzlaufwerk = new_nl
        self.mount.cfg = new_nl
        if new_nl.aktiv and not any(t.get_name() == "mount-watch" for t in self._tasks):
            t = asyncio.create_task(self._watch_mount(), name="mount-watch")
            self._tasks.append(t)
        return settings.current(self.cfg)
