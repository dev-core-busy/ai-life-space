# ai-life-space – Controller samt Weboberfläche und Sandbox in einem Container.
FROM debian:trixie-slim

ARG UID=1000
ARG GID=1000

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-venv bubblewrap git sudo ca-certificates nfs-common cifs-utils ffmpeg \
 && rm -rf /var/lib/apt/lists/*

# Controller läuft unprivilegiert; nur das Mount-Hilfsskript darf er per sudo aufrufen.
# audio/video: Zugriff auf durchgereichte Geräte (/dev/snd, /dev/video*) – nur der Controller,
# die Sandbox sieht kein /dev.
RUN groupadd -g "${GID}" lifespace \
 && useradd -m -u "${UID}" -g "${GID}" -G audio,video -s /bin/bash lifespace
COPY scripts/mount-helper.sh /usr/local/sbin/ai-life-space-mount
RUN chmod 0755 /usr/local/sbin/ai-life-space-mount \
 && echo "lifespace ALL=(root) NOPASSWD: /usr/local/sbin/ai-life-space-mount" > /etc/sudoers.d/ai-life-space \
 && chmod 0440 /etc/sudoers.d/ai-life-space \
 && visudo -cf /etc/sudoers.d/ai-life-space

WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN python3 -m venv /app/.venv \
 && /app/.venv/bin/pip install --no-cache-dir -r requirements-dev.txt

# Projektcode (ohne Geheimnisse, siehe .dockerignore)
COPY . .
RUN mkdir -p /app/data /app/life-space /app/config /run/ai-life-space \
 && chown -R lifespace:lifespace /app /run/ai-life-space

USER lifespace
ENV LIFESPACE_WEB_HOST=0.0.0.0 \
    LIFESPACE_WEB_PORT=8080 \
    PYTHONUNBUFFERED=1
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD /app/.venv/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/', timeout=4)" || exit 1
# Der Supervisor startet den Controller und startet ihn nach Absturz oder Hängen neu.
CMD ["/app/.venv/bin/python", "-m", "controller.supervisor"]
