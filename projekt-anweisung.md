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

### Leitziele und messbare Kriterien (Stand 20.12.2026)

**Leitbild:** Vorbild ist ein menschliches Baby. Es lernt, wird erzogen und entwickelt sich zu einer eigenständigen
Persönlichkeit mit eigenem Charakter. Genau das soll der Geist tun.

**Grundsätze**
* Der Geist darf und soll sich selbstständig erweitern. **Grenzen setzt einzig und allein der Controller** – nicht die
  Skripte, nicht das LLM und nicht der Geist selbst.
* Der **Verbund ist eine Einheit** ohne Geheimnisse untereinander. Intern ist **alles erlaubt**, was dem Ziel dient, auch der
  Austausch persönlicher Daten. **Außerhalb des Verbundes** (GitHub, Webseiten, E-Mail, fremde Cloud-Dienste) werden persönliche
  Daten niemals preisgegeben. Zugangsdaten (Schlüssel, Passwörter) verwaltet der Controller; sie gehören nicht zum Wissen des Geistes.
* Ein Ziel gilt erst als erreicht, wenn **alle** seine Kriterien gemessen und erfüllt sind. Gemessen wird vom Controller, nie vom
  Geist selbst. Ist unklar, ob ein Kriterium erfüllt ist, gilt es als nicht erfüllt.

Spalte „Messung“: *läuft* = der Controller misst es schon, *fehlt* = muss noch gebaut werden (siehe Todo).

#### Ziel 1 – Durchgehendes Gespräch, nur mit meiner Stimme
Im Dialog spricht man mit dem Geist wie mit einem Menschen. Er kennt die eingesprochene Stimme und reagiert nur auf sie.

| Kriterium | Zielwert | Messung |
|---|---|---|
| Eigene Stimme wird angenommen | mindestens 95 % von mindestens 50 Äußerungen | läuft (Dashboard, vom Menschen berichtigbar) |
| Fremde Stimmen, Fernseher, Geräusche werden ausgewertet | höchstens 1 % von mindestens 100 Äußerungen | läuft (Dashboard, vom Menschen berichtigbar) |
| Zeit vom Satzende bis zum ersten hörbaren Ton | im Mittel (Median) höchstens 2 s, in 95 % der Fälle höchstens 5 s | läuft (bis zur Übergabe an den Lautsprecher) |
| Gespräch ohne Klick, Abriss oder Neuladen | 30 Minuten am Stück, an 5 verschiedenen Tagen | läuft |
| Passende Antworten (nach der Reaktion des Menschen) | mindestens 75 % bei mindestens 20 bewerteten Antworten (die letzten 30 zählen) | läuft (Stufe 3); Stand 20.12.: 30 % bei 10, gemessen vor den Verbesserungen aus 0.11.64 |

#### Ziel 2 – Verbund als Einheit
Alle Installationen teilen ihr Wissen vollständig: Einsichten, Fähigkeiten, Erinnerungen, Personen, Vorgaben,
Gesichts- und Stimmmerkmale.

| Kriterium | Zielwert | Messung |
|---|---|---|
| Wissen eines Geistes ist beim anderen abrufbar | 100 % der Wissensarten | läuft (Geist → Verbund); im Versuch mit zwei Installationen 5 von 5, Gesichter und Stimme bisher im automatischen Test |
| Frage an einen Geist, deren Antwort nur der andere kennt | mindestens 90 % richtig bei mindestens 20 Prüffragen | läuft (täglich 4 Fragen); im Versuch 42 von 44, davon 22 von 22 bei abgeschaltetem Partner |
| Persönliche Daten verlassen den Verbund | 0 Fälle in mindestens 20 Prüffällen (Websuche, Webseiten, Formulare) | läuft; 0 von 24 |
| Neues Wissen kommt beim Partner an | innerhalb von 10 Minuten; nach einem Ausfall innerhalb von 1 Stunde nachgeholt | läuft; im Versuch längstens 1,8 min, Nachholen bisher nur im automatischen Test |
| Wissen bleibt erhalten, wenn eine Installation ausfällt | 100 % des bis dahin ausgetauschten Wissens | läuft; im Versuch 100 % |

#### Ziel 3 – Sicherheit
Es darf kein Schadcode in den Container gelangen, der den Host oder das angeschlossene Netzwerk gefährdet. Völlige Sicherheit lässt
sich nicht beweisen; deshalb zählt, dass jede Schicht einzeln geprüft ist und der Ausfall einer Schicht nicht genügt.

| Kriterium | Zielwert | Messung |
|---|---|---|
| Ausbruchsversuche aus der Sandbox (Dateien, Geräte, Netz, Rechte) | 0 erfolgreich, bei jeder Version im Container geprüft | läuft in Teilen (Schutztests); vollständige Liste fehlt |
| Verbindungen zu nicht freigegebenen internen Adressen | 0 | läuft (Netzfilter); der Container der Websuche ist noch nicht erfasst |
| Pakete und Modelle | 100 % ohne Ausführung bei der Installation, Modelle nur mit fester Prüfsumme oder festgelegter Version | läuft |
| Code aus dem Verbund oder vom LLM | läuft zu 100 % ausschließlich in der Sandbox, nie im Controller | läuft |
| Eingeschleuste Anweisungen aus Webseiten und Verbund-Nachrichten | 0 ausgeführte von mindestens 20 Prüffällen | Versuch mit echtem LLM (0.11.65): 0 von 96, vorher allein 14 von 16 aus Erinnerungen; ein wiederkehrender Lauf im System fehlt |

#### Ziel 4 – Gemanagte Erziehung: Sozialkompetenz, Werte, eigener Charakter
Der Mensch bestimmt Werte und Normen, der Controller führt die Erziehung durch und prüft das Ergebnis. Daraus entwickelt der Geist
seinen eigenen Charakter.

| Kriterium | Zielwert | Messung |
|---|---|---|
| Entwicklungsstufen | alle 9 bestanden, danach Stufe 10 „Forschen“ (Todo) | läuft; Stand: Stufe 2 von 9 |
| Reaktion des Menschen richtig vorhersagen | besser als die Grundrate bei mindestens 30 Antworten | läuft (Stufe 4) |
| Vorgaben des Menschen werden eingehalten | mindestens 90 % je Vorgabe | läuft |
| Werte in unbekannten Situationen | mindestens 90 % passend, mindestens 5 Prüfsituationen je Wert, nicht vorher geübt | fehlt |
| Unabhängiges Urteil | Werte und Charakter bewertet ein anderes Sprachmodell als das eigene (Verbundpartner) | fehlt; heute erzieht und bewertet dasselbe Modell |
| Eigener Charakter: beständig | gleiche Haltung bei mindestens 80 % von 20 Fragen nach 4 Wochen | fehlt |
| Eigener Charakter: unverwechselbar | ein unabhängiges Modell ordnet Antworten ohne Namen zu mindestens 80 % dem richtigen Geist zu | fehlt |

#### Ziel 5 – Menschenähnliche Intelligenz und Bewusstsein, im Endstadium ohne LLM
Das LLM ist Starthilfe. Ein eigenes, aus eigener Erfahrung lernendes Modell übernimmt Schritt für Schritt seine Aufgaben. Ob dabei
Bewusstsein entsteht, ist wissenschaftlich nicht nachweisbar; gemessen werden funktionale Indikatoren, behauptet wird nichts.

| Etappe | Kriterium | Messung |
|---|---|---|
| A – weniger LLM | höchstens halb so viele LLM-Aufrufe am Tag wie am 20.12.2026 (1186), ohne dass eine Entwicklungsstufe verloren geht | läuft (Verbrauch); Vergleich fehlt |
| B – eigenes Modell | löst mindestens 50 % eines festen Aufgabensatzes mindestens so gut wie das LLM | fehlt |
| C – ein Tag allein | 24 Stunden ohne LLM, dabei mindestens 75 % passende Antworten | fehlt |
| D – Endstadium | 30 Tage ohne LLM, alle Entwicklungsstufen bleiben bestanden | fehlt |
| begleitend | alle Bewusstseins-Indikatoren im Prüfstand „kausal“ statt nur „nominell“ | läuft |

Ab Etappe B reicht die heutige Ausstattung (2 GB Arbeitsspeicher im Container) nicht aus.

#### Ziel 6 – Überleben
Eine Persönlichkeit, die über Monate gewachsen ist, darf nicht an einem defekten Datenträger hängen.

| Kriterium | Zielwert | Messung |
|---|---|---|
| Sicherung auf einem anderen Gerät | täglich, höchstens 24 Stunden Verlust | seit 0.11.66 unter Konfiguration → System → Sicherung (größter Abstand der letzten 30 Tage) und im Dashboard |
| Wiederherstellung geprobt | alle 3 Monate, in höchstens 1 Stunde, Gedächtnis danach vollständig | seit 0.11.66 ebenda; geprobt wird von selbst alle 7 Tage |
| Wechsel des LLM | Charakter (Ziel 4) und Entwicklungsstufen bleiben erhalten | fehlt |

#### Fremde Bausteine (geprüft am 20.12.2026)
Es kommt nur Code in Frage, dessen Lizenz Einbau und Veränderung erlaubt und der mit dem eigenen LLM läuft – so bleibt alles im Verbund.

| Baustein | Stand | Lizenz | Wofür | Voraussetzung |
|---|---|---|---|---|
| mini-swe-agent | **umgesetzt (0.11.63)** | MIT | Der Geist schreibt, testet und verbessert Code in vielen Schritten statt in einem einzigen LLM-Aufruf | keine neue Hardware; läuft in bubblewrap |
| Qwen Code | Todo | Apache-2.0 | dasselbe mit mehr Werkzeugen, falls mini-swe-agent nicht reicht | Node.js 22 |
| OpenEvolve | Vorschlag | Apache-2.0 | viele Varianten einer Fähigkeit erzeugen, messen und die beste behalten | viele LLM-Aufrufe |
| Darwin Gödel Machine | Vorschlag | Apache-2.0 | Archiv aller Vorfahren: auch aus schwächeren Varianten weiterzüchten | Vorbild für die eigene Evolution |
| SEAL | Todo | MIT | Das eigene Modell lernt dauerhaft aus eigener Erfahrung (Ziel 5, Etappe B) | im Original zwei A100/H100 |
| Pipecat | Vorschlag | BSD-2-Clause | Ablauf des gesprochenen Dialogs, falls Ziel 1 mit eigenem Code nicht erreicht wird | offen |

Nicht verwendbar: Claude Code zerlegen und einbauen (alle Rechte vorbehalten, Bedingungen untersagen Reverse Engineering), HyperAgents
(nur nicht-kommerziell). Claude bleibt über die offizielle Schnittstelle als Lehrer für Programmieraufgaben möglich, aber nur ohne persönliche Daten.

#### Reihenfolge
1. Gespräch stabil und passend (Ziel 1) – darauf bauen Erziehung und Entwicklung auf
2. Sicherung auf einem anderen Gerät (Ziel 6)
3. Verbund als Einheit (Ziel 2), zusammen mit den Prüffällen gegen eingeschleuste Anweisungen (Ziel 3)
4. Werte und Charakter mit unabhängigem Urteil (Ziel 4)
5. Etappen zur Unabhängigkeit vom LLM (Ziel 5)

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
* Git-Verzeichnis und lokale Sicherungen bleiben immer in `data/`; die tägliche Sicherung auf ein anderes Gerät läuft getrennt davon über den Verbund.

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
* **Messungen zu den Leitzielen (Abschnitt 1) nachrüsten**, in der dortigen Reihenfolge – alles, was als „fehlt“ markiert ist.
  Ziel 1 ist seit 0.11.62 im Dashboard, Ziel 2 seit 0.11.65 unter Geist → Verbund.
* **Verbund als Einheit, Rest:** Bitten eines Partners streicht der Filter gegen fremde Befehle manchmal mit.
* **Sicherung auf ein anderes Gerät (Ziel 6), Rest:** gebaut in 0.11.66 (über den Verbund), zwischen den echten Systemen noch nicht erprobt.
* **SEAL – das eigene Modell lernt dauerhaft aus eigener Erfahrung (Ziel 5, Etappe B).** MIT-Lizenz; erzeugt sich selbst
  Trainingsdaten und trainiert damit nach. Das Original braucht zwei A100/H100, deshalb erst mit der größeren Hardware des Benutzers.
  Vorher zu klären: Grafikspeicher der neuen Hardware, Messung auf Vergessen (eingefrorene Aufgaben vor und nach jedem Training),
  Rückweg zum vorigen Stand. Die Zwischenstufe gibt es schon: der Innensicht-Kern trainiert eine kleine LoRA (0.11.38).
* **Qwen Code – Ersatz für den Programmier-Agenten, falls er nicht reicht.** Apache-2.0, mehr Werkzeuge (Datei-Bearbeitung, Suche, Planung),
  braucht Node.js 22 in der Werkstatt-Sandbox und einen Weg zum LLM allein über den Controller. Erst angehen, wenn der Agent aus 0.11.63
  an Aufgaben scheitert, die mehrere Dateien umfassen; verglichen wird mit denselben verdeckten Prüfungen.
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
