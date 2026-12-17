# Projekt-Spezifikation: `ai-life-space` (Isolierte Laufzeitumgebung für selbstmodifizierende Skripte)

## 1. Projektziel & Repository-Struktur
Entwickle das System **`ai-life-space`** unter dem Projektpfad/Repository **`dev-core-busy/ai-life-space`**.
Ziel ist eine abgesicherte Linux-Laufzeitumgebung, in der autonome Skripte innerhalb eines streng isolierten Verzeichnisses (`life-space/`) laufen, sich selbstständig bearbeiten und optimieren dürfen und für **jegliche** Außenkommunikation (LLM, STT, Hardware, Internet, Pakete) zwingend über einen zentralen **Controller** (Proxy) gehen müssen.

### Verzeichnisstruktur
```text
dev-core-busy/ai-life-space/
├── controller/             # Backend-Service (Proxy, Sandbox-Manager, Hardware-Gateway, JSON-RPC-API, Git-Verwaltung)
├── ui/                     # Web-GUI für Konfiguration, Monitoring & Logs
├── sdk/                    # Python-Client-Bibliothek für die Skripte (wird read-only in die Sandbox gemountet)
├── examples/               # Beispiel-Skripte inkl. Manifest (werden bei der Initialisierung nach life-space/ kopiert)
├── config/                 # Konfigurationsdateien & Threat-Intelligence-Blocklists (Secrets-Datei ist gitignored)
├── scripts/                # Setup-, Installations-, Mount- und System-Hilfsskripte, systemd-Unit
├── tests/                  # Tests inkl. simulierter Hardware
├── data/                   # Laufzeitdaten des Controllers (gitignored): SQLite, Git-Verzeichnis, Paket-venv, Sicherungen
├── life-space/             # Sandbox-Verzeichnis der autonomen Skripte (gitignored, optional auf Netzlaufwerk)
└── README.md               # Architektur-, Setup- und Sicherheitsdokumentation
```

**Trennung:** Alles außer `life-space/` gehört zum Projekt und zur Ausführung des Controllers. Die Skripte sehen ausschließlich `life-space/` (schreibbar) sowie read-only `sdk/`, die Paket-venv und die benötigten Runtimes.

---

## 2. Kernarchitektur & Linux-Isolation (Strikte Sandbox)

### 2.1 Verzeichnis- & Prozess-Isolation
* **Plattform:** Linux (Ziel: Debian 13).
* **Sandbox-Verzeichnis (`life-space/`):** Skripte dürfen Dateien innerhalb dieses Verzeichnisses lesen, erstellen, ausführen und sich selbstständig umschreiben/verbessern.
* **Strikte Dateisystem-Isolation:** Durch Einsatz von **Linux Namespaces / Bubblewrap (`bwrap`)** (und unprivilegiertem System-User ohne `audio`/`video`-Gruppenrechte) wird sichergestellt, dass Skripte ausschließlich `life-space/` sowie read-only `sdk/`, die Paket-venv und benötigte Runtimes (Python/Bash) sehen. Kein Zugriff auf das Host-Dateisystem oder `/dev`-Geräte (Kamera, Mikrofon, Lautsprecher).
* **Netzwerk-Isolation (`--unshare-net`):** Jedes Skript läuft in einem eigenen Network-Namespace **ohne jegliche Netzwerkschnittstelle**. Direkte TCP/UDP/HTTP-Verbindungen schlagen auf Kernel-Ebene fehl.
* **Einziger Kommunikationskanal (IPC):** Der Controller stellt einen **Unix Domain Socket** (`/run/ai-life-space/ipc.sock`) bereit, der als einzige Brücke in die Sandbox gemountet wird. Alle Skripte kommunizieren ausschließlich über diesen Socket bzw. das SDK mit dem Controller. Der Controller ordnet jede Verbindung über die Prozess-ID des Aufrufers (`SO_PEERCRED`) dem gestarteten Skript zu (für Monitoring, Limits und Logs).

### 2.2 Optionales Netzlaufwerk
* `life-space/` kann optional vom Controller auf ein Netzlaufwerk (NFS oder SMB/CIFS) gemountet werden.
* Konfiguration in der GUI: Typ, Quelle, Mount-Optionen, Zugangsdaten (in der Secrets-Datei).
* Der Controller mountet vor dem Start der Skripte und hängt auf Anforderung wieder aus. Der Mount-Status wird in der GUI angezeigt.
* Fehlt der Mount oder bricht er weg, startet der Controller keine Skripte bzw. stoppt laufende, damit nichts in das leere lokale Verzeichnis geschrieben wird.
* Das Mounten erfordert Root-Rechte: Es erfolgt über ein festes Hilfsskript (`scripts/mount-life-space.sh`) mit einer eng gefassten `sudoers`-Regel oder über eine systemd-Mount-Unit. Der Controller selbst läuft ohne Root.
* Git-Verzeichnis und Sicherungen bleiben immer lokal in `data/`.

### 2.3 Python-Pakete
* In der Sandbox ist kein `pip install` möglich (kein Netzwerk).
* Skripte fordern Pakete über `sdk.packages.install("<paket>")` an. Der Controller installiert sie in die venv unter `data/`, die read-only in die Sandbox gemountet wird. Jede Installation wird protokolliert.

---

## 3. Der Controller (Zentraler Proxy & Ressourcen-Gateway)

Der Controller läuft auf dem Host-System (außerhalb der Sandbox) als eigener Benutzer ohne Root-Rechte (Mitglied in `audio`/`video`), verwaltet alle sensiblen Zugangsdaten und ist der **einzige** Weg zu allen Schnittstellen. Hardware wird ausschließlich vom Controller geöffnet und an die Skripte verteilt.

### 3.1 IPC-Protokoll
* **Steuerung:** JSON-RPC 2.0 über den Unix Domain Socket.
* **Streams:** Audio- und Videodaten als binäre Frames mit Längenpräfix auf derselben Verbindung (bei Bedarf Shared Memory für Videoframes).
* **Ereignisse:** Der Controller schickt abonnierte Ereignisse (Auslöser, Nachrichten anderer Skripte) über dieselbe Verbindung an die Skripte.

### 3.2 Schnittstellen
1. **LLM:**
   * Es gibt **genau ein aktives LLM**: eine **Default**-Konfiguration und optional eine **Fallback**-Konfiguration, die einspringt, wenn das Default nicht erreichbar ist (Verbindungsfehler, Zeitüberschreitung, 5xx, 429). Beide sind im Controller konfigurierbar. Skripte haben keine Modellauswahl und kennen keine API-Keys.
   * **Dynamische Modellnamen:** Der Controller fragt die angebotenen Modelle ab; bietet ein Anbieter nur ein Modell an, wird es verwendet, auch wenn der hinterlegte Name abweicht.
   * Konfigurierbar: API-Endpunkt (z. B. OpenAI-kompatibel, Anthropic, lokales Ollama/vLLM), API-Key, Modellname, System-Prompt, Temperatur sowie Token-/Rate-Limits pro Zeitraum.
   * Unterstützt Streaming und Tool-Calling.
   * **Vision:** `sdk.llm.see(frame, prompt)` schickt ein Kamerabild an dasselbe LLM (es muss multimodal sein).
   * **Embeddings** über dasselbe LLM, sofern der Endpunkt sie anbietet – sonst (umgesetzt in 0.11.33) über ein lokales Modell im Controller (multilingual-e5-small, fester Katalog mit Prüfsumme) für die semantische Gedächtnissuche.
   * Die Auswertung von Audio- und Videodaten erfolgt vorerst ausschließlich über dieses LLM (bzw. für Sprache über das STT).
2. **Mikrofon:**
   * Controller öffnet das konfigurierte Audio-Eingabegerät (ALSA/PulseAudio/PipeWire-Device, Abtastrate, Aufnahmedauer/-stream) genau einmal und verteilt die Daten an alle abonnierenden Skripte.
   * Liefert Audiodaten oder Transkriptionen (über das STT).
3. **STT (Spracherkennung):**
   * Das vorhandene STT wird im Controller konfiguriert (Endpunkt bzw. Aufruf, Sprache, Parameter).
4. **Videokamera:**
   * Controller öffnet das konfigurierte Video-Device (z. B. `/dev/video0`, Auflösung, FPS) genau einmal und verteilt Einzelbilder oder Streams an alle abonnierenden Skripte.
5. **Lautsprecher:**
   * Controller nimmt Audiodaten entgegen und spielt sie über das konfigurierte Ausgabegerät ab (inkl. Lautstärkeregelung).
   * Mehrere Anfragen laufen über eine Warteschlange mit Prioritäten.
   * **TTS** (lokal mit Piper) folgt in einer späteren Version.
6. **Internet-Proxy (Blocklists + KI-Bewertung):**
   * Keine statische Domain-Whitelist.
   * **Stufe 1 (Threat Intelligence Blocklists):** Der Controller lädt und aktualisiert bekannte Open-Source-Schadseiten-Listen (HaGeZi Threat Intelligence Feeds, abuse.ch URLhaus über den Spiegel von malware-filter) und blockiert Treffer sofort.
   * **Stufe 2 (KI-Bewertung):** Unbekannte Domains werden vor der Weiterleitung vom LLM hinsichtlich Vertrauenswürdigkeit bewertet. Das Ergebnis wird pro Domain mit Ablaufzeit zwischengespeichert. Stufe 2 ist in der GUI abschaltbar.
   * **Abruf:** `sdk.web.fetch(url, mode="raw"|"text")` – im Modus `text` liefert der Controller den extrahierten Seitentext.
   * **Suche:** `sdk.web.search(query)` über eine im Controller konfigurierte Such-API.
   * **Optional:** Headless-Browser für Seiten, die JavaScript benötigen.
   * **Verlaufsprotokoll:** Jede angefragte URL wird mitsamt Zeitstempel, anfragendem Skript, Filterquelle, KI-Begründung und Status (`ERLAUBT` / `BLOCKIERT`) gespeichert.
7. **Pakete:** siehe 2.3.

### 3.3 Auslöser (Ereignisse)
Skripte können Ereignisse abonnieren, statt ständig abzufragen:
* Weckwort / Sprachaktivität (Mikrofon)
* Bewegung vor der Kamera
* Timer und Cron-Zeitpläne
* Nachrichten anderer Skripte (`sdk.events.publish/subscribe`)

---

## 4. Skripte, Selbstoptimierung & Stabilität

### 4.1 Manifest
Jedes Skript hat ein Manifest (`skript.yaml`) mit: Einstiegspunkt, Ziel, Messwert (wie Erfolg gemessen wird), Autostart, Zeitplan, Neustartregel und abonnierten Auslösern.

### 4.2 Selbstoptimierung
* Skripte ändern sich über `sdk.self.propose_change(...)`:
  1. Der Controller sichert den aktuellen Stand der betroffenen Dateien unter `data/` (außerhalb der Sandbox, unabhängig von Git).
  2. Er startet die neue Version in einer Test-Sandbox und führt die Tests bzw. die Bewertung aus dem Manifest aus.
  3. Ist die neue Version besser, wird sie übernommen; sonst bleibt der alte Stand, und der Fehlschlag wird protokolliert.
  4. Wirksam wird die Änderung beim nächsten Start; das Skript kann sich mit `sdk.self.restart()` sofort neu starten lassen.
* **Automatische Rücknahme:** Stürzt ein Skript nach einer Änderung mehrfach ab, stellt der Controller den zuletzt gesicherten funktionierenden Stand wieder her.
* Die Historie jeder Änderung (was geändert wurde, Messwert vorher/nachher) wird gespeichert.

### 4.3 Gedächtnis & Zusammenarbeit
* **Gedächtnis:** `sdk.memory` als Schlüssel-Wert-Speicher im Controller, der Neustarts und Selbständerungen übersteht; optional mit semantischer Suche über Embeddings.
* **Neue Skripte:** `sdk.process.spawn(...)` legt neue Skripte an und startet sie.
* **Kommunikation zwischen Skripten:** über `sdk.events` (siehe 3.3).

### 4.4 Git-Versionierung
* Das Git-Verzeichnis liegt in `data/` (außerhalb der Sandbox), Arbeitsverzeichnis ist `life-space/`. Skripte haben keinen Zugriff auf Git.
* **Commits erfolgen ausschließlich durch den Controller, vorerst nur manuell** (bis zur GUI über die Controller-API/CLI, danach per Button in der GUI).
* Diffs sind jederzeit einsehbar, ein Rollback auf jeden früheren Commit ist möglich.

### 4.5 Ressourcen-Limits
* Begrenzung von CPU-Zeit, RAM-Verbrauch und Prozessanzahl pro Skript über `cgroups`, um Endlosschleifen und Fork-Bomben abzufangen.

### 4.6 LLM-Budget & Rate-Limiting
* Konfigurierbare Obergrenzen für API-Requests und Token-Verbrauch pro Minute/Stunde/Tag.

### 4.7 Optionaler Human-in-the-Loop-Modus
* Ein globaler Schalter in der GUI, mit dem kritische Aktionen (z. B. Übernahme einer Selbständerung oder erstmaliger Aufruf unbekannter Domains) vor der Ausführung eine manuelle Bestätigung in der Oberfläche erfordern.

---

## 5. Grafische Oberfläche (Web-GUI) & Monitoring

Moderne, reaktionsschnelle Web-GUI (FastAPI-Backend mit WebSockets + cleanes Web-Frontend) mit folgenden Bereichen:

1. **Live-Monitoring & Prozesskontrolle:**
   * Echtzeit-Übersicht aller laufenden und gestoppten Skripte in `life-space/`.
   * Live-Statusanzeige: CPU/RAM-Auslastung und welche Schnittstelle (LLM, STT, Kamera, Mikrofon, Lautsprecher, Internet) ein Skript gerade nutzt.
   * Live-Ausgabe von `stdout`/`stderr` jedes Skripts.
   * Aktions-Buttons: Skript starten, pausieren, **sofort beenden (`SIGKILL`)**.
2. **Schnittstellen- & Controller-Konfiguration:**
   * Formulare für alle Parameter: LLM (URL/Key/Modell), STT, Kamera, Mikrofon, Lautsprecher, Rate-Limits, Human-in-the-Loop, Stufe 2 des Proxys, Such-API, Netzlaufwerk.
3. **Internet-Proxy-Verlauf & KI-Bewertungs-Log:**
   * Durchsuchbare Tabelle aller angefragten Internetseiten inklusive Status, Filterquelle (Blocklist vs. KI-Bewertung) und Begründung der KI.
4. **Audit-Log & Code-Historie:**
   * Chronologisches Aktivitätsprotokoll aller IPC-Aufrufe und Selbständerungen.
   * Diff-Viewer, Button für manuellen Commit und **Rollback-Button** auf frühere Commits.
5. **Selbstoptimierung:**
   * Pro Skript Messwerte und Historie der Änderungen (was wurde geändert, was hat es gebracht).

---

## 6. Implementierungs-Vorgaben für Claude Code
1. **Saubere Architektur:** Trenne strikt zwischen unprivilegiertem Sandbox-Code (`life-space/`), IPC-Protokoll (JSON-RPC 2.0 + binäre Frames über Unix Domain Socket) und Controller (`controller/`).
2. **Technik:** Python 3 und FastAPI für Controller und GUI-Backend, SQLite für Logs, Verlauf, Optimierungshistorie und Gedächtnis.
3. **SDK & Beispiel-Skript:** Lege in `sdk/` eine gut dokumentierte Python-Client-Bibliothek an sowie in `examples/` ein erstes Beispiel-Skript mit Manifest, das demonstriert, wie es über den Controller eine Anfrage stellt und sich über `sdk.self.propose_change` selbst anpasst.
4. **Deployment & Start:** Das komplette Projekt läuft in **einem Docker-Container** (`Dockerfile`, `docker-compose.yml`); der Controller ist als **HTML-Seite** (Web-GUI) ausgebildet. `config/`, `data/` und `life-space/` werden eingebunden; Geheimnisse kommen nie ins Image. Für die Entwicklung ohne Docker startet `scripts/start.sh` den Controller samt Web-GUI direkt. Klare Anleitung in `README.md`.
5. **Tests & Entwicklung ohne Hardware:** Simulierte Kamera, simuliertes Mikrofon und simulierter Lautsprecher, damit alles ohne echte Geräte entwickelt und getestet werden kann.

---

## 7. Meilensteine
* **0.1:** Sandbox, IPC, LLM, Pakete
* **0.2:** Manifest, manuelle Git-Commits, Rollback, Netzlaufwerk, Web-GUI (Grundausbau), Docker
* **0.3:** Selbstoptimierung, Gedächtnis, Ereignisse
* **0.4:** Internet-Proxy
* **0.5:** Hardware (Mikrofon + STT, Kamera, Lautsprecher)
* **0.6:** Web-GUI (Ausbau: Selbstoptimierung, Human-in-the-Loop, Proxy-Verlauf)
* **Später:** TTS (Piper)

* **0.7:** Ressourcen-Limits, eigener Skript-Benutzer
* **0.8:** Signierte Commits, automatische Aktualisierung vom GitHub-Stand (nur gültig signierte Stände)
* **0.9:** Kognitive Architektur in der Sandbox – ein System, das sich selbst in Richtung eines autonomen,
  menschenähnlichen Systems weiterentwickelt: Das LLM liefert Wissen für Kommunikation und Interaktion,
  die Sandbox-Skripte bilden den kognitiven Teil, der Controller die Schnittstelle zur Welt
  (Grundlage: `docs/selbstlernende-systeme.md`)
* **0.10:** Dauerbetrieb und bewusstseins-orientierte Architektur: Umsetzung und kausale Prüfung der
  Indikator-Eigenschaften wissenschaftlicher Bewusstseinstheorien (Grundlage: `docs/bewusstsein-indikatoren.md`)

### Todo
* **Studium (Entwicklungsstufe 10 „Forschen“):** Auf die Oberstufe (0.11.42) folgt ein eigenes Forschungsprojekt,
  geprüft über den Verbund statt durch das eigene LLM:
  - *Vorab registriert:* Forschungsfrage, Hypothese und Methode legt der Geist fest, bevor Daten entstehen; der
    Controller speichert sie unveränderlich (keine nachträglich passend gemachte Hypothese).
  - *Echtes Experiment:* Code in der Sandbox erzeugt Messdaten; Code und Rohdaten verwahrt der Controller.
  - *Replikation:* Ein Verbundpartner führt dasselbe Experiment in seiner eigenen Sandbox aus, der Controller vergleicht
    die Ergebnisse ohne LLM – das tragende Kriterium.
  - *Peer Review:* Der Partner-Geist begutachtet die Arbeit, der Autor überarbeitet und antwortet auf jeden Einwand.
    Die Partner laufen mit verschiedenen Sprachmodellen – das Gutachten ist damit eine wirklich zweite Sicht, nicht
    nur ein zweiter Kontext desselben Modells. Welches Modell begutachtet hat, wird mit dem Gutachten gespeichert.
  - *Kriterium:* eine Arbeit, vom Partner reproduziert, die das Review nach der Überarbeitung besteht. Ohne
    Verbundpartner begutachtet ersatzweise der Mensch (Replikation dann in einer frischen Sandbox).
* **Geordnetes Beenden des Controllers:** Beim Neustart (z. B. für eine Aktualisierung) zuerst die
  Weboberfläche samt Live-Verbindungen (`WS /api/live`) und die Hintergrundaufgaben stoppen, erst danach
  die Datenbanken schließen. Heute kann eine offene Live-Verbindung noch lesen, wenn die Datenbank schon
  zu ist (`sqlite3.ProgrammingError: Cannot operate on a closed database` im Log, ohne Datenschaden).
