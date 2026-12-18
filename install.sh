#!/usr/bin/env bash
# ai-life-space – vollautomatische Installation (Docker-Container samt eigener SearXNG-Instanz).
#
#   curl -fsSL https://raw.githubusercontent.com/dev-core-busy/ai-life-space/main/install.sh | bash
#
# Privates Repository oder privater Fork (Fine-grained Token mit Leserecht "Contents"):
#   curl -fsSL -H "Authorization: Bearer $GITHUB_TOKEN" \
#     https://raw.githubusercontent.com/dev-core-busy/ai-life-space/main/install.sh | GITHUB_TOKEN=$GITHUB_TOKEN bash
#
# Erneut ausführen = aktualisieren (Konfiguration, Daten und life-space/ bleiben erhalten).
#
# Einstellungen über Umgebungsvariablen (alle optional):
#   LIFESPACE_DIR      Installationsverzeichnis   (Standard: ~/ai-life-space, als root ohne sudo: /opt/ai-life-space)
#   LIFESPACE_REPO     Git-Quelle                 (Standard: https://github.com/dev-core-busy/ai-life-space.git)
#   LIFESPACE_REF      Zweig oder Tag             (Standard: main)
#   LIFESPACE_BIND     Adresse der Weboberfläche  (Standard: 127.0.0.1 – die Oberfläche hat KEINE Anmeldung)
#   LIFESPACE_PORT     Port der Weboberfläche     (Standard: 8080)
#   LIFESPACE_NAME     Name der Container         (Standard: ai-life-space)
#   LIFESPACE_NETZ_ERLAUBT   Ziele im internen Netz, z. B. llm.example.lan:443 (Standard: aus der Konfiguration)
#   LIFESPACE_NETZ_GESPERRT  zusätzlich gesperrte Netze (Standard: eigenes Netz, falls es öffentliche Adressen benutzt)
#   LIFESPACE_RAM      Speichergrenze, z. B. 6g   (Standard: drei Viertel des Arbeitsspeichers)
#   LIFESPACE_DOCKER_INSTALL=0   Docker nicht automatisch installieren
#   LIFESPACE_AUTOUPDATE=0       keine Selbstaktualisierung (Standard: an, nur signierte Commits)
#   GITHUB_TOKEN       nur für ein privates Repository; wird nirgends gespeichert
#
# Das LLM ist danach auf "fake" (Testmodell) gestellt – Anbieter und Schlüssel trägt man in der
# Weboberfläche unter "Konfiguration → LLM" ein. Geheimnisse liegen nur in config/secrets.toml.

# Alles steckt in main(): Bricht der Download mittendrin ab, wird kein halbes Skript ausgeführt.
main() {
set -euo pipefail

REPO=${LIFESPACE_REPO:-https://github.com/dev-core-busy/ai-life-space.git}
REF=${LIFESPACE_REF:-main}
BIND=${LIFESPACE_BIND:-127.0.0.1}
PORT=${LIFESPACE_PORT:-8080}
NAME=${LIFESPACE_NAME:-ai-life-space}

info()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
ok()    { printf '\033[1;32m ✓\033[0m %s\n' "$*"; }
warn()  { printf '\033[1;33m !\033[0m %s\n' "$*" >&2; }
fail()  { printf '\033[1;31mFEHLER:\033[0m %s\n' "$*" >&2; exit 1; }

[[ "$(uname -s)" == "Linux" ]] || fail "ai-life-space läuft nur unter Linux."
case "$(uname -m)" in x86_64|aarch64|arm64) ;; *) warn "Architektur $(uname -m) ist nicht getestet." ;; esac

# ------------------------------------------------------------------ Benutzer und Rechte
if [[ $EUID -eq 0 ]]; then
    SUDO=()
    if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
        OWNER=$SUDO_USER
        OWNER_HOME=$(getent passwd "$OWNER" | cut -d: -f6)
        DEFAULT_DIR="$OWNER_HOME/ai-life-space"
    else
        OWNER=root
        DEFAULT_DIR=/opt/ai-life-space
    fi
else
    command -v sudo >/dev/null || warn "sudo fehlt – Paket- und Docker-Installation sind dann nicht möglich."
    SUDO=(sudo)
    OWNER=$(id -un)
    DEFAULT_DIR="$HOME/ai-life-space"
fi
DIR=${LIFESPACE_DIR:-$DEFAULT_DIR}

# Benutzer-ID im Container (Eigentümer von config/, data/, life-space/). 0 geht nicht (Controller
# läuft unprivilegiert); 1001 ist im Image für den Skript-Benutzer reserviert.
if [[ "$OWNER" == "root" ]]; then
    CUID=1000; CGID=1000
else
    CUID=$(id -u "$OWNER"); CGID=$(id -g "$OWNER")
fi
# System-IDs (< 1000, außer Gruppe 100 "users") würden im Image mit Systemkonten kollidieren.
if [[ "$CUID" -lt 1000 || "$CUID" -eq 1001 || ( "$CGID" -lt 1000 && "$CGID" -ne 100 ) ]]; then
    warn "Benutzer-ID $CUID/$CGID ist im Container nicht nutzbar – verwende 1000/1000."
    CUID=1000; CGID=1000
fi

# Als Eigentümer ausführen (Git-Checkout, Konfiguration), damit die Dateien ihm gehören.
as_owner() {
    if [[ "$OWNER" == "root" || "$(id -un)" == "$OWNER" ]]; then "$@"
    elif command -v sudo >/dev/null; then sudo -u "$OWNER" -H "$@"
    else runuser -u "$OWNER" -- "$@"; fi
}

# ------------------------------------------------------------------ Pakete
pkg_install() {
    if command -v apt-get >/dev/null; then
        "${SUDO[@]}" env DEBIAN_FRONTEND=noninteractive apt-get update -qq
        "${SUDO[@]}" env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@"
    elif command -v dnf >/dev/null; then "${SUDO[@]}" dnf install -y -q "$@"
    elif command -v yum >/dev/null; then "${SUDO[@]}" yum install -y -q "$@"
    elif command -v zypper >/dev/null; then "${SUDO[@]}" zypper --non-interactive install "$@"
    elif command -v pacman >/dev/null; then "${SUDO[@]}" pacman -Sy --noconfirm --needed "$@"
    elif command -v apk >/dev/null; then "${SUDO[@]}" apk add --no-cache "$@"
    else fail "Unbekannter Paketmanager – bitte $* von Hand installieren."; fi
}

need=()
command -v git  >/dev/null || need+=(git)
command -v curl >/dev/null || need+=(curl)
if ((${#need[@]})); then
    info "Installiere ${need[*]}"
    pkg_install "${need[@]}"
fi

# ------------------------------------------------------------------ Docker
if ! command -v docker >/dev/null; then
    [[ "${LIFESPACE_DOCKER_INSTALL:-1}" == "1" ]] || fail "Docker fehlt (automatische Installation abgeschaltet)."
    info "Installiere Docker Engine (offizielles Installationsskript von get.docker.com)"
    tmp=$(mktemp)
    curl -fsSL https://get.docker.com -o "$tmp"
    "${SUDO[@]}" sh "$tmp"
    rm -f "$tmp"
fi
docker_ok() {
    if docker info >/dev/null 2>&1; then DOCKER=(docker)
    elif ((${#SUDO[@]})) && "${SUDO[@]}" docker info >/dev/null 2>&1; then DOCKER=("${SUDO[@]}" docker)
    else return 1; fi
}
# Ein laufendes Docker wird nicht angefasst. Sonst: Dienst starten und beim Booten aktivieren –
# die Container selbst haben restart: always.
if ! docker_ok; then
    if command -v systemctl >/dev/null && [[ -d /run/systemd/system ]]; then
        "${SUDO[@]}" systemctl enable --now docker >/dev/null 2>&1 || true
    fi
    for _ in $(seq 1 10); do docker_ok && break; sleep 2; done
    docker_ok || fail "Docker läuft nicht (docker info schlägt fehl)."
fi

if "${DOCKER[@]}" compose version >/dev/null 2>&1; then COMPOSE=("${DOCKER[@]}" compose)
else
    info "Installiere das Docker-Compose-Plugin"
    pkg_install docker-compose-plugin 2>/dev/null || pkg_install docker-compose-v2 2>/dev/null \
        || pkg_install docker-compose || true
    "${DOCKER[@]}" compose version >/dev/null 2>&1 || fail "docker compose (v2) fehlt – bitte nachinstallieren."
    COMPOSE=("${DOCKER[@]}" compose)
fi
ok "$("${DOCKER[@]}" --version)"

# ------------------------------------------------------------------ Quellcode
clone_url=$REPO
if [[ -n "${GITHUB_TOKEN:-}" && "$REPO" == https://github.com/* ]]; then
    clone_url="https://x-access-token:${GITHUB_TOKEN}@${REPO#https://}"
fi

if [[ -d "$DIR/.git" ]]; then
    info "Aktualisiere $DIR auf $REF"
    as_owner git -C "$DIR" fetch -q "$clone_url" "$REF"
    as_owner git -C "$DIR" checkout -q --detach FETCH_HEAD \
        || fail "Lokale Änderungen in $DIR verhindern die Aktualisierung (git status)."
elif [[ -e "$DIR" && -n "$(ls -A "$DIR" 2>/dev/null)" ]]; then
    fail "$DIR existiert und ist kein ai-life-space-Checkout. Anderes Verzeichnis mit LIFESPACE_DIR wählen."
else
    info "Lade ai-life-space nach $DIR"
    parent=$(dirname "$DIR")
    if [[ ! -w "$parent" ]]; then
        "${SUDO[@]}" mkdir -p "$DIR"; "${SUDO[@]}" chown "$OWNER:" "$DIR"
    fi
    as_owner git clone -q --branch "$REF" "$clone_url" "$DIR"
fi
# Der Token bleibt nicht in der Git-Konfiguration stehen.
as_owner git -C "$DIR" remote set-url origin "$REPO"
ok "Stand $(as_owner git -C "$DIR" describe --tags --always 2>/dev/null) (Version $(cat "$DIR/VERSION"))"

cd "$DIR"

# ------------------------------------------------------------------ Konfiguration
info "Richte Konfiguration ein (vorhandene Dateien bleiben unverändert)"
as_owner mkdir -p config data life-space
if [[ ! -f config/controller.toml ]]; then
    as_owner cp config/controller.example.toml config/controller.toml
    if [[ "${LIFESPACE_AUTOUPDATE:-1}" == "1" ]]; then
        # Nur die erste Zeile "aktiv = false" im Abschnitt [aktualisierung] umstellen.
        as_owner awk '/^\[/{sec=$0} sec=="[aktualisierung]" && !done && /^aktiv = false/{sub(/false/,"true"); done=1} {print}' \
            config/controller.toml > config/controller.toml.neu
        as_owner mv config/controller.toml.neu config/controller.toml
        if [[ "$REF" != "main" ]] && ! git -C "$DIR" show-ref -q --tags "$REF"; then
            as_owner awk -v z="$REF" '/^\[/{sec=$0} sec=="[aktualisierung]" && /^zweig = /{$0="zweig = \"" z "\""} {print}' \
                config/controller.toml > config/controller.toml.neu
            as_owner mv config/controller.toml.neu config/controller.toml
        fi
    fi
    ok "config/controller.toml aus der Vorlage (LLM: fake, Suche: eigene SearXNG-Instanz, Selbstaktualisierung: $([[ "${LIFESPACE_AUTOUPDATE:-1}" == "1" ]] && echo an || echo aus))"
fi
if [[ ! -f config/secrets.toml ]]; then
    as_owner cp config/secrets.example.toml config/secrets.toml
    as_owner chmod 600 config/secrets.toml
    ok "config/secrets.toml angelegt (leer)"
fi
as_owner bash scripts/searxng-einrichten.sh

# Compose-Variablen (gitignored); vorhandene Werte, die hier nicht gesetzt werden, bleiben erhalten.
set_env() {
    local key=$1 val=$2
    touch .env
    if grep -q "^${key}=" .env; then
        grep -v "^${key}=" .env > .env.tmp; mv .env.tmp .env
    fi
    printf '%s=%s\n' "$key" "$val" >> .env
}
get_env() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n1; }
# Ausdrücklich übergeben → setzen; sonst gilt ein früher gesetzter Wert, sonst der Standard.
keep_or_set() {
    local key=$1 given=$2 default=$3
    if [[ -n "$given" ]]; then set_env "$key" "$given"
    elif [[ -z "$(get_env "$key")" ]]; then set_env "$key" "$default"; fi
}
set_env LIFESPACE_UID "$CUID"
set_env LIFESPACE_GID "$CGID"
keep_or_set LIFESPACE_BIND "${LIFESPACE_BIND:-}" "$BIND"
keep_or_set LIFESPACE_PORT "${LIFESPACE_PORT:-}" "$PORT"
keep_or_set LIFESPACE_NAME "${LIFESPACE_NAME:-}" "$NAME"
# Höchstens drei Viertel des Arbeitsspeichers – ein Skript soll den Rechner nicht lahmlegen können.
ram_mb=$(( $("${DOCKER[@]}" info -f '{{.MemTotal}}' 2>/dev/null || echo 0) / 1048576 * 3 / 4 ))
(( ram_mb >= 1024 )) && keep_or_set LIFESPACE_RAM "${LIFESPACE_RAM:-}" "${ram_mb}m"
# Das Recht zum Einhängen (SYS_ADMIN) bekommt der Container nur, wenn ein Netzlaufwerk eingeschaltet ist.
netzlaufwerk=$(awk '/^\[/{sec=$0} sec=="[netzlaufwerk]" && /^aktiv *= *true/{print 1; exit}' config/controller.toml)
if [[ "$netzlaufwerk" == 1 && "$(get_env COMPOSE_FILE)" != *netzlaufwerk* ]]; then
    dateien=$(get_env COMPOSE_FILE)
    if [[ -z "$dateien" ]]; then
        dateien=docker-compose.yml
        [[ -f docker-compose.override.yml ]] && dateien+=:docker-compose.override.yml
    fi
    set_env COMPOSE_FILE "$dateien:docker-compose.netzlaufwerk.yml"
fi
# Netzfilter: der Container darf ins Internet, ins interne Netz nur zu diesen Zielen. Beim ersten Mal aus der vorhandenen
# Konfiguration übernommen (LLM, Spracherkennung, Verbund, Netzlaufwerk), danach gilt, was in .env steht.
if ! grep -q '^LIFESPACE_NETZ_ERLAUBT=' .env 2>/dev/null; then
    ziele=$(awk -F'"' '
        /^\[/ {sec=$0}
        sec ~ /^\[(llm|llm_fallback|stt|verbund\.partner\..*)\]/ && /^(api_url|url) *= *"(https?|wss?):/ {
            u=$2; p=(u ~ /^(https|wss):/) ? 443 : 80; sub(/^[a-z]+:\/\//,"",u); sub(/[\/?].*/,"",u)
            if (u !~ /:[0-9]+$/) u=u ":" p
            print u }
        sec=="[netzlaufwerk]" && /^aktiv *= *true/ {nl=1}
        sec=="[netzlaufwerk]" && /^quelle *= *"/ {q=$2; sub(/^\/\//,"",q); sub(/[:\/].*/,"",q)}
        END {if (nl && q) print q}' config/controller.toml | sort -u | paste -sd, -)
    set_env LIFESPACE_NETZ_ERLAUBT "${LIFESPACE_NETZ_ERLAUBT:-$ziele}"
fi
# Manche Netze benutzen intern öffentliche Adressen; private sperrt der Filter ohnehin.
if ! grep -q '^LIFESPACE_NETZ_GESPERRT=' .env 2>/dev/null; then
    netze=$(ip -4 route show scope link 2>/dev/null | awk '$1 ~ /\// {print $1}' \
        | grep -vE '^(10\.|127\.|169\.254\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.)' \
        | sort -u | paste -sd, - || true)
    set_env LIFESPACE_NETZ_GESPERRT "${LIFESPACE_NETZ_GESPERRT:-$netze}"
fi
ok "Netzfilter: $(get_env LIFESPACE_NETZFILTER | grep . || echo an), freigegeben im internen Netz: $(get_env LIFESPACE_NETZ_ERLAUBT | grep . || echo nichts) (ändern in der Oberfläche unter Konfiguration → Internet oder in $DIR/.env)"
BIND=$(get_env LIFESPACE_BIND); PORT=$(get_env LIFESPACE_PORT); NAME=$(get_env LIFESPACE_NAME)
set_env LIFESPACE_COMMIT "$(as_owner git -C "$DIR" rev-parse HEAD)"   # Commit ins Image
set_env COMPOSE_PROJECT_NAME "$NAME"     # zwei Installationen auf einem Rechner stören sich nicht
if [[ "$OWNER" != "root" && "$(id -un)" != "$OWNER" ]]; then chown "$OWNER:" .env .env.tmp 2>/dev/null || true; fi

# Der Controller im Container läuft mit CUID – ihm müssen config/, data/ und life-space/ gehören.
if [[ "$(id -u)" -ne 0 && "$(id -u)" -eq "$CUID" ]]; then
    chown -R "$CUID:$CGID" config data life-space 2>/dev/null \
        || "${SUDO[@]}" chown -R "$CUID:$CGID" config data life-space
else
    "${SUDO[@]}" chown -R "$CUID:$CGID" config data life-space
fi
chmod 0755 config/searxng 2>/dev/null || "${SUDO[@]}" chmod 0755 config/searxng
chmod 0644 config/searxng/settings.yml 2>/dev/null || "${SUDO[@]}" chmod 0644 config/searxng/settings.yml

# ------------------------------------------------------------------ Start
running=$("${DOCKER[@]}" ps -q --filter "name=^${NAME}\$")
if [[ -z "$running" ]] && command -v ss >/dev/null && [[ -n "$(ss -ltnH "sport = :$PORT")" ]]; then
    fail "Port $PORT ist belegt – anderen Port mit LIFESPACE_PORT=… wählen."
fi

info "Baue das Image und starte die Container (beim ersten Mal einige Minuten)"
"${COMPOSE[@]}" pull -q searxng
"${COMPOSE[@]}" up -d --build

info "Warte auf den Controller"
status=""
for _ in $(seq 1 120); do
    status=$("${DOCKER[@]}" inspect -f '{{.State.Health.Status}}' "$NAME" 2>/dev/null || true)
    [[ "$status" == "healthy" ]] && break
    sleep 3
done
if [[ "$status" != "healthy" ]]; then
    "${COMPOSE[@]}" logs --tail 40 ai-life-space >&2 || true
    fail "Controller ist nach 6 Minuten nicht bereit (Status: ${status:-unbekannt})."
fi
ok "Controller läuft"

info "Prüfe die Websuche (SearXNG)"
search_ok=0
for _ in $(seq 1 20); do
    if "${DOCKER[@]}" exec "$NAME" /app/.venv/bin/python - <<'PY' 2>/dev/null
import json, urllib.request
with urllib.request.urlopen("http://searxng:8080/search?q=linux&format=json", timeout=20) as r:
    json.load(r)
PY
    then search_ok=1; break; fi
    sleep 3
done
if ((search_ok)); then ok "SearXNG antwortet im JSON-Format"
else warn "SearXNG antwortet (noch) nicht – später prüfen: ${COMPOSE[*]} logs searxng"; fi

host=$BIND
[[ "$host" == "0.0.0.0" ]] && host=$(hostname -I 2>/dev/null | awk '{print $1}')
cat <<EOF

$(printf '\033[1;32m')ai-life-space ist installiert.$(printf '\033[0m')

  Weboberfläche:  http://${host:-127.0.0.1}:${PORT}/
  Verzeichnis:    $DIR
  Steuerung:      cd $DIR && ${COMPOSE[*]} ps | logs -f | restart | down
  Anmeldung:      Benutzer "admin" – das Passwort wird bei der ersten Anmeldung festgelegt

Nächster Schritt: In der Oberfläche unter "Konfiguration → LLM" Anbieter, Modell und API-Schlüssel
eintragen (bis dahin läuft das Testmodell "fake"). Die Container starten mit Docker automatisch.
EOF
if [[ "$BIND" == "127.0.0.1" ]]; then
    cat <<EOF
Die Oberfläche ist nur lokal erreichbar. Von einem anderen Rechner:
  ssh -L ${PORT}:127.0.0.1:${PORT} ${OWNER}@$(hostname -f 2>/dev/null || hostname)
EOF
fi
cat <<EOF
Aktualisieren: denselben Einzeiler erneut ausführen.
EOF
}

main "$@"
