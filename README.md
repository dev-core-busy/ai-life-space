# ai-life-space

Linux-Laufzeitumgebung für autonome, selbstmodifizierende Skripte. Die Skripte laufen in
einer bubblewrap-Sandbox ohne Netzwerk und ohne Geräte; **jeder** Zugriff nach außen
(LLM, Pakete, später STT, Kamera, Mikrofon, Lautsprecher, Internet) geht über den Controller.

Spezifikation: [`projekt-anweisung.md`](projekt-anweisung.md) · Version: [`VERSION`](VERSION)

## Stand 0.1

- Sandbox mit bubblewrap: eigener Netzwerk-, PID-, User- und IPC-Namespace, kein Host-Dateisystem,
  kein `/dev` außer `null`, `zero`, `random` usw.
- IPC über Unix Domain Socket: JSON-RPC 2.0, binäre Frames für spätere Audio/Video-Daten.
  Der Controller ordnet jede Verbindung über `SO_PEERCRED` dem gestarteten Skript zu.
- Genau ein LLM mit dem Funktionsumfang eines jarvis-LLM-Profils: Anbieter
  `openai_compatible` (OpenAI, Ollama, vLLM, LiteLLM …), `openrouter`, `google`, `anthropic`
  oder `fake` (Test); Denktiefe, `temperature` („auto“ = nicht senden), Tool-Calling nativ oder
  per Prompt, Zertifikatsanker, Wiederholung bei 429/502/503, Streaming und
  Request-/Token-Limits pro Minute/Stunde/Tag.
- Python-Pakete installiert der Controller in `data/venv`, die read-only in der Sandbox liegt.
- Audit-Log (SQLite) aller IPC-Aufrufe, LLM-Verbrauch und Paketinstallationen.

## Voraussetzungen

Debian 13 (oder ein anderes Linux mit erlaubten unprivilegierten User-Namespaces):

```bash
sudo apt install bubblewrap python3 python3-venv
```

## Start

```bash
cp config/controller.example.toml config/controller.toml  # [llm] provider, model, api_url …
cp config/secrets.example.toml config/secrets.toml        # API-Key eintragen
scripts/start.sh                                          # Controller im Vordergrund
```

Ohne `config/controller.toml` gilt die Vorlage mit dem Test-LLM `fake` (antwortet mit „Echo: …“).

**Geheimnisse:** `config/controller.toml`, `config/secrets.toml` und `config/*.pem` sind
gitignored. Zusätzlich blockiert ein Pre-commit-Hook (`scripts/git-hooks/pre-commit`,
installiert von `scripts/start.sh` bzw. `scripts/install-hooks.sh`) jeden Commit, der diese
Dateien, Werte daraus (Key, URL, Host, Modell) oder Zertifikate enthält.

Beim ersten Start wird `life-space/` angelegt und mit den Beispielen aus `examples/` gefüllt.

## Verwaltung

```bash
scripts/alsctl status            # Zustand, LLM, Skripte
scripts/alsctl list              # Skripte in life-space/
scripts/alsctl start hallo       # Skript in der Sandbox starten
scripts/alsctl logs hallo        # Ausgabe
scripts/alsctl stop hallo        # sofort beenden (SIGKILL)
scripts/alsctl pip-install numpy # Paket für die Skripte installieren
scripts/alsctl audit -n 20       # Audit-Log (-t llm_usage | package_log)
```

## Skripte schreiben

Ein Skript ist ein Verzeichnis `life-space/<name>/` mit `main.py` (oder `main.sh`).
Arbeitsverzeichnis in der Sandbox ist `/life-space/<name>`; das ganze `life-space/` ist schreibbar.

```python
import lifespace

lifespace.ping()
antwort = lifespace.llm.ask("Hallo?")
for text in lifespace.llm.stream([{"role": "user", "content": "Erzähl was"}]):
    print(text, end="")
lifespace.packages.install("numpy")
```

Nachrichten- und Tool-Format: siehe `sdk/lifespace/llm.py`.

## Entwicklung

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q tests                       # alle Tests
.venv/bin/python -m pytest -q tests/test_sandbox.py       # eine Datei
.venv/bin/python -m pytest -q tests/test_ipc.py -k stream # ein Test
```

Die Sandbox-Tests starten echte bubblewrap-Prozesse und werden übersprungen, wenn `bwrap`
fehlt oder User-Namespaces gesperrt sind.
