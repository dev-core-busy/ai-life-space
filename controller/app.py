"""Controller: verbindet Sandbox, IPC, LLM, Pakete und Audit."""

from __future__ import annotations

import asyncio
import logging
import shutil
import signal

from lifespace import protocol

from . import __version__
from .audit import Audit
from .config import Config
from .ipc import CallContext, RpcError, RpcServer
from .llm import LLMError, LLMService, RateLimitExceeded
from .packages import PackageError, Packages
from .sandbox import SandboxError, SandboxManager

log = logging.getLogger("controller")


class Controller:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.audit = Audit(cfg.db_path)
        self.llm = LLMService(cfg.llm)
        self.packages = Packages(cfg.venv_dir)
        self.sandbox = SandboxManager(cfg)
        self.ipc = RpcServer(
            cfg.ipc_socket, self._script_methods(), mode=0o660,
            identify=self.sandbox.identify, allow_unidentified=cfg.allow_unidentified,
            audit=self.audit.ipc,
        )
        self.admin = RpcServer(cfg.admin_socket, self._admin_methods(), mode=0o600,
                               audit=lambda *a: self.audit.ipc("admin", *a[1:]))
        self._stop = asyncio.Event()

    # -- Lebenszyklus -------------------------------------------------------
    async def start(self):
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.ipc_dir.mkdir(parents=True, exist_ok=True)
        self.sandbox.init_life_space()
        await self.packages.ensure_venv()
        await self.ipc.start()
        await self.admin.start()
        log.info("Controller %s läuft. IPC: %s  Admin: %s", __version__, self.cfg.ipc_socket,
                 self.cfg.admin_socket)

    async def stop(self):
        await self.sandbox.stop_all()
        await self.ipc.close()
        await self.admin.close()
        await self.llm.close()
        self.audit.close()

    async def run_forever(self):
        await self.start()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, self._stop.set)
        try:
            await self._stop.wait()
        finally:
            log.info("Controller wird beendet")
            await self.stop()

    # -- Methoden für Skripte ----------------------------------------------
    def _script_methods(self):
        return {
            "ping": self._ping,
            "whoami": self._whoami,
            "llm.chat": self._llm_chat,
            "packages.install": self._packages_install,
            "packages.list": self._packages_list,
        }

    async def _ping(self, ctx: CallContext, params):
        return {"pong": True, "version": __version__}

    async def _whoami(self, ctx: CallContext, params):
        return {"script": ctx.script}

    async def _llm_chat(self, ctx: CallContext, params):
        stream = bool(params.get("stream"))

        async def on_delta(text: str):
            await ctx.notify("llm.delta", {"text": text})

        try:
            result = await self.llm.chat(params.get("messages"), params.get("tools"),
                                         params.get("max_tokens"), on_delta if stream else None)
        except ValueError as exc:
            raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc
        except RateLimitExceeded as exc:
            raise RpcError(protocol.RATE_LIMITED, str(exc)) from exc
        except LLMError as exc:
            raise RpcError(protocol.UPSTREAM_ERROR, str(exc)) from exc
        u = result["usage"]
        self.audit.llm_usage(ctx.script, u["input_tokens"], u["output_tokens"])
        return result

    async def _packages_install(self, ctx: CallContext, params):
        spec = params.get("spec", "")
        try:
            result = await self.packages.install(spec)
        except PackageError as exc:
            self.audit.package(ctx.script, str(spec), "error", str(exc))
            raise RpcError(protocol.CONTROLLER_ERROR, str(exc)) from exc
        self.audit.package(ctx.script, result["spec"], "ok", result["output"])
        return result

    async def _packages_list(self, ctx: CallContext, params):
        return await self.packages.list()

    # -- Verwaltung (Admin-Socket, nicht in der Sandbox) --------------------
    def _admin_methods(self):
        return {
            "controller.status": self._a_status,
            "script.list": self._a_list,
            "script.start": self._a_start,
            "script.stop": self._a_stop,
            "script.logs": self._a_logs,
            "llm.status": self._a_llm,
            "packages.install": self._packages_install,
            "packages.list": self._packages_list,
            "audit.tail": self._a_audit,
        }

    async def _a_status(self, ctx, params):
        return {
            "version": __version__,
            "life_space": str(self.cfg.life_space_dir),
            "data": str(self.cfg.data_dir),
            "ipc_socket": str(self.cfg.ipc_socket),
            "bwrap": shutil.which("bwrap") is not None,
            "llm": self.llm.status(),
            "scripts": self.sandbox.status(),
        }

    async def _a_list(self, ctx, params):
        return self.sandbox.status()

    async def _a_start(self, ctx, params):
        try:
            run = await self.sandbox.start(params.get("name", ""))
        except SandboxError as exc:
            raise RpcError(protocol.CONTROLLER_ERROR, str(exc)) from exc
        return {"name": run.name, "pid": run.proc.pid}

    async def _a_stop(self, ctx, params):
        try:
            run = await self.sandbox.stop(params.get("name", ""))
        except SandboxError as exc:
            raise RpcError(protocol.CONTROLLER_ERROR, str(exc)) from exc
        return {"name": run.name, "returncode": run.returncode}

    async def _a_logs(self, ctx, params):
        return {"log": self.sandbox.tail_log(params.get("name", ""), int(params.get("lines", 100)))}

    async def _a_llm(self, ctx, params):
        return self.llm.status()

    async def _a_audit(self, ctx, params):
        try:
            return self.audit.tail(params.get("table", "ipc_log"), int(params.get("limit", 50)))
        except ValueError as exc:
            raise RpcError(protocol.INVALID_PARAMS, str(exc)) from exc
