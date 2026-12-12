#!/usr/bin/env bash
# Startet den ai-life-space-Controller im Vordergrund.
set -euo pipefail
cd "$(dirname "$0")/.."

fehlt=()
command -v bwrap   >/dev/null || fehlt+=("bubblewrap")
command -v python3 >/dev/null || fehlt+=("python3")
python3 -c "import venv, ensurepip" 2>/dev/null || fehlt+=("python3-venv")
if ((${#fehlt[@]})); then
    echo "Fehlende Pakete: ${fehlt[*]}  ->  sudo apt install ${fehlt[*]}" >&2
    exit 1
fi

if [[ ! -x .venv/bin/python ]]; then
    echo "Lege Projekt-venv an …"
    python3 -m venv .venv
fi
.venv/bin/pip install -q --disable-pip-version-check -r requirements.txt

scripts/install-hooks.sh
if [[ ! -f config/controller.toml ]]; then
    echo "Hinweis: config/controller.toml fehlt – es gilt die Vorlage (Test-LLM). Anlegen: cp config/controller.example.toml config/controller.toml" >&2
fi
if [[ ! -f config/secrets.toml ]]; then
    echo "Hinweis: config/secrets.toml fehlt (Vorlage: config/secrets.example.toml)." >&2
fi

exec .venv/bin/python -m controller serve "$@"
