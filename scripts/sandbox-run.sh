#!/bin/bash
# ai-life-space: startet eine Sandbox als unprivilegierter Benutzer "skript" mit Kernel-Limits.
# Installiert als /usr/local/sbin/ai-life-space-run (root), Aufruf durch den Controller über sudo -n:
#   ai-life-space-run <ram_mb> <cpu_s> <prozesse> <dateigroesse_mb> <nice> -- <bwrap-Argumente …>
# Ausgeführt wird ausschließlich /usr/bin/bwrap. 0 = unbegrenzt.
set -euo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin
BENUTZER=skript
die() { echo "ai-life-space-run: $*" >&2; exit 2; }

[[ $# -ge 7 && "$6" == "--" ]] || die "Aufruf: <ram_mb> <cpu_s> <prozesse> <dateigroesse_mb> <nice> -- <bwrap-Argumente>"
for v in "$1" "$2" "$3" "$4"; do [[ "$v" =~ ^[0-9]+$ ]] || die "Limits müssen ganze Zahlen sein"; done
[[ "$5" =~ ^-?[0-9]+$ && "$5" -ge 0 && "$5" -le 19 ]] || die "nice muss 0 … 19 sein"
ram=$1 cpu=$2 nproc=$3 fsize=$4 nice=$5
shift 6

limits=()
(( ram > 0 ))   && limits+=("--as=$(( ram * 1024 * 1024 ))")
(( cpu > 0 ))   && limits+=("--cpu=$cpu")
(( nproc > 0 )) && limits+=("--nproc=$nproc")
(( fsize > 0 )) && limits+=("--fsize=$(( fsize * 1024 * 1024 ))")

umask 002
exec prlimit "${limits[@]}" -- nice -n "$nice" \
     setpriv --reuid="$BENUTZER" --regid="$(id -g "$BENUTZER")" --init-groups --inh-caps=-all --bounding-set=-all \
     -- /usr/bin/bwrap "$@"
