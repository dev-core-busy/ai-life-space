#!/bin/bash
# Einmalig als root ausführen:  sudo scripts/install-mount-helper.sh [benutzer]
# Installiert das Mount-Hilfsskript root-eigen und erlaubt dem Controller-Benutzer,
# genau dieses Skript ohne Passwort aufzurufen.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Bitte mit sudo ausführen." >&2; exit 1; }
benutzer="${1:-${SUDO_USER:-}}"
[[ -n "$benutzer" ]] || { echo "Benutzer angeben: sudo $0 <benutzer>" >&2; exit 1; }
id "$benutzer" >/dev/null

cd "$(dirname "$0")"
install -o root -g root -m 0755 mount-helper.sh /usr/local/sbin/ai-life-space-mount
regel="/etc/sudoers.d/ai-life-space"
tmp=$(mktemp)
echo "$benutzer ALL=(root) NOPASSWD: /usr/local/sbin/ai-life-space-mount" > "$tmp"
visudo -cf "$tmp" >/dev/null
install -o root -g root -m 0440 "$tmp" "$regel"
rm -f "$tmp"

fehlt=()
command -v mount.nfs  >/dev/null || fehlt+=("nfs-common")
command -v mount.cifs >/dev/null || fehlt+=("cifs-utils")
echo "Installiert: /usr/local/sbin/ai-life-space-mount, $regel (für $benutzer)"
((${#fehlt[@]})) && echo "Je nach Typ noch nötig: apt install ${fehlt[*]}"
exit 0
