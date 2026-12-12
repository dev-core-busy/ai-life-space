#!/usr/bin/env bash
# Installiert die Git-Hooks des Projekts (Schutz vor committeten Geheimnissen).
set -euo pipefail
cd "$(dirname "$0")/.."
[[ -d .git ]] || exit 0
install -m 0755 scripts/git-hooks/pre-commit .git/hooks/pre-commit
