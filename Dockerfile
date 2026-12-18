# ai-life-space – Controller samt Weboberfläche und Sandbox in einem Container.
FROM debian:trixie-slim

ARG UID=1000
ARG GID=1000
# Git-Commit des gebauten Stands (vom Installer gesetzt) – der Updater erkennt so, dass dieser
# Stand schon läuft, und installiert ihn nicht noch einmal.
ARG LIFESPACE_COMMIT=""

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-venv bubblewrap git sudo ca-certificates nfs-common cifs-utils ffmpeg openssh-client nftables \
 && rm -rf /var/lib/apt/lists/*

# Controller läuft unprivilegiert; nur das Mount-Hilfsskript darf er per sudo aufrufen.
# audio/video: Zugriff auf durchgereichte Geräte (/dev/snd, /dev/video*) – nur der Controller,
# die Sandbox sieht kein /dev.
RUN (getent group "${GID}" >/dev/null && groupmod -n lifespace "$(getent group "${GID}" | cut -d: -f1)" || groupadd -g "${GID}" lifespace) \
 && useradd -m -u "${UID}" -g "${GID}" -G audio,video -s /bin/bash lifespace
# Skripte laufen als eigener Benutzer "skript": keine Geräte-Gruppen, nur die gemeinsame Gruppe
# "lifespace" (Zugriff auf life-space/ und den IPC-Socket). Start und Signale nur über feste
# Root-Hilfsskripte, die ausschließlich bwrap starten bzw. nur Prozesse von "skript" signalisieren.
# UID 1001, außer der Controller-Benutzer hat sie schon.
RUN skript_uid=1001; [ "${UID}" = 1001 ] && skript_uid=1002; \
    useradd -M -u "$skript_uid" -g "${GID}" -s /usr/sbin/nologin skript
COPY scripts/mount-helper.sh /usr/local/sbin/ai-life-space-mount
COPY scripts/sandbox-run.sh /usr/local/sbin/ai-life-space-run
COPY scripts/sandbox-signal.sh /usr/local/sbin/ai-life-space-signal
COPY scripts/netz-start.py /usr/local/sbin/ai-life-space-start
RUN chmod 0755 /usr/local/sbin/ai-life-space-* \
 && install -d -m 0700 /var/lib/ai-life-space-netz \
 && printf '%s\n' \
      "Defaults:lifespace !use_pty, !syslog" \
      "lifespace ALL=(root) NOPASSWD: /usr/local/sbin/ai-life-space-mount, /usr/local/sbin/ai-life-space-run, /usr/local/sbin/ai-life-space-signal, /usr/local/sbin/ai-life-space-start \"\"" \
      "Defaults!/usr/local/sbin/ai-life-space-start !pam_session, !pam_setcred, env_keep += \"LIFESPACE_* PYTHONUNBUFFERED TZ LANG\"" \
      > /etc/sudoers.d/ai-life-space \
 && chmod 0440 /etc/sudoers.d/ai-life-space \
 && visudo -cf /etc/sudoers.d/ai-life-space

WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN python3 -m venv /app/.venv \
 && /app/.venv/bin/pip install --no-cache-dir -r requirements-dev.txt

# Projektcode (ohne Geheimnisse, siehe .dockerignore)
COPY . .
RUN printf '%s\n' "${LIFESPACE_COMMIT}" > /app/COMMIT \
 && mkdir -p /app/data /app/life-space /app/config /run/ai-life-space \
 && chown -R lifespace:lifespace /app /run/ai-life-space

USER lifespace
ENV LIFESPACE_SANDBOX_BENUTZER=skript \
    LIFESPACE_WEB_HOST=0.0.0.0 \
    LIFESPACE_WEB_PORT=8080 \
    PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD /app/.venv/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/', timeout=4)" || exit 1
# Setzt den Netzfilter und startet dann unprivilegiert den Supervisor; der startet den Controller und startet ihn nach
# Absturz oder Hängen neu.
CMD ["sudo", "-n", "/usr/local/sbin/ai-life-space-start"]
