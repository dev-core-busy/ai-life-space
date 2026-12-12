#!/bin/bash
# ai-life-space: Signale an Sandbox-Prozesse (Benutzer "skript") – für Pausieren/Fortsetzen/Beenden.
# Installiert als /usr/local/sbin/ai-life-space-signal (root), Aufruf über sudo -n:
#   ai-life-space-signal STOP|CONT|KILL <pid> …
# Signalisiert nur Prozesse, die dem Benutzer "skript" gehören.
set -euo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin
BENUTZER=skript
die() { echo "ai-life-space-signal: $*" >&2; exit 2; }
case "${1:-}" in STOP|CONT|KILL) sig=$1 ;; *) die "Signal muss STOP, CONT oder KILL sein" ;; esac
shift
uid=$(id -u "$BENUTZER")
for pid in "$@"; do
    [[ "$pid" =~ ^[0-9]+$ ]] || die "PID ungültig: $pid"
    owner=$(stat -c %u "/proc/$pid" 2>/dev/null) || continue
    [[ "$owner" == "$uid" ]] || continue
    kill -s "$sig" "$pid" 2>/dev/null || true
done
