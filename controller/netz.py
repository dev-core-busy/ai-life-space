"""Interne Adressen: Skripte erreichen über den Proxy nur das öffentliche Internet (0.11.48).

Ein befallenes Skript soll weder den Rechner noch das Netz dahinter absuchen können. Gesperrt ist jede Adresse, die nicht
öffentlich ist (privat, Loopback, Link-Local, Tailnet/CGNAT, Multicast …), dazu ``gesperrte_netze`` aus der Konfiguration
und ``LIFESPACE_NETZ_GESPERRT`` aus der Umgebung – manche Firmennetze benutzen intern öffentliche Adressbereiche, das
kann der Controller nicht selbst erkennen. Ausnahmen setzt nur der Mensch (``interne_ausnahmen``).

Geprüft wird die Adresse, zu der WIRKLICH verbunden wird (``GeprueftesNetz`` löst den Namen selbst auf und verbindet zur
geprüften Adresse) – ein Name, der bei der Prüfung noch öffentlich und beim Verbinden schon intern auflöst, nützt nichts.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

import httpcore
import httpx

STATUS = Path("/run/ai-life-space-netz/status.json")       # schreibt nur der Root-Prozess des Netzfilters
NAT64 = ipaddress.ip_network("64:ff9b::/96")


class InternGesperrt(Exception):
    def __init__(self, host: str, ip: str):
        super().__init__(f"{host} ({ip}) liegt im internen Netz – dorthin dürfen Skripte nicht. Ausnahmen setzt nur der "
                         "Mensch (Konfiguration → Internet)")
        self.host, self.ip = host, ip


def liste(wert) -> list[str]:
    """Liste oder Text (je Zeile bzw. durch Komma getrennt) → bereinigte Liste."""
    teile = re.split(r"[\s,]+", wert) if isinstance(wert, str) else list(wert or [])
    return [str(t).strip() for t in teile if str(t).strip()]


def netze(eintraege) -> list:
    try:
        return [ipaddress.ip_network(e, strict=False) for e in liste(eintraege)]
    except ValueError as exc:
        raise ValueError(f"Ungültiges Netz: {exc} – erwartet z. B. 10.1.0.0/16") from exc


def ausnahmen(eintraege) -> tuple[set[str], list]:
    """Rechnernamen und Netze/Adressen getrennt."""
    namen, bereiche = set(), []
    for e in liste(eintraege):
        try:
            bereiche.append(ipaddress.ip_network(e, strict=False))
        except ValueError:
            if not re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.\-]*[A-Za-z0-9])?", e):
                raise ValueError(f"Ungültige Ausnahme {e!r} – erwartet Rechnername, Adresse oder Netz") from None
            namen.add(e.lower())
    return namen, bereiche


def _in(ip, bereiche) -> bool:
    return any(ip.version == n.version and ip in n for n in bereiche)


def _kern(ip):
    """In IPv6 verpackte IPv4-Adresse auspacken (gemappt, 6to4, NAT64) – sonst käme man so an internen Zielen vorbei."""
    if ip.version == 6:
        if (v4 := ip.ipv4_mapped or ip.sixtofour):
            return v4
        if ip in NAT64:
            return ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
    return ip


def ist_intern(adresse: str, gesperrt=()) -> bool:
    ip = _kern(ipaddress.ip_address(adresse.split("%")[0]))
    return not ip.is_global or ip.is_multicast or _in(ip, gesperrt)


class Waechter:
    def __init__(self, gesperrte_netze=(), interne_ausnahmen=()):
        self.gesperrt = netze(gesperrte_netze) + netze(os.environ.get("LIFESPACE_NETZ_GESPERRT", ""))
        self.namen, self.bereiche = ausnahmen(interne_ausnahmen)

    async def adressen(self, host: str, port: int) -> list[str]:
        """Aufgelöste Adressen, sofern ALLE erlaubt sind; sonst ``InternGesperrt``. ``OSError``, wenn unbekannt."""
        host = host.strip("[]")
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(str(i[4][0]) for i in infos))
        if host.lower().rstrip(".") in self.namen:
            return ips
        for ip in ips:
            if ist_intern(ip, self.gesperrt) and not _in(ipaddress.ip_address(ip.split("%")[0]), self.bereiche):
                raise InternGesperrt(host, ip)
        return ips


def filter_stand() -> dict:
    """Zustand des Netzfilters im Container (``scripts/netz-start.py``); ohne Filter ``{"filter": "aus"}``."""
    try:
        stand = json.loads(STATUS.read_text())
        return stand if isinstance(stand, dict) else {"filter": "aus"}
    except (OSError, ValueError):
        return {"filter": "aus"}


async def filter_hinweis(url: str) -> str:
    """Satz für Fehlermeldungen, wenn der Netzfilter dieses Ziel sperrt – sonst sieht man nur „No route to host“."""
    stand = filter_stand()
    if stand.get("filter") != "an":
        return ""
    try:
        u = urlsplit(url)
        host, port = u.hostname or "", u.port or (443 if u.scheme in ("https", "wss") else 80)
        infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        frei = [(ipaddress.ip_network(n), p) for n, p in stand.get("adressen", [])]
        gesperrt = Waechter().gesperrt
        for ip in {ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos}:
            if not ip.is_loopback and ist_intern(str(ip), gesperrt) and not any(
                    ip.version == n.version and ip in n and p in (0, port) for n, p in frei):
                return (f" – der Netzfilter des Containers sperrt {host} (internes Netz). Freigeben: in .env "
                        f"LIFESPACE_NETZ_ERLAUBT um {host}:{port} ergänzen, dann „docker compose up -d“")
    except (OSError, ValueError, TypeError):
        pass
    return ""


class GeprueftesNetz(httpcore.AsyncNetworkBackend):
    """Verbindet nur zu geprüften Adressen (TLS prüft weiter den Namen, den kennt httpcore aus der Adresse)."""

    def __init__(self, waechter: Waechter):
        self.waechter, self.innen = waechter, httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            ips = await asyncio.wait_for(self.waechter.adressen(host, port), timeout)
        except asyncio.TimeoutError as exc:
            raise httpcore.ConnectTimeout(f"{host}: Namensauflösung dauert zu lange") from exc
        except OSError as exc:
            raise httpcore.ConnectError(f"{host}: {exc}") from exc
        fehler: Exception = httpcore.ConnectError(f"{host}: keine Adresse")
        for ip in ips:
            try:
                return await self.innen.connect_tcp(ip, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                fehler = exc
        raise fehler

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("Unix-Sockets sind hier nicht erlaubt")

    async def sleep(self, seconds):
        await asyncio.sleep(seconds)


def transport(waechter: Waechter) -> httpx.AsyncHTTPTransport:
    t = httpx.AsyncHTTPTransport()
    t._pool._network_backend = GeprueftesNetz(waechter)     # noqa: SLF001 – httpx reicht es nicht durch; Test prüft es
    return t
