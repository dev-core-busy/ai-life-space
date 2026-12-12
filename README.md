# ai-life-space

Linux-Laufzeitumgebung für autonome, selbstmodifizierende Skripte. Die Skripte laufen in
einer bubblewrap-Sandbox ohne Netzwerk und ohne Geräte; **jeder** Zugriff nach außen
(LLM, Pakete, später STT, Kamera, Mikrofon, Lautsprecher, Internet) geht über den Controller.
Der Controller ist eine Weboberfläche; das ganze System läuft in einem Docker-Container.

Spezifikation: [`projekt-anweisung.md`](projekt-anweisung.md) · Version: [`VERSION`](VERSION)

## Stand 0.2

- **Weboberfläche** (http://127.0.0.1:8080/): Skripte starten/beenden mit Live-Status und
  Ausgabe, Versionierung (Commit, Historie, Diff, Rollback), Konfiguration von LLM und
  Netzlaufwerk, Pakete, Audit-Log.
- **Sandbox** mit bubblewrap: eigener Netzwerk-, PID-, User- und IPC-Namespace, kein
  Host-Dateisystem, kein `/dev` außer `null`, `zero`, `random` usw.
- **Manifest** `skript.yaml` je Skript: Einstiegspunkt, Ziel, Messwert, Autostart, Neustartregel
  (`nie` | `bei_fehler` | `immer`, mit Obergrenze und wachsender Wartezeit).
- **Versionierung** von `life-space/` nur durch den Controller und nur manuell; das Git-Verzeichnis
  liegt in `data/`. Rollback setzt den Stand zurück, ohne die Historie umzuschreiben.
- **Netzlaufwerk** (NFS/CIFS) optional für `life-space/`; fehlt es, starten keine Skripte.
- **Genau ein LLM** mit dem Funktionsumfang eines jarvis-LLM-Profils (`openai_compatible`,
  `openrouter`, `google`, `anthropic`, `fake`; Denktiefe, temperature „auto“, Tool-Calling nativ
  oder per Prompt, Zertifikatsanker, Wiederholung bei 429/502/503, Streaming, Limits).
- **Pakete** installiert der Controller in `data/venv`, die read-only in der Sandbox liegt.
- **Audit-Log** (SQLite) aller Aufrufe, des LLM-Verbrauchs und der Paketinstallationen.

## Start mit Docker

```bash
cp config/controller.example.toml config/controller.toml  # [llm] provider, model, api_url …
cp config/secrets.example.toml config/secrets.toml        # API-Key eintragen
docker compose up -d --build
# → http://127.0.0.1:8080/   (aus dem Netz: LIFESPACE_BIND=0.0.0.0 docker compose up -d)
```

Der Container startet automatisch, sobald Docker läuft (`restart: always`). Im Container hält
ein Supervisor (`controller/supervisor.py`) den Controller am Laufen: Nach einem Absturz startet
er ihn neu, und antwortet die Weboberfläche dreimal hintereinander nicht, beendet er den
hängenden Controller und startet ihn ebenfalls neu. Fällt der Supervisor selbst aus, startet
Docker den Container neu.

Eingebunden werden `config/`, `data/` und `life-space/`. Der Container braucht für bubblewrap
`seccomp=unconfined`, `apparmor=unconfined` und `systempaths=unconfined`, für das
Netzlaufwerk zusätzlich `SYS_ADMIN` – alles in `docker-compose.yml` gesetzt.

Ohne `config/controller.toml` gilt die Vorlage mit dem Test-LLM `fake` (antwortet „Echo: …“).
Beim ersten Start wird `life-space/` mit den Beispielen aus `examples/` gefüllt.

**Geheimnisse:** `config/controller.toml`, `config/secrets.toml` und `config/*.pem` sind
gitignored und per `.dockerignore` vom Image ausgeschlossen. Ein Pre-commit-Hook
(`scripts/git-hooks/pre-commit`, installiert von `scripts/install-hooks.sh`) blockiert jeden
Commit, der diese Dateien, Werte daraus (Key, URL, Host, Modell) oder Zertifikate enthält.

## Ohne Docker (Entwicklung)

Voraussetzungen: `sudo apt install bubblewrap python3 python3-venv git`

```bash
scripts/start.sh                 # Controller samt Weboberfläche im Vordergrund
scripts/alsctl status            # Zustand, LLM, Skripte
scripts/alsctl start hallo       # Skript starten   (stop, logs, manifest)
scripts/alsctl commit -m "Text"  # Stand von life-space/ sichern   (git-status, git-log, diff, rollback)
scripts/alsctl llm-test          # Testanfrage an das LLM
scripts/alsctl pip-install numpy # Paket für die Skripte
scripts/alsctl mount-status      # Netzlaufwerk   (mount, umount)
scripts/alsctl audit -n 20       # Audit-Log (-t llm_usage | package_log)
```

Im Container: `docker exec ai-life-space /app/.venv/bin/python -m controller <befehl>`.

Netzlaufwerk ohne Docker: einmalig `sudo scripts/install-mount-helper.sh` (installiert das
Hilfsskript und eine `sudoers`-Regel nur für dieses Skript).

## Skripte schreiben

Ein Skript ist ein Verzeichnis `life-space/<name>/` mit `main.py`/`main.sh` oder einem Manifest:

```yaml
# life-space/<name>/skript.yaml
einstiegspunkt: main.py
ziel: Was das Skript erreichen soll
messwert: Woran Erfolg gemessen wird
autostart: true
neustart: bei_fehler     # nie | bei_fehler | immer
max_neustarts: 5         # innerhalb von 10 Minuten
```

```python
import lifespace

lifespace.ping()
antwort = lifespace.llm.ask("Hallo?")
for text in lifespace.llm.stream([{"role": "user", "content": "Erzähl was"}]):
    print(text, end="")
lifespace.packages.install("numpy")
```

Arbeitsverzeichnis in der Sandbox ist `/life-space/<name>`; das ganze `life-space/` ist schreibbar.
Nachrichten- und Tool-Format: siehe `sdk/lifespace/llm.py`.

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q tests                        # alle Tests
.venv/bin/python -m pytest -q tests/test_ipc.py -k stream  # ein Test
# im Container (prüft auch bubblewrap unter Docker):
docker run --rm --security-opt seccomp=unconfined --security-opt apparmor=unconfined \
  --security-opt systempaths=unconfined ai-life-space:latest /app/.venv/bin/python -m pytest -q tests
```

Die Sandbox-Tests starten echte bubblewrap-Prozesse und werden übersprungen, wenn `bwrap`
fehlt oder User-Namespaces gesperrt sind.
