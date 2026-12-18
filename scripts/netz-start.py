#!/usr/bin/python3 -I
"""ai-life-space: setzt den Netzfilter des Containers und startet danach den Supervisor ohne das Recht, ihn zu ändern.

Installiert als /usr/local/sbin/ai-life-space-start (root), Aufruf nur durch das CMD des Images über sudo -n (0.11.50).
Ins Internet darf der Container, ins interne Netz nur zu freigegebenen Zielen – auch dann, wenn der Controller selbst
übernommen wurde:
  * Die Freigaben kommen aus der Umgebung des Containers (.env), nicht aus config/ – das kann der Controller beschreiben.
  * NET_ADMIN wird vor dem Start aus dem Bounding-Set entfernt, kein sudo holt es zurück.
  * Steht der Filter einmal, ändert ein zweiter Aufruf nichts mehr. Das ist nötig, weil Prozess 1 demselben Benutzer
    gehört wie der Controller und das Recht noch hat.
Ein eigener Root-Prozess (``waechter``, nur NET_ADMIN) löst die freigegebenen Namen regelmäßig neu auf und schreibt den
Zustand nach /run/ai-life-space-netz/status.json (für alle lesbar, nur für root schreibbar).

Umgebung:
  LIFESPACE_NETZFILTER      an (Standard) | aus
  LIFESPACE_NETZ_ERLAUBT    Ziele im internen Netz: name, adresse oder netz, jeweils wahlweise mit :port; [ipv6]:port
  LIFESPACE_NETZ_GESPERRT   zusätzliche Netze, falls das eigene Netz öffentliche Adressen benutzt
"""

import ipaddress
import json
import os
import pwd
import re
import socket
import subprocess
import sys
import time

SELBST = "/usr/local/sbin/ai-life-space-start"
STATUS = "/run/ai-life-space-netz/status.json"
TABELLE = "inet lifespace"
BENUTZER = "lifespace"
IMMER = ["searxng:8080"]                  # eigene Suchmaschine (Compose-Dienst)
SUCHE_S, OFFEN_S, VERGESSEN_S = 60, 5, 3600
GESPERRT = ["0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16",
            "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4",
            "::/96", "::ffff:0:0/96", "64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "fc00::/7", "fe80::/10", "fec0::/10", "ff00::/8"]


def teile(text):
    return [t for t in re.split(r"[\s,]+", text or "") if t]


def ziel(eintrag):
    """``name:443`` → (Netz oder Name, Port oder None). ``ValueError`` bei Unbrauchbarem."""
    m = re.fullmatch(r"\[([0-9A-Fa-f:.]+(?:/\d+)?)\](?::(\d+))?", eintrag)
    if not m:
        m = re.fullmatch(r"([^:]+)(?::(\d+))?", eintrag)
    was, port = (m[1], m[2]) if m else (eintrag, None)
    port = int(port) if port else None
    if port is not None and not 1 <= port <= 65535:
        raise ValueError(f"Ungültiger Port in {eintrag!r}")
    try:
        return ipaddress.ip_network(was, strict=False), port
    except ValueError:
        if re.fullmatch(r"(?!-)[A-Za-z0-9_.-]{1,253}", was) and not re.fullmatch(r"[0-9./]+", was):
            return was.lower(), port
    raise ValueError(f"Ungültiges Ziel {eintrag!r} – erwartet Name, Adresse oder Netz, wahlweise mit :port")


def dns_server(resolv):
    """DNS-Server, die der Container selbst fragt. ``host(…)`` fragt Docker vom Rechner aus, 127.x liegt im Container."""
    roh = re.findall(r"^\s*nameserver\s+(\S+)", resolv, re.M)
    for block in re.findall(r"ExtServers:\s*\[([^\]]*)\]", resolv):
        roh += [e for e in block.split() if not e.startswith("host(")]
    out = []
    for e in roh:
        try:
            ip = ipaddress.ip_address(e.split("%")[0])
        except ValueError:
            continue
        if not ip.is_loopback and ip not in out:
            out.append(ip)
    return out


def elemente(netze):
    return {v: ", ".join(str(n) for n in netze if n.version == v) for v in (4, 6)}


def regelwerk(gesperrt, dns):
    g, d = elemente(gesperrt), elemente([ipaddress.ip_network(i) for i in dns])
    z = [f"table {TABELLE} {{", "  counter abgewiesen { }"]
    for v in (4, 6):
        z += [f"  set ziel{v} {{ type ipv{v}_addr; flags interval; auto-merge; }}",
              f"  set zielport{v} {{ type ipv{v}_addr . inet_service; flags interval; }}",
              f"  set gesperrt{v} {{ type ipv{v}_addr; flags interval; auto-merge; elements = {{ {g[v]} }} }}"]
    z += ["  chain raus {", "    type filter hook output priority 0; policy accept;", '    oif "lo" accept',
          "    ct state established,related accept",
          "    icmpv6 type { nd-neighbor-solicit, nd-neighbor-advert, nd-router-solicit } accept"]
    z += [f"    {f} daddr {{ {d[v]} }} meta l4proto {{ tcp, udp }} th dport 53 accept"
          for v, f in ((4, "ip"), (6, "ip6")) if d[v]]
    for v, f in ((4, "ip"), (6, "ip6")):
        z += [f"    {f} daddr . tcp dport @zielport{v} accept", f"    {f} daddr @ziel{v} accept",
              f"    {f} daddr @gesperrt{v} counter name abgewiesen reject with icmpx admin-prohibited"]
    z += ["  }", "  chain rein {", "    type filter hook input priority 0; policy drop;", '    iif "lo" accept',
          "    ct state established,related accept", "    meta l4proto { icmp, ipv6-icmp } accept",
          "    tcp dport 8080 accept", "  }", "}"]
    return "\n".join(z) + "\n"


def freigabe(adressen):
    """[(Netz, Port oder None)] → nft-Anweisungen, die die Freigaben in einem Zug ersetzen."""
    z = [f"flush set {TABELLE} {s}{v}" for s in ("ziel", "zielport") for v in (4, 6)]
    for v in (4, 6):
        frei = sorted({str(n) for n, p in adressen if p is None and n.version == v})
        ports = sorted({f"{n} . {p}" for n, p in adressen if p is not None and n.version == v})
        z += [f"add element {TABELLE} ziel{v} {{ {', '.join(frei)} }}"] if frei else []
        z += [f"add element {TABELLE} zielport{v} {{ {', '.join(ports)} }}"] if ports else []
    return "\n".join(z) + "\n"


def ohne_doppelte(adressen):
    """nft lehnt Überschneidungen bei gleichem Port ab: je Port nur die jeweils größten Netze."""
    out = []
    for port in {p for _, p in adressen}:
        for v in (4, 6):
            out += [(n, port) for n in ipaddress.collapse_addresses([n for n, p in adressen if p == port and n.version == v])]
    return out


def nft(text):
    r = subprocess.run(["/usr/sbin/nft", "-f", "-"], input=text, text=True, capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:600] or "nft fehlgeschlagen")


def abgewiesen():
    r = subprocess.run(["/usr/sbin/nft", "-j", "list", "counter", *TABELLE.split(), "abgewiesen"], text=True, capture_output=True)
    try:
        return next(e["counter"]["packets"] for e in json.loads(r.stdout)["nftables"] if "counter" in e)
    except (ValueError, KeyError, StopIteration):
        return 0


def status_schreiben(**daten):
    tmp = STATUS + ".neu"
    with open(tmp, "w") as fh:
        json.dump(daten, fh, ensure_ascii=False)
    os.chmod(tmp, 0o644)
    os.replace(tmp, STATUS)


def waechter():
    """Läuft als root mit nichts als NET_ADMIN, bis der Container endet."""
    ziele = [ziel(e) for e in IMMER + teile(os.environ.get("LIFESPACE_NETZ_ERLAUBT"))]
    gesehen, gesetzt, gemeldet, offen_gemeldet = {}, None, 0, set()
    while True:
        jetzt, offen = time.time(), set()
        for was, port in ziele:
            if not isinstance(was, str):
                gesehen[(was, port)] = jetzt
                continue
            try:
                infos = socket.getaddrinfo(was, None, type=socket.SOCK_STREAM)
            except OSError:
                offen.add(was)                    # bisherige Adressen gelten weiter, bis sie vergessen werden
                continue
            for i in infos:
                gesehen[(ipaddress.ip_network(i[4][0].split("%")[0]), port)] = jetzt
        gesehen = {k: t for k, t in gesehen.items() if jetzt - t < VERGESSEN_S}
        neu = ohne_doppelte(list(gesehen))
        try:
            if set(neu) != gesetzt:
                nft(freigabe(neu))
                gesetzt = set(neu)
                print("Netzfilter: freigegeben", ", ".join(sorted(f"{n}{f':{p}' if p else ''}" for n, p in neu)) or "–", flush=True)
            zahl = abgewiesen()
            if zahl > gemeldet:
                print(f"Netzfilter: {zahl - gemeldet} Verbindungsversuche ins interne Netz abgewiesen", flush=True)
                gemeldet = zahl
            if offen - offen_gemeldet:
                print("Netzfilter: Name noch nicht auflösbar:", ", ".join(sorted(offen - offen_gemeldet)), flush=True)
            offen_gemeldet = offen
            status_schreiben(filter="an", ziele=IMMER + teile(os.environ.get("LIFESPACE_NETZ_ERLAUBT")),
                             adressen=sorted([str(n), p or 0] for n, p in neu), offen=sorted(offen),
                             abgewiesen=zahl, stand=jetzt)
        except (RuntimeError, OSError) as exc:
            print("Netzfilter:", exc, flush=True)
        time.sleep(OFFEN_S if offen else SUCHE_S)


def abbruch(text):
    print(f"Netzfilter: {text}\nDer Container startet ohne Netzfilter nicht. Bewusst abschalten: LIFESPACE_NETZFILTER=aus in .env",
          file=sys.stderr, flush=True)
    time.sleep(10)                                # Docker startet sofort neu – das Log soll lesbar bleiben
    sys.exit(1)


def steht_bereits():
    if subprocess.run(["/usr/sbin/nft", "list", "table", *TABELLE.split()], capture_output=True).returncode == 0:
        print("Netzfilter steht bereits und wird nicht mehr geändert", file=sys.stderr)
        sys.exit(3)


def filter_setzen():
    try:
        for e in teile(os.environ.get("LIFESPACE_NETZ_ERLAUBT")):
            ziel(e)
        zusatz = [ipaddress.ip_network(e, strict=False) for e in teile(os.environ.get("LIFESPACE_NETZ_GESPERRT"))]
        with open("/etc/resolv.conf") as fh:
            dns = dns_server(fh.read())
        nft(regelwerk([ipaddress.ip_network(n) for n in GESPERRT] + zusatz, dns))
        os.makedirs(os.path.dirname(STATUS), mode=0o755, exist_ok=True)
        status_schreiben(filter="an", ziele=[], adressen=[], offen=[], abgewiesen=0, stand=time.time())
    except (ValueError, RuntimeError, OSError) as exc:
        abbruch(exc)
    if os.fork() == 0:
        os.setsid()
        os.execv("/usr/bin/setpriv", ["setpriv", "--inh-caps=-all", "--bounding-set=-all,+net_admin", "--",
                                      "/usr/bin/python3", "-I", SELBST, "waechter"])


def main():
    if sys.argv[1:] == ["waechter"]:
        return waechter()
    steht_bereits()
    schalter = (os.environ.get("LIFESPACE_NETZFILTER") or "an").strip().lower()
    if schalter not in ("an", "aus"):
        abbruch(f"LIFESPACE_NETZFILTER muss an oder aus sein, nicht {schalter!r}")
    if schalter == "an":
        filter_setzen()
    else:
        print("Netzfilter: abgeschaltet (LIFESPACE_NETZFILTER=aus)", flush=True)
        if os.path.exists(STATUS):
            os.remove(STATUS)
    p = pwd.getpwnam(BENUTZER)
    umgebung = {k: v for k, v in os.environ.items() if not k.startswith("SUDO_") and k != "MAIL"}
    umgebung |= {"HOME": p.pw_dir, "USER": BENUTZER, "LOGNAME": BENUTZER}
    os.chdir("/app")
    os.execve("/usr/bin/setpriv",
              ["setpriv", f"--reuid={p.pw_uid}", f"--regid={p.pw_gid}", "--init-groups", "--inh-caps=-all",
               "--bounding-set=-net_admin", "--", "/app/.venv/bin/python", "-m", "controller.supervisor"], umgebung)


if __name__ == "__main__":
    main()
