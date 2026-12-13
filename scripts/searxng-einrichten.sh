#!/usr/bin/env bash
# Legt die Einstellungen der eigenen SearXNG-Instanz an (einmalig; vorhandene bleiben unverändert).
# config/searxng/ ist gitignored (enthält den geheimen Schlüssel der Instanz).
set -euo pipefail
cd "$(dirname "$0")/.."
ziel=config/searxng/settings.yml
mkdir -p config/searxng
if [[ -f "$ziel" ]]; then
    echo "Vorhanden: $ziel"
    exit 0
fi
schluessel=$(python3 -c "import secrets; print(secrets.token_hex(32))")
cat > "$ziel" <<YAML
# Eigene SearXNG-Instanz für ai-life-space – nur intern im Compose-Netz erreichbar.
use_default_settings: true
general:
  instance_name: "ai-life-space"
server:
  secret_key: "${schluessel}"
  limiter: false          # nur der Controller fragt an, kein öffentlicher Zugang
  image_proxy: false
search:
  safe_search: 1
  formats:
    - html
    - json                # vom Controller genutzt
YAML
chmod 0644 "$ziel"        # der SearXNG-Container läuft unter eigener Benutzer-ID und muss lesen können
echo "Angelegt: $ziel"
