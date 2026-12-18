#!/usr/bin/python3 -I
"""ai-life-space: setzt den Netzfilter des Containers und startet danach den Supervisor ohne das Recht, ihn zu ändern.

Installiert als /usr/local/sbin/ai-life-space-start (root), Aufruf nur durch das CMD des Images über sudo -n (0.11.50).
Ins Internet darf der Container, ins interne Netz nur zu freigegebenen Zielen – auch dann, wenn der Controller selbst
übernommen wurde:
  * Die Freigaben kommen aus der Umgebung des Containers (.env), nicht aus config/ – das kann der Controller beschreiben.
    Aus der Oberfläche geänderte (0.11.52) liegen in einem eigenen Volume, das nur root lesen und schreiben kann. Der
    Controller reicht eine Änderung nur weiter; angenommen wird sie hier, gegen das Admin-Passwort (eigener Hash).
    Wer zuletzt geändert hat, gilt: ein neuer Wert in .env verwirft die Liste aus der Oberfläche.
  * NET_ADMIN wird vor dem Start aus dem Bounding-Set entfernt, kein sudo holt es zurück.
  * Steht der Filter einmal, ändert ein zweiter Aufruf nichts mehr. Das ist nötig, weil Prozess 1 demselben Benutzer
    gehört wie der Controller und das Recht noch hat.
Ein eigener Root-Prozess (``waechter``, nur NET_ADMIN) löst die freigegebenen Namen regelmäßig neu auf und schreibt den
Zustand nach /run/ai-life-space-netz/status.json (für alle lesbar, nur für root schreibbar). Änderungen nimmt er über
aendern.sock im selben Verzeichnis an.

Passwort vergessen und mit „alsctl passwort“ neu gesetzt? Der Netzfilter übernimmt es nur auf Befehl vom Rechner aus:
  docker exec -u 0 ai-life-space ai-life-space-start passwort-uebernehmen

Umgebung:
  LIFESPACE_NETZFILTER      an (Standard) | aus
  LIFESPACE_NETZ_ERLAUBT    Ziele im internen Netz: name, adresse oder netz, jeweils wahlweise mit :port; [ipv6]:port
  LIFESPACE_NETZ_GESPERRT   zusätzliche Netze, falls das eigene Netz öffentliche Adressen benutzt
"""

import hashlib
import hmac
import ipaddress
import json
import os
import pwd
import re
import select
import socket
import struct
import subprocess
import sys
import time

SELBST = "/usr/local/sbin/ai-life-space-start"
STATUS = "/run/ai-life-space-netz/status.json"
SOCKEL = "/run/ai-life-space-netz/aendern.sock"
ABLAGE = "/var/lib/ai-life-space-netz/ziele.json"     # nur für root, eigenes Volume
ANMELDUNG = "/app/data/web-anmeldung.json"            # Passwort der Oberfläche; gehört dem Controller
TABELLE = "inet lifespace"
BENUTZER = "lifespace"
IMMER = ["searxng:8080"]                  # eigene Suchmaschine (Compose-Dienst)
SUCHE_S, OFFEN_S, VERGESSEN_S = 60, 5, 3600
ZIELE_MAX, ANFRAGE_MAX, ANFRAGE_S = 20, 16384, 3
FEHLER_MAX, FEHLER_FENSTER_S = 10, 600    # Passwortversuche; gespeichert, ein Neustart setzt sie nicht zurück
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}   # wie controller/anmeldung.py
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


def ablage_lesen():
    try:
        with open(ABLAGE) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def ablage_schreiben(d):
    tmp = ABLAGE + ".neu"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(d, fh, ensure_ascii=False)
    os.replace(tmp, ABLAGE)


def umgebung_ziele():
    return teile(os.environ.get("LIFESPACE_NETZ_ERLAUBT"))


def eigene_ziele(d):
    """(Ziele, Quelle): die Liste aus der Oberfläche, solange .env seitdem nicht geändert wurde."""
    env = umgebung_ziele()
    if isinstance(d.get("ziele"), list) and d.get("env") == env:
        return d["ziele"], "oberflaeche"
    return env, "env"


def neue_ziele(roh, bisher):
    """Prüft eine Liste aus der Oberfläche. Neu hinzu kommen nur einzelne Rechner mit Port; ganze Netze und Ziele ohne
    Port gibt es nur über .env."""
    if not isinstance(roh, list) or not all(isinstance(e, str) for e in roh):
        raise ValueError("Ziele als Liste von Texten erwartet")
    out = []
    for e in (e.strip() for e in roh):
        if not e or e in out:
            continue
        was, port = ziel(e)
        if e not in bisher:
            if port is None:
                raise ValueError(f"{e}: Port fehlt, zum Beispiel {e}:443")
            if not isinstance(was, str):
                ip = was.network_address
                if was.num_addresses != 1:
                    raise ValueError(f"{e}: ganze Netze nur über LIFESPACE_NETZ_ERLAUBT in .env")
                if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                    raise ValueError(f"{e}: diese Adresse lässt sich nicht freigeben")
        out.append(e)
    if len(out) > ZIELE_MAX:
        raise ValueError(f"Höchstens {ZIELE_MAX} Ziele")
    return out


def passwort_hash(passwort, salz):
    return hashlib.scrypt(passwort.encode(), salt=salz, dklen=32, maxmem=64 * 1024 * 1024, **SCRYPT).hex()


def passwort_eintrag(passwort):
    if not isinstance(passwort, str) or not 8 <= len(passwort) <= 1024:
        raise ValueError("Unbrauchbares Passwort")
    salz = os.urandom(16)
    return {"hash": passwort_hash(passwort, salz), "salz": salz.hex()}


def passwort_pruefen(d, passwort):
    """Gegen den eigenen Hash – web-anmeldung.json könnte ein befallener Controller austauschen."""
    jetzt, p = time.time(), d.get("passwort")
    if not p:
        raise PermissionError("Der Netzfilter kennt noch kein Passwort – Container einmal neu starten")
    fehler = [t for t in d.get("fehler", []) if t > jetzt - FEHLER_FENSTER_S]
    if len(fehler) >= FEHLER_MAX:
        raise PermissionError(f"Zu viele Fehlversuche – in {int(fehler[0] + FEHLER_FENSTER_S - jetzt) // 60 + 1} Minuten wieder möglich")
    if isinstance(passwort, str) and len(passwort) <= 1024 \
            and hmac.compare_digest(passwort_hash(passwort, bytes.fromhex(p["salz"])), p["hash"]):
        d["fehler"] = []
        return
    d["fehler"] = fehler + [jetzt]
    ablage_schreiben(d)
    raise PermissionError("Passwort falsch")


def passwort_uebernehmen(ersetzen=False):
    """Hash aus der Anmeldung der Oberfläche übernehmen: beim ersten Start, sonst nur auf Befehl (braucht echtes root)."""
    d = ablage_lesen()
    if d.get("passwort") and not ersetzen:
        return False
    try:
        os.seteuid(pwd.getpwnam(BENUTZER).pw_uid)     # die Datei ist nur für ihren Besitzer lesbar
        try:
            with open(ANMELDUNG) as fh:
                a = json.loads(fh.read(ANFRAGE_MAX))
        finally:
            os.seteuid(0)
        if {k: a[k] for k in SCRYPT} != SCRYPT or not all(re.fullmatch("[0-9a-f]{32,64}", a[k]) for k in ("hash", "salz")):
            return False
    except (OSError, ValueError, KeyError, TypeError):
        return False
    ablage_schreiben({**d, "passwort": {"hash": a["hash"], "salz": a["salz"]}, "fehler": []})
    return True


def bearbeiten(anfrage):
    """Eine Anfrage des Controllers. Schreibt die Ablage und liefert die Antwort; ``ValueError``/``PermissionError`` = nein."""
    if not isinstance(anfrage, dict):
        raise ValueError("Objekt erwartet")
    d, aktion = ablage_lesen(), anfrage.get("aktion")
    if aktion == "passwort":                          # ohne bisheriges nur, solange keins hinterlegt ist
        if d.get("passwort"):
            passwort_pruefen(d, anfrage.get("alt"))
        d["passwort"] = passwort_eintrag(anfrage.get("neu"))
        ablage_schreiben(d)
        print("Netzfilter: Passwort für Änderungen übernommen", flush=True)
        return {"ok": True}
    if aktion == "ziele":
        bisher = eigene_ziele(d)[0]
        passwort_pruefen(d, anfrage.get("passwort"))
        neu = neue_ziele(anfrage.get("ziele"), bisher + umgebung_ziele())
        ablage_schreiben({**d, "ziele": neu, "env": umgebung_ziele(), "geaendert": time.time()})
        print("Netzfilter: Ziele über die Oberfläche geändert, neu:", ", ".join(e for e in neu if e not in bisher) or "–",
              "entfernt:", ", ".join(e for e in bisher if e not in neu) or "–", flush=True)
        return {"ok": True, "ziele": neu}
    raise ValueError("Unbekannte Aktion")


def horchen():
    if os.path.lexists(SOCKEL):
        os.remove(SOCKEL)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(SOCKEL)
    os.chmod(SOCKEL, 0o666)                           # wer anruft, prüft annehmen()
    s.listen(4)
    return s


def annehmen(horcher, uid):
    """Eine Verbindung abarbeiten; nur vom Benutzer des Controllers. True, wenn sich etwas geändert hat."""
    v, _ = horcher.accept()
    with v:
        v.settimeout(ANFRAGE_S)
        try:
            if struct.unpack("3i", v.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] != uid:
                return False
            roh, ende = b"", time.monotonic() + ANFRAGE_S
            while not roh.endswith(b"\n"):
                teil = v.recv(4096)
                roh += teil
                if not teil or len(roh) > ANFRAGE_MAX or time.monotonic() > ende:
                    return False
            try:
                antwort = bearbeiten(json.loads(roh))
            except (ValueError, TypeError, KeyError, RecursionError) as exc:
                antwort = {"fehler": str(exc) or "Ungültige Anfrage"}
            except PermissionError as exc:
                antwort = {"fehler": exc.strerror or str(exc), "abgelehnt": True}
            except OSError as exc:
                antwort = {"fehler": f"Speichern nicht möglich: {exc}"}
            v.sendall(json.dumps(antwort, ensure_ascii=False).encode() + b"\n")
            return "ok" in antwort
        except OSError:
            return False


def waechter():
    """Läuft als root mit nichts als NET_ADMIN, bis der Container endet."""
    gesehen, gesetzt, gemeldet, offen_gemeldet = {}, None, 0, set()
    horcher, uid = horchen(), pwd.getpwnam(BENUTZER).pw_uid
    while True:
        ablage = ablage_lesen()
        eigene, quelle = eigene_ziele(ablage)
        ziele = [ziel(e) for e in IMMER + eigene]
        gesehen = {k: t for k, t in gesehen.items() if (k[0], k[2]) in ziele}      # Entferntes sofort schließen
        jetzt, offen = time.time(), set()
        for was, port in ziele:
            if not isinstance(was, str):
                gesehen[(was, was, port)] = jetzt
                continue
            try:
                infos = socket.getaddrinfo(was, None, type=socket.SOCK_STREAM)
            except OSError:
                offen.add(was)                    # bisherige Adressen gelten weiter, bis sie vergessen werden
                continue
            for i in infos:
                gesehen[(was, ipaddress.ip_network(i[4][0].split("%")[0]), port)] = jetzt
        gesehen = {k: t for k, t in gesehen.items() if jetzt - t < VERGESSEN_S}
        neu = ohne_doppelte(list({(n, p) for _, n, p in gesehen}))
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
            status_schreiben(filter="an", ziele=IMMER + eigene, eigene=eigene, quelle=quelle,
                             aenderbar=bool(ablage.get("passwort")), geaendert=ablage.get("geaendert") if quelle != "env" else None,
                             gesperrt=teile(os.environ.get("LIFESPACE_NETZ_GESPERRT")),
                             adressen=sorted([str(n), p or 0] for n, p in neu), offen=sorted(offen),
                             abgewiesen=zahl, stand=jetzt)
        except (RuntimeError, OSError) as exc:
            print("Netzfilter:", exc, flush=True)
        ende = time.monotonic() + (OFFEN_S if offen else SUCHE_S)
        while (rest := ende - time.monotonic()) > 0:
            if select.select([horcher], [], [], rest)[0] and annehmen(horcher, uid):
                break                                 # sofort anwenden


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
        for e in umgebung_ziele() + eigene_ziele(ablage_lesen())[0]:
            ziel(e)
        zusatz = [ipaddress.ip_network(e, strict=False) for e in teile(os.environ.get("LIFESPACE_NETZ_GESPERRT"))]
        with open("/etc/resolv.conf") as fh:
            dns = dns_server(fh.read())
        nft(regelwerk([ipaddress.ip_network(n) for n in GESPERRT] + zusatz, dns))
        os.makedirs(os.path.dirname(STATUS), mode=0o755, exist_ok=True)
        passwort_uebernehmen()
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
    if sys.argv[1:] == ["passwort-uebernehmen"]:      # nur mit docker exec -u 0; sudo erlaubt keine Argumente
        ok = passwort_uebernehmen(ersetzen=True)
        print("Passwort der Oberfläche übernommen" if ok else "Kein Passwort der Oberfläche gefunden")
        sys.exit(0 if ok else 1)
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
