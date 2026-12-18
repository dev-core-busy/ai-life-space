#!/bin/bash
# ai-life-space: Ein-/Aushängen des Netzlaufwerks für life-space/.
# Wird als root nach /usr/local/sbin/ai-life-space-mount installiert
# (scripts/install-mount-helper.sh) und vom Controller über "sudo -n" aufgerufen.
#
#   ai-life-space-mount mount  <nfs|nfs4|cifs> <quelle> <ziel> [optionen]
#   ai-life-space-mount umount <ziel>
set -euo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin

die() { echo "ai-life-space-mount: $*" >&2; exit 2; }

ziel_pruefen() {
    local z="$1"
    [[ "$z" == /* ]] || die "Ziel muss absolut sein"
    [[ "$z" != *..* ]] || die "Ziel darf kein .. enthalten"
    [[ "$(basename "$z")" == "life-space" ]] || die "Ziel muss ein Verzeichnis namens life-space sein"
    [[ -d "$z" && ! -L "$z" ]] || die "Ziel existiert nicht oder ist ein Symlink"
}

case "${1:-}" in
    mount)
        [[ $# -ge 4 && $# -le 5 ]] || die "Aufruf: mount <typ> <quelle> <ziel> [optionen]"
        typ="$2"; quelle="$3"; ziel="$4"; opt="${5:-}"
        case "$typ" in nfs|nfs4|cifs) ;; *) die "Typ $typ nicht erlaubt" ;; esac
        [[ "$quelle" =~ ^[A-Za-z0-9._:/@$\ -]+$ ]] || die "Quelle enthält unzulässige Zeichen"
        [[ "$opt" =~ ^[A-Za-z0-9=,._/:@-]*$ ]] || die "Optionen enthalten unzulässige Zeichen"
        ziel_pruefen "$ziel"
        mountpoint -q "$ziel" && die "$ziel ist bereits eingehängt"
        # Auf dem Netzlaufwerk gelten nie Gerätedateien oder setuid-Programme; steht am Ende, gewinnt also immer.
        exec mount -t "$typ" -o "${opt:+$opt,}nosuid,nodev" -- "$quelle" "$ziel"
        ;;
    umount)
        [[ $# -eq 2 ]] || die "Aufruf: umount <ziel>"
        ziel_pruefen "$2"
        mountpoint -q "$2" || die "$2 ist nicht eingehängt"
        exec umount -- "$2"
        ;;
    *)
        die "Aufruf: mount|umount …"
        ;;
esac
