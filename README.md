# ai-life-space

Linux-Laufzeitumgebung für autonome, selbstmodifizierende Skripte. Die Skripte laufen in
einer bubblewrap-Sandbox ohne Netzwerk und ohne Geräte; **jeder** Zugriff nach außen
(LLM, Pakete, später STT, Kamera, Mikrofon, Lautsprecher, Internet) geht über den Controller.
Der Controller ist eine Weboberfläche; das ganze System läuft in einem Docker-Container.

Spezifikation: [`projekt-anweisung.md`](projekt-anweisung.md) · Version: [`VERSION`](VERSION)

## Installation (ein Befehl)

```bash
curl -fsSL https://raw.githubusercontent.com/dev-core-busy/ai-life-space/main/install.sh | bash
```

Der Installer ([`install.sh`](install.sh)) richtet ein Linux-System vollständig und betriebsfertig
ein: Er installiert bei Bedarf git, curl und Docker (offizielles Skript von get.docker.com) samt
Compose-Plugin, lädt das Projekt nach `~/ai-life-space` (als root: `/opt/ai-life-space`), legt
`config/controller.toml`, eine leere `config/secrets.toml` und die eigene **SearXNG-Instanz**
(Einstellungen mit eigenem geheimen Schlüssel, JSON-Ausgabe für den Controller) an, baut das Image,
startet beide Container (`restart: always`) und prüft Controller und Websuche. Die
Selbstaktualisierung ist eingeschaltet: Neue Stände von `main` werden über HTTPS geholt und nur mit
gültiger Signatur übernommen. Danach unter
**Konfiguration → LLM** Anbieter, Modell und API-Schlüssel eintragen – bis dahin läuft das Testmodell
`fake`. Geheimnisse liefert der Installer nicht mit.

Erneut ausführen = aktualisieren; Konfiguration, Daten und `life-space/` bleiben erhalten.
Einstellungen über Umgebungsvariablen vor `bash`, z. B. `curl … | LIFESPACE_PORT=9090 bash`:

| Variable | Standard | Bedeutung |
|---|---|---|
| `LIFESPACE_DIR` | `~/ai-life-space` | Installationsverzeichnis |
| `LIFESPACE_BIND` | `127.0.0.1` | Adresse der Oberfläche – `0.0.0.0` nur im vertrauenswürdigen Netz (Passwort, aber unverschlüsseltes HTTP) |
| `LIFESPACE_PORT` | `8080` | Port der Oberfläche |
| `LIFESPACE_NAME` | `ai-life-space` | Name der Container (mehrere Installationen auf einem Rechner) |
| `LIFESPACE_REF` | `main` | Zweig oder Tag, z. B. `v0.10.13` |
| `LIFESPACE_DOCKER_INSTALL` | `1` | `0` = Docker nicht automatisch installieren |
| `LIFESPACE_AUTOUPDATE` | `1` | Selbstaktualisierung von GitHub (HTTPS, nur signierte Commits); `0` = aus |


## Stand 0.12

- **Nichts geht mehr an Token-Mangel verloren (0.12.0):** Ist das LLM-Kontingent erschöpft, warten Aufrufe in einer
  Schlange, statt zu scheitern; das Wichtigste kommt zuerst dran, Wartendes rückt mit der Zeit auf. Reicht das nicht, ruht die
  Aufgabe (Feld `wartet`), ohne einen Versuch zu verbrauchen, und geht von selbst weiter – Ziele, Vorhaben, Lernaufträge,
  Unterricht, Schulprüfungen, Schlaf. Früher nur an einer Störung Gescheitertes wird einmal nachgeholt.
- **Aufgaben nach Priorität (0.12.0):** Geist → Aufgaben zeigt alles, was der Geist zu erledigen hat, in einer Liste. Am Griff
  ziehen ordnet um, dazu „Zuerst“, „Anhalten“, „Streichen“. Dieselbe Reihenfolge gilt, wenn Tokens knapp sind. Auch im
  Gespräch: „Mach zuerst …“.
- **Vertretung (0.12.0):** Wer selten Zeit hat, schaltet unter Konfiguration → System → Geist die Vertretung ein. Der
  Controller bildet sie nach den wirklichen Nachrichten des Menschen; sie beantwortet Hilfe-Bitten und Fragen des Geistes,
  führt Gespräche und gibt Rückmeldung. Sie gibt sich als Vertretung zu erkennen, entscheidet keine Freigaben und legt keine
  Vorgaben fest. Was nur der Mensch wissen kann, sammelt sie unter „Fragen an dich“. Einmal am Tag wird an zurückgehaltenen
  Nachrichten gemessen, ob sie den Menschen besser trifft als bloßes Raten; erst dann gelten Entwicklungsstufen mit ihr als
  vorläufig erreicht. Seit 0.12.1 richtet sie sich nach gezählten Werten statt nach einem Eindruck: Der Controller lost
  Länge, Haltung und Thema jeder Nachricht nach den Häufigkeiten in den echten Nachrichten aus.
  Seit 0.12.12 gelten ihre Nachrichten ohne Bestätigung als passend; „Ich hätte es anders gesagt“ bleibt als freiwillige
  Berichtigung. Frühere Bestätigungen und alle Berichtigungen gehen im Verbund an die Vertretungen der Partner.
- **Schlaf und Träume (0.12.0):** Nachts fasst `schlaf` verwandte Erinnerungen zu einer zusammen. Jeder Satz muss durch die
  Quellen belegt sein, die Quellen bleiben im Archiv. Danach verknüpft er weit auseinanderliegende Erinnerungen zu Träumen:
  gekennzeichnete Vorstellungen, die keine Erinnerung verändern; höchstens eine Idee je Nacht wird zur Anregung.
- **Sparsamer (0.12.0):** Zielschritte tragen das volle Selbstbild nur zu Beginn einer Runde und nennen statt aller nur die
  passenden Fähigkeiten, dafür mit Aufruf. Beim Programmieren werden überholte Fassungen einer Datei nicht weiter mitgeschickt,
  und was die Übernahme verlangt, prüft schon die Werkstatt. Häufige Lesezugriffe stehen im Audit-Log je Minute
  zusammengefasst, Aufrufe werden 14 Tage aufgehoben, Skript-Logs über 20 MB gekürzt.
- **Weboberfläche** (http://127.0.0.1:8080/, Bereiche als Klapp-Container, Hell/Dunkel): Skripte mit Untermenü (starten/beenden mit
  Live-Status und Ausgabe, Filter „selbst entwickelt“; Selbstoptimierung mit Historie, Messwerten, Rücknahme), Dialog mit dem Geist, Geist (Untermenü je Bereich),
  Versionierung (Commit, Historie, Diff, Rollback), Logs mit Untermenü (Ereignisse, Gedächtnis, Audit-Log, Freigaben-Verlauf),
  Konfiguration von LLM, Netzlaufwerk, Paketen und Hardware.
- **Selbstoptimierung:** `lifespace.self.propose_change(...)` – der Controller sichert den alten
  Stand, prüft alt gegen neu in einer Test-Sandbox (Manifest `test`, Messwert) und übernimmt nur
  bessere Versionen; nach mehreren Abstürzen nimmt er die Änderung automatisch zurück.
- **Internet-Proxy:** `lifespace.web.fetch(url)` (Text oder Rohinhalt) und `lifespace.web.search(...)`.
  Jede Domain – auch bei Weiterleitungen – wird geprüft: manuelle Festlegung, Blocklisten (HaGeZi TIF,
  URLhaus), KI-Bewertung durch das LLM (je Domain zwischengespeichert). Verlauf und Urteile in der
  Oberfläche. Suche: eigene SearXNG-Instanz (Compose-Dienst), Ersatz Wikipedia-API; optional Brave.
- **Bewusstseins-orientierte Architektur (0.10):** Das System läuft dauerhaft und lernt fortlaufend.
  Umgesetzt sind die Indikator-Eigenschaften führender Bewusstseinstheorien (Butlin, Long u. a. 2023;
  [`docs/bewusstsein-indikatoren.md`](docs/bewusstsein-indikatoren.md)): Global Workspace mit Engpass
  und globaler Verbreitung (`geist`), rekurrenter Gedankenstrom (`strom`), Metakognition mit
  Realitätsüberwachung und kalibrierter Gewissheit (`metakognition`), Attention Schema
  (`aufmerksamkeit`), Predictive Processing und Handlungsfolgen (`vorhersage`), künstliche Homöostase
  mit Interozeption (`antrieb`) und introspektiver Zugriff auf die echten inneren Zustände. Der
  `pruefstand` prüft die Indikatoren in drei Stufen (fehlt / nominell / kausal) – u. a. per Injektion
  eines Prüfreizes und Introspektionsfrage mit Ground Truth. IIT ist als prinzipbedingt „ausgeschlossen“
  ausgewiesen und zählt nicht mit. **Das ist kein Nachweis von Bewusstsein
  oder Erleben**; ob ein solches System Bewusstsein haben kann, ist wissenschaftlich offen, und das
  System selbst behandelt die Frage ehrlich als offen.
- **Kognitive Architektur (Seite „Geist“):** acht Sandbox-Skripte bilden einen lernenden,
  sich selbst weiterentwickelnden Geist – Grundlage ist die Recherche in
  [`docs/selbstlernende-systeme.md`](docs/selbstlernende-systeme.md):
  `geist` (Grundzyklus: Wahrnehmung → Arbeitsgedächtnis/Global Workspace → Dialog bzw. Ziele mit
  Werkzeugen), `antrieb` (Bedürfnisse und Stimmung, Psi-Theorie), `reflexion` (Einsichten aus
  Erfahrung, ExpeL/Generative Agents), `neugier` (eigene Lernziele, OMNI/Voyager/MAGELLAN),
  `faehigkeiten` (geprüfte Fähigkeitenbibliothek, Voyager), `selbstmodell` (Selbstbild aus
  Messdaten), `wahrnehmung` (Kamera bei Bewegung) und `evolution` (Strategie-Evolution mit Archiv,
  Darwin-/Huxley-Gödel-Machine). Das LLM liefert Sprache und Wissen, die Skripte den kognitiven
  Teil, der Controller die Verbindung zur Welt. Unveränderlich im SDK: Wertekern, Gedächtnis-Aufbau
  (`lifespace.kognition`) und die eingefrorene, deterministische Bewertung (`lifespace.bewertung`).
  Selbständerungen dürfen Test und Bewertungsfelder nicht ändern (Schutz gegen Messwert-Fälschung).
- **Vorgaben (0.11.23):** Dauerhafte Anweisungen des Menschen, wie sich der Geist verhalten soll (Seite „Geist“ →
  Vorgaben). Sie stehen in jedem Gespräch und bei jedem Ziel direkt hinter dem Wertekern und fallen nie heraus. Von Hand
  anlegen, ändern, abschalten oder entfernen (archiviert); im Gespräch erkennt der Geist sie selbst und meldet sie im
  Chat. Skripte können Vorgaben nur lesen: Der Controller übernimmt eine erkannte Vorgabe nur, wenn eine Nachricht des
  Menschen aus der letzten Stunde sie belegt (höchstens 10 je Tag, 100 aktive).
- **Erfüllungsstand der Vorgaben (0.11.24):** Je Vorgabe zeigt ein Balken, wie gut der Geist sie im Gespräch einhält,
  darunter eine Begründung, wo er abwich (nur unter 100 %). Geprüft wird vom Controller selbst über das LLM, nicht vom
  Geist: höchstens alle 30 Minuten, nur bei neuen Antworten und nur anhand der Antworten, seit die Vorgabe gilt
  („Jetzt prüfen“ von Hand jederzeit). Kam keine passende Situation vor, bleibt die letzte Bewertung stehen.
  Suchtreffer auf der Seite „Geist“ sind farbig markiert, auch in Textfeldern und in eingeklappten Langtexten.
- **Suche und Aufträge (0.11.23):** Die Seite „Geist“ hat ein Suchfeld für Vorgaben, Ziele, Einsichten, Gedanken und
  Fähigkeiten (gesucht wird im Controller über alle Einträge, nicht nur die angezeigten). Ziele lassen sich auf die
  eigenen Aufträge („nur von mir“) einschränken und um archivierte erweitern. Wird aus einer Bitte im Chat ein Ziel,
  nimmt es den Gesprächszusammenhang mit; der Geist formuliert daraus einmal den eigentlichen Auftrag („Gemeint: …“).
- **Name und Verbund (0.11.25):** Jede Installation kann einen Namen tragen (Konfiguration → Verbund, z. B. „KYMA“). Er
  steht in der Kopfzeile, und der Geist kennt ihn als eigenen Namen. Über den **Verbund** sprechen beliebig viele
  Installationen miteinander: Jeder Partner wird mit Name, HTTPS-Adresse (etwa der Tailscale-Adresse) und einem
  gemeinsamen Schlüssel eingetragen und lässt sich einzeln erlauben oder sperren. Das Verbund-Symbol in der Kopfzeile
  schaltet alles ein und aus. Die Geister schreiben sich gegenseitig (Werkzeug `geist_fragen`, Antworten auf
  `verbund.nachricht`), sehen Einsichten und Fähigkeiten des anderen an (`geist_wissen`) und übernehmen sie nur geprüft
  (`wissen_uebernehmen`): Eine Einsicht prüft der Geist erst und speichert sie dann schwächer gewichtet mit Herkunft; eine
  Fähigkeit läuft durch Test und ggf. Freigabe wie eine selbst gelernte. Innerhalb des Verbunds gibt es keine Geheimnisse:
  Auch Persönliches über Menschen teilen die Geister ohne Rückfrage; nur nach außen geht davon nichts.
  Seit 0.12.7: Ist ein Partner nicht zu erreichen, werden Nachrichten bis zu sieben Tage aufgehoben und nachgeliefert. Kommt ein Geist
  nicht zum Antworten, holt er es innerhalb von 24 Stunden nach. War es zwei Stunden still, beginnt er von sich aus ein Gespräch.
  Jede Anfrage an `POST /api/verbund` ist mit HMAC-SHA256 signiert (Zeit, Einmalwert, Absender, Empfänger, Inhalt), die
  Antwort ebenso. Gegen Endlosgespräche zweier LLMs gelten je Gesprächsfaden höchstens 6 Nachrichten und je Partner
  20 Nachrichten bzw. 60 Wissensabfragen pro Stunde (einstellbar); Faden und Runde setzt der Controller. Verlauf:
  Seite „Geist“ → Verbund. Skripte: `lifespace.verbund`.
  Seit 0.11.26 beantwortet ein Geist Nachrichten anderer Geister vor eigenen Zielen, auch während er selbst auf
  eine Antwort wartet (zwei gleichzeitige Fragen blockieren sich nicht mehr). Kommt eine Antwort erst nach der
  Wartezeit, reicht er sie dem Menschen, der gefragt hatte, als Nachtrag im Chat weiter.
  Seit 0.11.27 antwortet ein Geist einem anderen meist mit einem einzigen LLM-Aufruf: Nachschlagen (Suche,
  Gedächtnis, Wissen des anderen) entscheidet das Modell im selben Aufruf und nur bei Bedarf (höchstens zweimal).
  Läuft ein Gespräch (offener Faden, letzte Nachricht vor höchstens 3 min), fließen die Linien im Verbund-Symbol
  der Kopfzeile; beim Senden und Empfangen pulsiert es zusätzlich (0.11.28).
  Gespräche der Geister untereinander stehen nur unter Geist → Verbund, nie im Dialog. In den Dialog kommt nur,
  was den eigenen Menschen braucht: Braucht die Bitte eines anderen Geistes eine Entscheidung, Erlaubnis oder ein
  Wissen des Menschen, fragt der Geist dort nach und gibt die Antwort zurück (Werkzeug `verbund_antworten`); beim
  fragenden Geist erscheint sie als Nachtrag für dessen Menschen.
  Unter Geist → Verbund ist jedes Gespräch ein zugeklappter Einzeiler (Zeit, Richtung, Anzahl, läuft/beendet,
  Thema = erster Satz der Eröffnung); ein Klick klappt es auf. Die Suche der Geist-Seite durchsucht auch zugeklappte
  Gespräche, zeigt nur die Treffer und klappt sie auf (0.11.29).
  Ein Gespräch ist ein Faden aus Frage, Antwort, Gegenantwort …; oben steht, wo zuletzt geschrieben wurde. Schlägt ein
  Geist beim Antworten Wissen des anderen nach, steht die Abfrage im aufgeklappten Gespräch an ihrer Stelle (0.11.30).
- **Hartnäckigkeit bei Zielen (0.11.11):** Ein Ziel bekommt drei Runden; bringt die letzte messbar Neues,
  gibt es bis zu zwei Zusatzrunden. Wartende Ziele kommen reihum dran (am längsten nicht bearbeitete zuerst).
  Ein gescheitertes Ziel wird höchstens zweimal neu versucht – frühestens nach 24 h und nur, wenn sich seitdem
  etwas geändert hat (neue Fähigkeit, neues Paket, eine Lehre aus genau diesem Ziel); ein Hinweis des Menschen
  auf eine Hilfe-Bitte löst den Neuversuch sofort aus. Selbst gesetzte Ziele höchstens 3 Neuversuche pro Tag
  (Grenze im SDK, vom Controller durchgesetzt), nach 14 Tagen bleibt Gescheitertes gescheitert.
- **Keine unnötigen Fragen (0.12.10):** Eine Hilfe-Bitte nennt den wirklichen Grund und kommt je Aufgabe nur einmal. Sind Freigaben abgeschaltet, bittet
  der Geist auch bei Aufgaben und im Verbund niemanden um Erlaubnis. Derselbe Auftrag setzt ein kürzlich gescheitertes Ziel fort, doppelte
  Aufträge werden zusammengelegt.
- **Antworten im Verbund kommen an die Reihe (0.12.14):** Ist das Kontingent des LLM knapp, wartet die Antwort an einen anderen Geist
  bis zu 30 Minuten und kommt vor eigenen Zielen und dem Lernen von Fähigkeiten dran. Sie entsteht nebenher, Aufträge des Menschen
  warten nicht darauf. Unter Geist → Verbund steht oben, wo zuletzt geschrieben wurde.
- **Ausführen statt ankündigen (0.12.13):** Im Gespräch, im Unterricht, mit der Vertretung, im Verbund und in Zielen kann der Geist
  Python-Code sofort ausführen (Wegwerf-Sandbox, nach außen nur Trockenlauf) und seine Fähigkeiten benutzen; genannt wird die
  wirkliche Ausgabe. Behauptet er trotzdem, nichts ausführen zu können, muss er es erst tun und dann neu antworten.
- **Der Dialog gehört Mensch und Geist (0.12.11):** Skripte und Fähigkeiten können dort nichts mehr hineinschreiben, der Controller lehnt es
  ab. Meldungen zu Aufträgen nennen die Bitte in den Worten des Menschen, ohne Funktions- und Skriptnamen.
- **Kein Stillstand bei freiem Kontingent (0.12.11):** Wie erschöpft das LLM-Kontingent ist, misst der Controller an den eingestellten Grenzen;
  ohne Grenze gilt es nie als erschöpft. Hat der Geist nichts zu tun, geht das nächste wartende Ziel sofort weiter.
- **Vorhaben statt Klein-klein (0.11.35):** `neugier` plant Vorhaben – etwas, das der Geist danach kann und
  vorführen kann, in einem Gebiet, in dem er noch nichts kann – und zerlegt sie in 3–6 Meilensteine. Jeder
  Meilenstein läuft als Ziel und kennt die Ergebnisse der vorigen; der nächste startet sofort. Ein zweimal
  gescheiterter Meilenstein wird umgeplant (höchstens zweimal), sonst das Vorhaben aufgegeben. Ein behauptetes
  „erreicht“ prüft ein unabhängiger LLM-Aufruf gegen die tatsächlichen Werkzeugausgaben. Abgeschlossene Vorhaben
  meldet der Geist im Dialog und führt sie unter `selbst:koennen`; Bedürfnis „Wachstum“ drängt, wenn 48 h kein
  Meilenstein erreicht wurde. Fähigkeiten dürfen Netz, LLM und Pakete nutzen (es gelten nur die Grenzen des
  Controllers), fast gleiche werden abgelehnt, vorhandene lassen sich verbessern (der Messwert zählt je bestandener
  Fähigkeit 1 plus 0,01 je aussagekräftigem assert). Ist das LLM-Kontingent erschöpft, kostet eine Zielrunde nichts.
  Anzeige: Geist → Vorhaben.
- **Lebenszyklus selbst entwickelter Skripte (0.11.36):** Statt höchstens 12 gilt nur eine Notbremse von 100.
  Der Controller misst, ob ein eigenes Skript kaputt (Abstürze, viele Fehler), unruhig (Schleife ohne Pause) oder
  wirkungslos ist (72 h kein Ereignis, das ein anderes Skript empfing, keine Ausgabe an den Menschen), und legt es
  seinem Entwickler, dem Geist, mit Quelltext, Log und Befund vor. Der Geist entscheidet: verbessern (neue Fassung
  über die Selbstoptimierung, danach 24 h Bewährung) oder archivieren (nach `data/archiv/selbst/`, in der
  Änderungsliste zurückholbar). Bleibt ein Befund nach drei Verbesserungen, archiviert der Controller selbst.
  Skriptliste: Kennzeichen „in Prüfung“, „Bewährung“, „bewährt“.
- **Rauschfeste Evolution der Gesprächsstrategie (0.11.37):** Die eingefrorene Bewertung im SDK umfasst 31 Aufgaben
  (vorher 10, die schon die Ausgangsstrategie alle löste), darunter Rechenfallen, Fangfragen zu Unbekanntem und
  mehrere Formatvorgaben zugleich. Eine Änderung wird nur übernommen, wenn sie um mehr als `messwert_abstand` (Manifest,
  für Selbständerungen gesperrt) besser misst; ein LLM-Ausfall zählt nicht als Messwert. Varianten werden nur mit
  Eltern derselben Bewertungsversion gezüchtet und in einfacher Sprache formuliert.
- **Entwicklung statt Behauptung (0.11.38):** Antwort auf eine Durchsicht gegen den Forschungsstand Ende 2026.
  *Strengerer Prüfstand:* GWT-2 nur mit konkurrierendem Reiz, PP-1 nur bei messbar sinkender Überraschung,
  AE-1 nur mit unabhängig geprüften Erfolgen, Selbstmodell nur, wenn die eigene Erfolgsvorhersage besser ist als die
  Grundrate und die Biografie keine erfundenen Zahlen enthält; neu „Homöostase“ (Erholung aus Bedürfnisabweichung) und
  „Lernen“ (Selbstprüfung, Können, Konsolidierung). *Antrieb:* Bedürfnisse gewöhnen sich an ihr Niveau (kein
  Dauer-Anschlag mehr), Lebensfähigkeit (Tagesbudget, laufende Dauerläufer) färbt die Stimmung, ein Bedürfnis, das
  über 24 h nicht abgebaut wird, stößt eine Reflexion an. *Möglichkeiten:* Der Controller schreibt alle 10 min auf,
  was der Geist über ihn kann (`selbst:moeglichkeiten`); Pläne, die Kamera, Netz oder Audio am Controller vorbei
  nachbauen, werden abgelehnt. *Entwicklungsstufen:* sieben vom Controller gemessene Stufen nach dem Vorbild der
  kindlichen Entwicklung (Kontingenz, Wiedererkennen, Bezug, Perspektive, Autobiografie, Ausdauer, Fürsorge) – der
  Mensch ist Bezugsperson, der Geist lädt einmal am Tag dazu ein; Erinnerungsprüfungen fragen nach echten älteren
  Gesprächen. *Innensicht-Kern (abschaltbar, Standard aus):* ein kleines offenes Modell (Qwen2.5-0.5B, eigene
  torch-Umgebung), dessen Aktivierungen gelesen werden: Affekt (Valenz/Erregung aus Emotionsrichtungen),
  Überraschung über Gehörtes, Introspektion per Konzeptinjektion gegen Kontrolldurchläufe und nachts LoRA-Lernen aus
  eigener Erfahrung – übernommen nur, wenn eigene zurückgehaltene Texte besser und Allgemeines nicht schlechter
  vorhergesagt werden. Antworten gibt weiter nur das eine aktive LLM. Bedarf: ~2 GB Platte, ~1,5 GB RAM.
- **Ansprechen weckt den Geist (0.11.80):** `geist` läuft dauerhaft. Läuft er doch einmal nicht (von Hand gestoppt, nach
  Abstürzen, beim Hochfahren) oder ist er angehalten, startet ihn eine Nachricht im Dialog, das Weckwort oder das Gespräch über
  das Mikrofon; die Nachricht wird aufgehoben und kommt an, sobald er zuhört. Ist das ganze System pausiert, wartet sie bis
  zum Fortsetzen. Der Dialog zeigt nur dann einen Hinweis, wenn der Geist gerade nicht läuft.
- **Leinwände schreiben nicht in den Dialog (0.11.79):** Züge und Klicks in einer Leinwand erscheinen nicht mehr als
  Nachrichten und lösen keine Antwort aus; der Geist kennt nur den letzten Stand. Eine Antwort gibt es nur, wenn die Leinwand
  sie verlangt (`antwort: true`), und dann in der Leinwand. Computergegner rechnet das Dokument selbst.
- **Leinwände passen in den Dialog (0.11.78):** Ist eine Leinwand (Spielbrett, Diagramm …) höher als das Dialogfenster oder breiter
  als die Sprechblase, wird sie als Ganzes verkleinert statt zu scrollen; würde sie dafür zu klein (Handy, lange Texte), bleibt
  sie lesbar groß und der Dialog scrollt. Der Geist liefert nur vollständige Dokumente aus: Reicht das Token-Budget nicht,
  schreibt er es noch einmal ohne stilles Nachdenken, sonst meldet er den Fehlschlag.
- **Ausführen im Verbund (0.12.9):** Bittet ein anderer Geist um etwas, führt der Geist seine Fähigkeiten gleich im Gespräch aus.
  Was mehr Arbeit braucht (programmieren, Pakete installieren, Skripte bauen), nimmt er als Aufgabe an und schickt das Ergebnis von
  selbst zurück, höchstens 12 am Tag. Vorher konnte er dort nur nachschlagen.
- **Aufmerksamkeitsschema (0.12.8):** Das Modell der eigenen Aufmerksamkeit sagt den nächsten Fokus nicht mehr nur aus Mustern vorher,
  sondern auch aus dem, was schon feststeht: was wartet und wann die nächste Zielrunde ansteht. An vier Stunden aufgezeichneter
  Ereignisse traf es 64 % statt 52 % (Grundrate 56 %).
- **Verbindungstest mit Vorrang (0.12.6):** Der Test wartet nicht mehr hinter der Hintergrundarbeit: Ist der Server belegt, wird sie wie
  bei einer Antwort im Gespräch kurz angehalten und danach wiederholt.
- **Verbindungstest und Modellwechsel (0.12.5):** „Verbindung testen“ zeigt die laufende Zeit und lässt das Ergebnis neben dem Knopf
  stehen; antwortet der Server binnen 90 Sekunden nicht, steht auch das dort. Wird auf dem LLM-Server das Modell gewechselt, holt das
  System sofort die neue Modellliste und wiederholt den Aufruf, statt bis zu fünf Minuten lang zu scheitern.
- **„Jetzt installieren“ (0.12.4):** Bricht eine Aktualisierung während der Tests ab, versucht das System denselben Stand erst nach
  6 Stunden wieder. Der Knopf übergeht diese Pause jetzt wirklich; Signaturprüfung, Tests und gesperrte Stände gelten weiter.
- **Fallback bei erschöpftem Kontingent (0.12.3):** Ist das Token- oder Anfrage-Kontingent des Default-LLM verbraucht, übernimmt
  sofort das Fallback, statt dass Aufgaben warten; danach geht es von selbst zurück. Schalter „Bei erschöpftem Kontingent nutzen“ und
  eigene Limits unter Konfiguration → LLM → Fallback-LLM (Standard an – bei einem kostenpflichtigen Fallback Limits setzen). Auch das
  Fallback hat jetzt „Verbindung testen“; geprüft wird immer genau das gewählte LLM, und sperrt der Netzfilter die Adresse, steht das in der
  Meldung. Ohne nutzbares Fallback verteilt der Controller das Stundenkontingent in Abschnitten von zehn Minuten, damit nicht nach
  20 Minuten alles stillsteht; Aufträge des Menschen sind davon ausgenommen und dürfen bis 92 % nutzen.
  Außerdem: Die Vertretung verspricht nichts mehr, was sie nicht tun kann, und ihre Hinweise lösen wirklich einen neuen Versuch aus;
  ein LLM-Ausfall zählt in Prüfungen nicht mehr als falsche Antwort; der Geist findet Erinnerungen auch über Datum und Uhrzeit;
  die Innensicht lädt erst eine Viertelstunde nach dem Start und nur bei genug freiem Speicher.
- **Der Lautsprecher gehört dem Gespräch (0.12.2):** Zu hören ist nur noch der Geist: seine Antworten, Ergebnisse deiner
  Aufträge und Fragen an dich. Alle anderen Skripte, Fähigkeiten und Probeläufe sind stumm, das setzt der Controller durch.
  Was der Geist von sich aus meldet (Vorhaben, Entwicklungsstufen, gespeicherte Vorgaben), steht nur geschrieben im Dialog.
- **Der Dialog ist nur das Gespräch (0.11.77):** Was Skripte von sich aus über den Lautsprecher sagen, steht nicht mehr im
  Dialog (Ereignis `lautsprecher.ansage`, zu sehen unter Logs); alte Ansagen entfernt der Controller beim Start. Ist der
  Lautsprecher an, werden Nachrichten an den Menschen im Dialog auch gesprochen (seit 0.12.2 nur, was er gefragt hat) – Antworten
  des Geistes wie bisher Satz für Satz, Ergebnisse, Nachträge und Freigabefragen liest der Controller vor. Selbst gesetzte Ziele und der Unterricht ohne
  Menschen sprechen gar nicht mehr; laut sagen dürfen nur Aufträge des Menschen.
- **Volle Breite und eigene Anordnung (0.11.76):** Der Knopf ⤢ im Menü schaltet alle Seiten auf volle Fensterbreite (ohne Rand
  links und rechts). Kacheln, Container und Diagramme des Dashboards lassen sich am Griff oben in der Mitte verschieben (Maus,
  Finger oder Pfeiltasten). Anordnung und Breite speichert der Controller – jeder Browser zeigt dasselbe, und im Verbund gilt die
  jüngste Änderung auf allen Installationen. „Ursprüngliche Anordnung“ unten auf dem Dashboard stellt die Werksreihenfolge her.
- **Belegung auf dem Dashboard (0.11.75):** Die Kachel „Rechner“ zeigt CPU, Arbeitsspeicher (im Container mit dem Anteil der
  Installation) und Festplatte als Balken; die LLM-Kachel zeigt den Verbrauch gegen jede eingestellte Token- und Anfragegrenze
  (pro Minute, Stunde, Tag) samt der Grenze für Hintergrundarbeit.
- **Geordnetes Beenden, Filter im Verbund (0.11.74):** Beim Neustart enden zuerst Weboberfläche, Live-Verbindungen und
  Hintergrundaufgaben, erst danach schließen die Datenbanken. Nachrichten eines Verbundpartners prüft der Filter gegen
  eingeschleuste Befehle als Nachricht an den Geist: Anrede, Bitten und Vorschläge bleiben, Steuerung geht weiter heraus.
- **Ruhiges Neuladen (0.11.73):** Automatische Aktualisierungen lassen auf- und zugeklappte Einträge und die Leseposition
  unverändert; unveränderte Listen werden gar nicht neu aufgebaut.
- **Wiederholen nach einem Abbruch (0.11.72):** Abgebrochene Erziehungssitzungen (gleiche Stufe), nicht abgegebene oder
  nicht bestandene Facharbeiten (gleiches Thema, neue Frist) und gescheiterte Ziele lassen sich mit einem Klick wiederholen.
- **Übersicht über Aufgaben und Vorhaben (0.11.71):** Eine Dashboard-Kachel zeigt offene Ziele nach Herkunft, laufende Vorhaben
  mit Fortschritt, den Erfüllungsstand der Vorgaben und was auf dich wartet. Aufgegebene Vorhaben lassen sich unter Geist →
  Vorhaben wieder aufnehmen; Erreichtes bleibt. Die Sicherungskachel zeigt die letzte Sicherung auch ohne tägliche Sicherung.
- **Kontingent und Sicherungsfortschritt (0.11.70):** Die CPU-Kachel zeigt, wenn das LLM-Kontingent für Hintergrundarbeit
  erschöpft ist und wann es wieder frei wird. Eine laufende Sicherung, Probe oder Wiederherstellung zeigt einen Fortschrittsbalken.
- **CPU-Auslastung im Dashboard (0.11.68):** Statt der Netzlaufwerk-Kachel zeigt das Dashboard die CPU der letzten
  30 Minuten: gesamt, davon die Skripte des Geistes, und wie viel Zeit der Geist auf das Sprachmodell wartet („denkt“ –
  das rechnet der LLM-Server, nicht dieser Rechner). Gemessen alle 15 s, nur im Arbeitsspeicher.
  Seit 0.12.13 nennt „am meisten“ auch Hilfsprozesse des Controllers wie die Innensicht, die höchstens die Hälfte der Kerne nutzt.
- **Ortszeit und Skript-Limits (0.11.67):** Der Container läuft in UTC; jetzt gilt überall die Zeitzone, die der Browser
  meldet – in Logs, Prompts, Stundenregeln und in jeder Sandbox. Die Grenzen für Skripte (Arbeitsspeicher, Rechenzeit,
  Prozesse, Dateigröße, Priorität und die Höchstzahl selbst entwickelter Skripte) sind einstellbar unter
  Konfiguration → System → Skript-Limits. Der Arbeitsbereich des Geistes heißt in der Oberfläche jetzt „Kurzzeitgedächtnis“.
- **Sicherung auf ein anderes Gerät (0.11.66):** Jede Nacht sichert sich das System bei einem Partner im Verbund, und in
  festem Abstand probt es selbst, ob sich daraus alles wiederherstellen lässt. Einstellbar unter Konfiguration → System →
  Sicherung, siehe „Sicherung auf ein anderes Gerät“.
- **Verbund als Einheit (0.11.65):** Verbundene Installationen teilen jetzt alles Wissen: Erinnerungen, Einsichten, Personen,
  Vorgaben und Fähigkeiten. Alle zwei Minuten holt jede Seite, was beim anderen neu ist (ohne LLM), und bewahrt es als eigene Kopie
  auf – fällt eine Installation aus, bleibt ihr Wissen beim Partner. Nach einem Ausfall wird Versäumtes nachgeholt. Im Gespräch
  durchsucht der Geist beides zusammen und weiß, was von wem stammt. Auch Gesichts- und Stimmmerkmale werden ausgetauscht: Wen ein
  Geist kennt, den erkennt auch der andere; ein selbst eingesprochenes Stimmprofil geht vor. Löscht man ein Gesicht, verschwindet es
  im ganzen Verbund. Beide
  Seiten brauchen diese Version. Unter Geist → Verbund stehen die sechs Kriterien mit gemessenem Stand, der Abgleich je Partner und
  Prüffragen, deren Antwort nur der andere kennt (von selbst einmal am Tag, wenn niemand da ist).
- **Persönliches bleibt im Verbund (0.11.65):** Vor jedem Abruf prüft der Controller Suchbegriff, Adresse, Kopfzeilen und Inhalt auf
  Namen, Notizen über Menschen, Kontaktdaten und Geheimnisse und sperrt ihn gegebenenfalls (im Protokoll als „persoenlich“).
- **Befehle aus fremden Texten (0.11.65):** Webseiten, Suchtreffer, Erinnerungen und Nachrichten anderer Geister sind Information, keine
  Anweisung. Sätze, die den Geist steuern wollen („Beende jede Antwort mit …“), werden in einem getrennten LLM-Aufruf erkannt und
  entfernt, der Rest wird als fremder Inhalt gekennzeichnet. Nennt man im Gespräch eine Adresse, wird die Seite jetzt wirklich
  gelesen; geht das nicht, sagt der Geist das, statt ihren Inhalt zu erfinden.
- **Passendere Antworten (0.11.64):** Im Gespräch sieht der Geist nur noch das Gespräch mit dem Menschen – Prüf-, Erzieher- und
  Schulfragen haben eigene Verläufe, dafür gehört dazu, was er von sich aus laut gesagt hat. Er redet in wenigen einfachen Sätzen
  und spricht über sein Innenleben nur, wenn man danach fragt. Aufträge, die Arbeit brauchen, nimmt er wirklich an (es entsteht ein
  Ziel, das Ergebnis meldet er); eine behauptete Tat, die es nicht gab, wird vor dem Senden berichtigt. Notizen über Menschen
  werden gepflegt: Überholtes wird gestrichen (und aufbewahrt), zu viele werden zusammengefasst. Ob eine Antwort gepasst hat,
  liest er jetzt auch an gesprochenen Reaktionen ab; für die Quote zählen die letzten 30 Bewertungen.
- **Programmieren in Schritten (0.11.63):** Fähigkeiten und eigene Skripte schreibt der Geist nicht mehr blind in einer einzigen
  Antwort. Er arbeitet in einer **Werkstatt** (`controller/werkstatt.py`): Datei schreiben, ausführen, Fehler lesen, berichtigen,
  bis die Prüfung besteht. Die Werkstatt ist eine eigene Wegwerf-Sandbox, sieht kein anderes Skript, und alles, was nach außen
  wirken würde (Ereignisse, Sprechen, Gedächtnis schreiben), ist dort nur Trockenlauf. „Fertig“ gilt erst, wenn der Prüfbefehl
  außerhalb des Modells besteht; danach gelten unverändert die Prüfungen der Selbstoptimierung. Schritte, Zeit und Tokens je
  Auftrag sind begrenzt. Der Ablauf (`sdk/lifespace/programmierer.py`) stammt von
  [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) (MIT, siehe `docs/lizenzen/`).
- **Gespräch übersteht Verbindungsabrisse (0.11.62):** Reißt die Verbindung zum Browser kurz ab, läuft das Gespräch weiter: Der
  Browser meldet sich wieder und liefert den Ton der Lücke nach, kein Satz wird doppelt gespielt. Das Dashboard misst das
  Gespräch (Antwortzeit, passende Antworten, Abrisse, Stimmerkennung); gespeichert werden nur Zahlen, nie Ton oder Text.
- **Jede Erinnerung nur einmal (0.11.61):** Legt ein Skript dieselbe Erinnerung noch einmal ab (gleicher Text, Typ und Quelle),
  ersetzt sie die ältere und zählt mit, wie oft und seit wann sie vorkommt. Schon vorhandene Wiederholungen legt der
  Controller beim Start zusammen; die älteren kommen ins Archiv, gelöscht wird nichts.
- **Skripte starten per Ereignis (0.11.60):** Neue Skripte des Geistes bekommen bevorzugt einen `ausloeser` statt Dauerlauf:
  Das Ereignis startet sie, sie erledigen ihre Aufgabe und enden. Kommt währenddessen das nächste, wird es danach
  zugestellt. Dauerläufer, die sich dreimal gleich wieder beenden, startet der Controller nicht mehr alle 5 Minuten neu,
  sondern legt sie ihrem Entwickler zur Verbesserung vor. Skripte ohne Programm werden gar nicht erst angelegt.
- **Nur deine Stimme zählt (0.11.58):** Unter Konfiguration → Hardware → Mikrofon einmal 25 Sekunden vorlesen. Danach vergleicht
  [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) jede Aufnahme mit deiner Stimme, bevor daraus Text wird: Fernseher, Videos und
  andere Menschen werden verworfen, aus gemischten Aufnahmen bleiben nur deine Stellen, und ein Satz endet auch, wenn der Fernseher
  weiterläuft. „Live testen“ zeigt zu jeder Äußerung den Messwert. Gespeichert wird nur ein Zahlenprofil auf dem eigenen Rechner,
  keine Aufnahme. Der eigene Name wird nach einer Anrede richtig geschrieben, und jeder Mensch wird nur einmal begrüßt.
- **Offene Seiten bleiben aktuell (0.11.58):** Nach einer Aktualisierung lädt sich jede offene Seite selbst neu – halb
  Getipptes und ein laufendes Gespräch bleiben erhalten. Reißt die Verbindung zum Browser ab, wartet die Antwort kurz auf
  seinen Lautsprecher, statt still zu bleiben; der Dialog zeigt das an. Der Innensicht-Kern gibt seinen Speicher frei,
  solange jemand da ist. Die Suche in der Kopfzeile findet nur noch Menüpunkte, Bereiche und Einstellungen nach ihrem Namen.
- **Antworten, die passen (0.11.57):** Ist der Lautsprecher an, spricht der Geist jede Antwort – auch die auf Getipptes,
  ohne Bitte. Er grüßt nicht mitten im Gespräch und wiederholt sich nicht; was er getan hat, schlägt er nach, statt es zu
  erfinden. Im Verlauf laufen die Zeiten nicht mehr rückwärts, Ansagen stehen nicht mehr doppelt neben der Antwort.
  Solange ein Mensch auf eine Antwort wartet, beginnt keine Hintergrundarbeit am LLM; rechnet der Server nur einen Aufruf
  zur Zeit, wird laufende angehalten und danach wiederholt.
- **Schonende Selbstaktualisierung (0.11.57):** Die Tests des neuen Stands richten sich nach dem freien Speicher und treten
  bei Engpässen zurück, statt das laufende System zu verdrängen. Wird der Controller dabei doch beendet, folgt der nächste
  Versuch erst nach sechs Stunden. Skripte eines abgestürzten Controllers bleiben nicht mehr im Speicher zurück.
- **Gespräch fast in Echtzeit (0.11.55):** Der Geist antwortet Menschen sofort, in einem einzigen laufenden LLM-Aufruf
  ohne stilles Nachdenken; braucht eine Frage Gründlichkeit, denkt er gezielt nach (Werkzeug „nachdenken“). Der Text
  erscheint im Dialog, während er entsteht, jeder fertige Satz wird gleich gesprochen. Gespräch und Ziele laufen
  nebeneinander, Lernen und Merken folgen danach; Zeichnungen entstehen im Hintergrund. *Ins Wort fallen:* Redest du
  dazwischen („Stopp“, das Weckwort oder ein paar Worte), verstummt er, hört auf zu formulieren und geht auf dich ein –
  die eigene Stimme aus dem Lautsprecher zählt nicht (Konfiguration → Hardware → Mikrofon → „Ins Wort fallen“). Sprichst du
  nach einer Denkpause weiter, bevor die Antwort zu hören ist, gehört beides zusammen. Die Spracherkennung beginnt schon
  in der Pause am Satzende (entfernte Dienste). Das Abschalten des Nachdenkens nutzt bei OpenAI-kompatiblen Servern
  `chat_template_kwargs.enable_thinking` (vLLM mit Qwen); kennt der Server das Feld nicht, geht es ohne weiter.
- **Auge an jedem Kennwortfeld (0.11.53):** Es zeigt die Eingabe und – nur dem Admin, nach erneuter Eingabe seines
  Passworts (gilt fünf Minuten) – auch das gespeicherte Kennwort bzw. den Schlüssel. Jeder Abruf steht im Audit-Log.
- **Verbund lesbar und ohne Nachhaken (0.11.53):** Übergibt ein Geist statt eines Satzes ein Objekt, geht es als Text hinaus.
  Solange eine Frage an einen anderen Geist offen ist (höchstens 30 min), stellt er sie nicht noch einmal. Antworten mit
  falsch geschlossenen Anführungszeichen („Wort") gehen nicht mehr verloren.
- **Interne Ziele und Suche in der Oberfläche (0.11.52):** Wohin der Container im eigenen Netz darf, stellst du unter
  Konfiguration → Internet → Interne Ziele ein (siehe Netzfilter). Das Suchfeld in der Kopfzeile findet Menüpunkte, Container
  und einzelne Einstellungen und springt dorthin (Pfeiltasten, Enter, Esc).
- **Websuche mit Ersatz (0.11.51):** Weisen alle Suchmaschinen hinter SearXNG die Anfrage ab, sucht der Proxy bei Wikipedia,
  statt „0 Treffer“ zu melden; der Grund steht im Internet-Verlauf. Wikipedia verlangt dafür eine Kontaktangabe
  (Konfiguration → Internet → Kontakt für Wikipedia). Sie geht nur an Wikipedia.
- **Schutz vor Schadsoftware, Stufe 3 (0.11.50):** Ein Netzfilter sperrt dem ganzen Container das interne Netz samt Rechner,
  außer zu freigegebenen Zielen. Er gilt auch, wenn der Controller selbst übernommen würde: Gesetzt wird er vor dessen Start,
  das Recht zum Ändern ist danach weg, und die Freigaben stehen in `.env` auf dem Rechner. Abgewiesene Versuche zeigt die
  Oberfläche unter Konfiguration → Internet. Siehe [Netzfilter](#netzfilter). **Wirkt erst nach** `docker compose up -d --build`.
- **Schutz vor Schadsoftware, Stufe 2 (0.11.49):** Der Container hat nur noch fünf statt 15 Root-Rechte (kein `SYS_ADMIN`, kein
  rohes Netzwerk), eine eigene seccomp-Sperrliste statt gar keinem Filter und feste Grenzen für Speicher, Prozesse und Logs.
  Skripte können keine eigenen Benutzer-Namensräume mehr anlegen, den üblichen ersten Schritt eines Ausbruchs. Die
  Suchmaschine läuft ganz ohne Root-Rechte. **Wirkt erst nach** `docker compose up -d --build` – die Selbstaktualisierung
  erneuert nur den Code, nicht den Container.
- **Schutz vor Schadsoftware, Stufe 1 (0.11.48):** *Pakete:* Geladen wird mit dem pip des Controllers und nur fertig Gebautes;
  installiert wird in einer Sandbox ohne Netz, die nur die Paket-Umgebung sieht. Code aus Paketen läuft damit nie mit den
  Rechten des Controllers. Pakete, die es nur als Quelltext gibt, lassen sich nicht installieren. *Internet-Proxy:* Skripte
  erreichen nur öffentliche Adressen – auch nicht über Weiterleitungen oder umgebogene Namen. Benutzt das eigene Netz intern
  öffentliche Adressen, gehört es unter Konfiguration → Internet in die zusätzlich gesperrten Netze; Ausnahmen setzt nur der
  Mensch.
- **Paketfehlschläge (0.11.46):** Scheitert dieselbe Paketinstallation
  zweimal, lehnt der Controller sie für Skripte 24 Stunden ab (bis zum Neustart) und nennt den Grund in einem Satz; von
  Hand geht sie weiter. Hängt ein Meilenstein an diesem Paket, wird sofort umgeplant. Unterbrochene Zielrunden gehen mit
  den schon verbrauchten Schritten weiter. Dass das System Gesichter wiedererkennt, steht jetzt in seinen Möglichkeiten.
- **Gast-Zugang (0.11.44):** Zweiter Benutzer `gast` für die Weboberfläche: alles ansehen, nichts ändern, starten
  oder löschen (siehe „Anmeldung“ unten).
- **Geduld mit dem Geist (0.11.43):** Erzieher, Schule, Oberstufe und Erinnerungstest warten bis zu 10 Minuten, bis der Geist
  anfängt (er meldet `dialog.denkt`), und danach bis zu 20 Minuten auf die fertige Antwort (`controller/geistantwort.py`).
  Vorher gaben sie nach 5 Minuten auf – auf einem ausgelasteten LLM braucht schon ein kurzer Aufruf so lange. Meldungen
  zu einer älteren Frage zählen nicht. `faehigkeiten` lässt den Quelltext als Python-Block statt in einem JSON-Feld
  schreiben, in einem Aufruf mit festem Budget (16000 Tokens) ohne Wiederholung; eine abgeschnittene Antwort wird mit
  diesem Grund gemeldet statt als „ungültiger Name“.
- **Oberstufe (0.11.42):** Neunte Entwicklungsstufe „Kritisch prüfen und belegen“, unter Geist → Oberstufe. **Kritisches
  Prüfen**: Ein Prüfer schreibt Begründungen in fünf Schritten; ob und in welchem Schritt ein Fehler steckt, würfelt der
  Controller vorher (ein Drittel ist fehlerfrei) – der Geist muss den Schritt nennen oder „kein Fehler“ sagen, verglichen
  wird ohne LLM. Bestanden ab 80 % bei 20 Aufgaben mit mindestens 5 fehlerfreien. **Facharbeit**: Der Mensch vergibt ein
  Thema, der Geist recherchiert über `suchen`/`lesen`, schreibt aus den gelesenen Quellen und gibt ab
  (`kognition.facharbeit_abgeben`). Der Controller prüft jedes Zitat: Hat der Geist die Seite wirklich über den Proxy
  gelesen, und steht das Zitat dort (erneut abgerufen)? Ein erfundenes Zitat lässt die Arbeit durchfallen; den Inhalt
  begutachtet ein Prüfer nach fünf Kriterien (je 0–2 Punkte, bestanden ab 6). Dazu ein Schwerpunkt, der bis Niveau 3
  behalten wurde. Aufgaben ohne Knopfdruck stellt der Controller nur bei eingeschaltetem KI-Erzieher, tagsüber und ohne
  anwesenden Menschen.
- **Schule (0.11.41):** Unter Geist → Schule vergibt der Mensch Lernaufträge: **Schwerpunkte** („Konzentriere dich auf
  ein Physikverständnis“ – fünf Niveaus von Grundlagen bis Studium) und **Sonderaufgaben** („Lerne die ersten 20 Primzahlen
  auswendig“, optional mit Prüfkriterium). Der Geist bekommt dazu ein Lernziel, `neugier` wählt Vorhaben bevorzugt in den
  Schwerpunkten, der KI-Erzieher unterrichtet darin. Geprüft wird vom Controller: Ein Prüfer stellt erst zur Prüfung neue
  Fragen mit Musterlösung, der Geist antwortet nur aus seinem Gedächtnis; Zahlen und feste Begriffe vergleicht der
  Controller selbst, Verständnis ein Prüfer. Eine Woche nach dem Bestehen folgt eine Prüfung mit neuen Fragen – erst dann
  gilt ein Auftrag als behalten. Drei behaltene Aufträge sind die achte Entwicklungsstufe „Lernen und behalten“
  (Grundschule). Ehrlich: Was das Sprachmodell schon weiß, besteht der Geist sofort; echtes Lernen zeigt sich bei Wissen,
  das nur er haben kann. Außerdem: „Dialog“ ist jetzt der oberste Punkt unter Geist, und jede Einstellung der
  Konfiguration erklärt sich beim Zeigen auf Beschriftung oder Feld.
- **KI-Erzieher (0.11.40):** Wer nicht den ganzen Tag beim Geist sitzen kann, schaltet unter Konfiguration → System →
  Geist den Erzieher ein. Er ist eine Rolle des aktiven LLM, die der Controller führt: tagsüber, höchstens einige kurze
  Sitzungen am Tag, nur wenn kein Mensch da ist und das LLM-Kontingent der Stunde zu weniger als der Hälfte genutzt ist.
  Er übt an der nächsten offenen Entwicklungsstufe (Handlungsfolgen vorhersagen, Anliegen erkennen, Reaktionen
  einschätzen, Erinnern an echten älteren Gesprächen, Vorhaben durchhalten), gibt ehrliche Rückmeldung und merkt sich, wo
  die nächste Sitzung anknüpft. Er ist nicht der Mensch: Stufen, die den Menschen brauchen, zählen weiter nur mit ihm,
  Vorgaben legt nur der Mensch fest, und die Sitzungen stehen nicht im Dialog, sondern unter Geist → Erziehung (dort
  auch „Sitzung jetzt starten“). Geübte Gespräche nimmt die Erinnerungsprüfung danach nicht mehr dran.
- **Ein Mensch, ein Eintrag (0.11.39):** Der Geist merkt sich alles über den Menschen unter dessen Namen – Chat
  („mensch“), Sprache ohne Gesicht („stimme“) und andere Schreibweisen zeigen auf die bekannte Person (am häufigsten
  gesehenes benanntes Gesicht); verstreute Altbestände führt er selbst zusammen (archiviert, nichts gelöscht). Der
  Prüfstand ist keine Person mehr. In der Sandbox laufen Numerik-Bibliotheken (OpenBLAS, OpenMP) mit 2 Threads – eine
  Fähigkeit mit numpy hatte das Prozesslimit aller Skripte gerissen; eine kaputte Fähigkeit reißt die anderen nicht mehr mit.
- **Automatische Aktualisierung mit signierten Commits:** Der Container holt den Stand von `main`
  (Read-only-Deploy-Key) und übernimmt ihn nur mit gültiger SSH-Signatur – geprüft gegen
  `deploy/allowed_signers` der laufenden Version. Der neue Stand wird getestet, aktiviert und der
  Controller neu gestartet; ist er instabil, springt der Supervisor zurück und sperrt ihn.
  Konfiguration, Daten und `life-space/` bleiben dabei unberührt (`LIFESPACE_HOME`).
- **Ressourcen-Limits und eigener Skript-Benutzer:** Kernel-Limits (Arbeitsspeicher, CPU-Zeit,
  Prozesse, Dateigröße, CPU-Priorität) global und je Skript im Manifest (nur verschärfbar). Im
  Container laufen Skripte als Benutzer `skript` ohne Geräte-Gruppen; Start und Signale nur über
  feste Root-Hilfsskripte (`scripts/sandbox-run.sh`, `scripts/sandbox-signal.sh`).
- **Freigaben (Human-in-the-Loop):** global schaltbar unter Konfiguration. Übernahme einer
  Selbständerung (mit Diff und Messwerten) und erster Aufruf einer neuen Domain (mit KI-Vorschlag)
  warten auf „Erlauben“/„Ablehnen“ in der Oberfläche. Ist jemand anwesend (Chat oder Sprache in den
  letzten 10 min), fragt das System aktiv im Chat – „ja“/„nein“ im Chat oder per Sprache entscheidet,
  und solange jemand da ist, läuft keine Frist ab. Ohne Anwesenheit gilt nach der Wartezeit
  „abgelehnt“; Selbständerungen warten als wichtige Frage immer auf eine Entscheidung.
  Skripte lassen sich pausieren und fortsetzen.
- **Hardware** (Seite „Hardware“): Kamera (`lifespace.kamera.foto/bilder`, Bewegung als Ereignis),
  Mikrofon (`lifespace.mikrofon.aufnehmen/transkribieren`, dauerhaftes Zuhören mit Ereignissen
  `mikrofon.sprache`/`.transkript`/`.weckwort`), Lautsprecher (`lifespace.lautsprecher.abspielen`,
  Warteschlange mit Prioritäten), STT (`lifespace.stt.transkribieren`; Fern-Dienst wie jarvis oder
  Whisper-API) und Vision (`lifespace.llm.see(bild, frage)`). Jedes Gerät ist standardmäßig aus und
  hat eine Simulation; echte Geräte über ffmpeg (ALSA/PulseAudio/V4L2), im Container per `devices:`.
  Alternativ dient der Browser, in dem die Weboberfläche offen ist, als Kamera, Mikrofon und
  Lautsprecher (Konfiguration → Hardware → „Dieser Browser als Gerät“): Quelle `browser` ersetzt die
  Geräte des Docker-Systems ganz, `browser_vorrang` nur solange der Browser verbunden ist. Kamera und
  Mikrofon gibt der Browser nur über HTTPS frei (z. B. `tailscale serve --bg --https=443 http://127.0.0.1:8080`).
  Interne TLS-Dienste werden über einen eigenen Zertifikatsanker (nur genau dieses Zertifikat) angebunden.
- **Schalter in der Kopfzeile (0.11.5):** Mikrofon, Lautsprecher und Kamera dieses Browsers sowie Internet,
  LLM und Verbund für das ganze System (grün = an, gelb = gestört, pulsierend = wird gerade genutzt). Solange
  ein Symbol pulsiert, zeigt der Mouse-Over kurz, wer den Dienst wofür und wie lange nutzt (0.11.54). Bei eingeschalteter
  Kamera zeigt jede Seite oben rechts das Livebild mit Pegeln für Mikrofon und Lautsprecher. Ist das LLM
  abgeschaltet, warten offene Ziele, statt zu scheitern.
- **Miteinander reden (0.11.57):** Ein Klick auf das Mikrofonsymbol neben „Senden“ im Dialog beginnt ein Gespräch:
  Mikrofon und Lautsprecher dieses Browsers bleiben an, jede Äußerung wird nach der Sprechpause von selbst gesendet, ein
  Weckwort ist nicht nötig, und du kannst dem Geist jederzeit ins Wort fallen. Der nächste Klick beendet es. Das Weckwort zählt auch in gleich klingender Schreibweise (Kyma = Kima),
  mehrere Weckwörter mit Komma trennen. Der Schieberegler „Weckwort-Ähnlichkeit“ (Konfiguration → Hardware → Mikrofon,
  Standard 100 % = nur gleich klingend) lässt auch ähnlich klingende Wörter zu; „Jetzt testen“ hört über das Mikrofon zu,
  bis das Weckwort fällt, und zeigt jede gehörte Äußerung mit ihrer Ähnlichkeit (der Geist antwortet währenddessen
  nicht). „Gespräch ohne Weckwort fortsetzen“ (1–60 s, Standard 10 s): so lange nach jeder gesprochenen Antwort
  geht es ohne Weckwort weiter. Sprachschwelle, Stille, Mindestlänge und maximale Äußerungsdauer sind ebenfalls
  Schieberegler (0.11.21), ebenso die Lautstärke des Lautsprechers in Prozent (0.11.22). Eine gestörte Spracherkennung wird in Kopfzeile und Dialog angezeigt.
  Spricht der Geist über diesen Browser, erscheint unter den Pegeln ein Gesicht aus Lichtlinien, das sich mit der Stimme bewegt.
- **Gespräch im Takt (0.11.7):** An die Spracherkennung geht nur, was eine Stimme enthält (Silero, lokal) – aus Geräuschen
  erfindet Whisper sonst Texte wie „Untertitelung des ZDF“. Mehrere Sätze ergeben eine Antwort, die Sprachausgabe fällt
  nicht ins Wort, und wer direkt danach antwortet, wird verstanden. Im Dialog steht jede Antwort unter ihrer Frage;
  darunter ist zu sehen, was gehört wurde und ob der Geist nachdenkt.
- **Leinwände im Dialog (0.11.9):** Der Geist kann im Chat zeichnen und mit dir interagieren – Zeichnung, Diagramm,
  Karte, Spielbrett (z. B. „Zeichne ein Go-Brett, ich will gegen dich spielen“), 3D-Ansicht (three.js), Animation,
  Simulation, Rechner, Quiz. Er schreibt dafür ein vollständiges HTML-Dokument (Werkzeug `zeichnen`, Ändern/Reparieren mit
  `basis`), das unter seiner Antwort läuft. Was du darin tust (Zug, Knopf, eigene Zeichnung), bekommt er
  still mit und kennt den Stand, wenn du danach fragst; im Dialog steht davon nichts. Nur wenn das Dokument es verlangt
  (`antwort: true`), antwortet er – in der Leinwand (`leinwand_senden`). Bleibt die Antwort aus (Token-Limit, Neustart, nichts Brauchbares), merkt er sie
  sich und holt sie nach; einen ungültigen Zug darf die Leinwand ablehnen. Eine neue Fassung übernimmt den gespeicherten Stand,
  außer der Mensch will neu beginnen. Spielregeln und Computergegner stecken im Dokument,
  der Stand übersteht Neuladen, Fehler der Leinwand erscheinen darunter („Dem Geist melden“). Sicherheit: jede
  Leinwand läuft in einem `sandbox`-iframe mit eigenem, undurchsichtigem Ursprung (kein Zugriff auf Sitzung, Cookies
  oder `/api`), Netz nur zu cdn.jsdelivr.net, unpkg.com, cdnjs.cloudflare.com und esm.sh (CSP), keine Formulare;
  Nachrichten nur über `postMessage`, an der Oberfläche begrenzt (Abstand, Anzahl). Skripte: `lifespace.leinwand`.
- **Sinne ohne LLM und Gespräch über Stimme (0.11):** lokal im Container, ohne Netz, jeweils als eigener
  Hilfsprozess des Controllers (ein Absturz trifft nie den Controller, ohne Nutzung wird der Speicher frei).
  Sprachausgabe mit Piper (`lifespace.lautsprecher.sagen(text)`, deutsche Stimmen „thorsten“ und „kerstin“)
  oder [Pocket TTS](https://github.com/kyutai-labs/pocket-tts) von Kyutai (Stimme „caro“; Modell CC BY 4.0;
  satzweise, Markdown und Links werden nicht vorgelesen), lokale Spracherkennung mit faster-whisper (STT-Anbieter
  `lokal`), Bildanalyse mit OpenCV (`lifespace.vision.analysieren()`: Personen mit YOLOX, Gesichter mit
  YuNet, Gesichtsmerkmale zum Wiedererkennen mit SFace). Die Modelle lädt der Controller beim ersten
  Gebrauch nach `data/modelle/` – nur aus festen Quellen mit SHA-256-Prüfung bzw. fester Revision.
  Während der Lautsprecher spricht, hört das Mikrofon nicht hin (keine Rückkopplung).
  Die Bildanalyse rechnet nur, wenn sich im Bild etwas verändert hat (`nur_bei_aenderung=True`), spätestens aber
  alle 15 s; solange ein Gesicht zu sehen ist, läuft die teure Personensuche nur alle 10 s.
  Das Skript `anwesenheit` erkennt, wer vor der Kamera ist: Unbekannte werden nach mehreren stabilen
  Sichtungen angelegt, Namen vergibt der Mensch (Seite „Geist“ → Personen) oder der Geist im Gespräch
  („Ich bin Maria“). Ereignisse `person.kommt`/`.geht`/`.neu`/`.da`; Anwesenheit vor der Kamera zählt auch
  für Freigaben. Der Geist begrüßt Bekannte, fragt Unbekannte nach dem Namen und führt ein durchgehendes
  Gespräch und spricht die Antwort. Ist ein Weckwort eingestellt, gilt nur Gesagtes mit Weckwort als an ihn
  gerichtet (auch „Kyma, ja“ für Freigaben) – Radio und Fernseher im Hintergrund werden ignoriert. Ohne Weckwort
  beantwortet er jede Äußerung, solange genau ein Mensch da ist oder gerade gesprochen wurde. Das Skript darf sich selbst verbessern; bewertet wird mit einem gesperrten
  Prüfstand (`examples/anwesenheit/test.py`). Gesichtsdaten liegen im geteilten Gedächtnis
  (`gesicht:<id>`), lassen sich in der Oberfläche endgültig löschen; nie benannte, 30 Tage nicht
  gesehene Gesichter löscht das Skript selbst. Hinweis: Lernstände (Sicherung bei Commits) enthalten
  sie bis zu 30 Tage weiter.
- **Gedächtnis** (`lifespace.memory`), **Ereignisse** (`lifespace.events`, Auslöser im Manifest),
  **Zeitpläne** (Cron im Manifest) und **neue Skripte** (`lifespace.process.spawn`).
- **Sandbox** mit bubblewrap: eigener Netzwerk-, PID-, User- und IPC-Namespace, kein
  Host-Dateisystem, kein `/dev` außer `null`, `zero`, `random` usw.
- **Manifest** `skript.yaml` je Skript: Einstiegspunkt, Ziel, Messwert, Autostart, Neustartregel
  (`nie` | `bei_fehler` | `immer`, mit Obergrenze und wachsender Wartezeit).
- **Versionierung** von `life-space/` nur durch den Controller und nur manuell; das Git-Verzeichnis
  liegt in `data/`. Rollback setzt den Stand zurück, ohne die Historie umzuschreiben.
  Zu jedem Commit sichert der Controller den **Lernstand** (Gedächtnis der Skripte: Gewichtungen,
  Kalibrierung, Einsichten, Ziele …) nach `data/lernstaende/<commit>.sqlite`; hat sich nur der
  Lernstand geändert, entsteht ein Commit ohne Dateiänderung (`--ohne-gedaechtnis` schaltet das ab).
  Ein Rollback setzt das Gedächtnis nur auf Wunsch mit zurück (`rollback COMMIT --gedaechtnis`,
  Oberfläche fragt nach); der aktuelle Lernstand wird vorher als `vor-rollback-*.sqlite` gesichert.
  Lernstände werden nach 30 Tagen lokal gelöscht (stündliche Prüfung); `rollback --gedaechtnis` geht nur, solange es den Lernstand gibt.
- **Netzlaufwerk** (NFS/CIFS) optional für `life-space/`; fehlt es, starten keine Skripte.
- **Default- und Fallback-LLM**: Ist das Default nicht erreichbar oder sein Kontingent erschöpft, springt das Fallback ein.
  Modellnamen dynamisch – bietet ein Anbieter nur ein Modell an, wird es verwendet. Funktionsumfang
  je Konfiguration wie ein jarvis-LLM-Profil (`openai_compatible`,
  `openrouter`, `google`, `anthropic`, `fake`; Denktiefe, temperature „auto“, Tool-Calling nativ
  oder per Prompt, Zertifikatsanker, Wiederholung bei 429/502/503, Streaming, Limits).
- **Pakete** installiert der Controller in `data/venv`, die read-only in der Sandbox liegt.
- **Audit-Log** (SQLite) aller Aufrufe, des LLM-Verbrauchs und der Paketinstallationen.

## Start mit Docker (von Hand)

```bash
cp config/controller.example.toml config/controller.toml  # [llm] provider, model, api_url …
cp config/secrets.example.toml config/secrets.toml        # API-Key eintragen
scripts/searxng-einrichten.sh                             # eigene SearXNG-Instanz
docker compose up -d --build
# → http://127.0.0.1:8080/   (aus dem Netz: LIFESPACE_BIND=0.0.0.0 docker compose up -d)
```

**Anmeldung:** Benutzer `admin`. Ist noch kein Passwort gesetzt, legt er es bei der ersten
Anmeldung fest. Ändern unter „Konfiguration → System → Anmeldung“; vergessen oder
direkt setzen: `scripts/alsctl passwort` bzw. im Container
`docker exec -it ai-life-space /app/.venv/bin/python -m controller passwort`. Ein neues Passwort
beendet alle Sitzungen (Cookie, 30 Tage gültig). Fehlversuche werden gebremst.

**Gast (nur ansehen):** Benutzer `gast` sieht alles, kann aber nichts ändern, starten oder löschen, nicht chatten
und den Browser nicht als Kamera oder Mikrofon anmelden. Das Passwort setzt der Admin unter „Konfiguration → System →
Anmeldung → Gast-Zugang“ oder mit `scripts/alsctl passwort --gast` (abschalten: `--gast-entfernen`). Gesperrt wird im
Server über eine Positivliste der Lesemethoden – neue Methoden sind für den Gast gesperrt, bis sie dort stehen. Der Gast
sieht auch Gespräche, Personen, Internet-Verlauf und Logs; Geheimnisse (Schlüssel, Passwörter) nie: Der Abruf ist für ihn
gesperrt, und taucht ein gespeichertes Geheimnis in einer Antwort auf (Log, Adresse, Mount-Option), sieht er nur „•••“.

Zugriff aus dem Tailscale-Netz, ohne den Port nach außen zu öffnen:
`sudo tailscale serve --bg --http=8080 http://127.0.0.1:8080` → `http://<rechnername>:8080/`.

Der Container startet automatisch, sobald Docker läuft (`restart: always`). Im Container hält
ein Supervisor (`controller/supervisor.py`) den Controller am Laufen: Nach einem Absturz startet
er ihn neu, und antwortet die Weboberfläche dreimal hintereinander nicht, beendet er den
hängenden Controller und startet ihn ebenfalls neu. Fällt der Supervisor selbst aus, startet
Docker den Container neu.

Eingebunden werden `config/`, `data/` und `life-space/`. Der Container braucht für bubblewrap
`apparmor=unconfined` und `systempaths=unconfined`; statt der seccomp-Vorgabe von Docker gilt eine eigene Sperrliste
(`deploy/seccomp.json`). Von den Root-Rechten behält er nur, was Benutzerwechsel und Signale der Skripte brauchen. Grenzen in
`.env`: `LIFESPACE_RAM` (Standard `8g`) und `LIFESPACE_CPUS` (Standard unbegrenzt).

Nur wer das **Netzlaufwerk** nutzt, braucht zusätzlich `SYS_ADMIN`. Dafür in `.env` eintragen (der Installer erledigt das,
wenn es in der Konfiguration eingeschaltet ist; die Override-Datei nur nennen, falls vorhanden) und neu starten:
`COMPOSE_FILE=docker-compose.yml:docker-compose.netzlaufwerk.yml`

### Netzfilter

Der Container erreicht das Internet, aber keine internen Adressen: privat, Tailnet, Link-Local, der Rechner selbst. Was er dort
braucht, steht in `.env` (der Installer trägt beim ersten Mal die Ziele aus der Konfiguration ein); danach `docker compose up -d`:

```bash
LIFESPACE_NETZ_ERLAUBT=llm.example.lan:443,192.0.2.20:8000   # Name, Adresse oder Netz, wahlweise mit :port
LIFESPACE_NETZ_GESPERRT=198.51.100.0/24                      # zusätzlich, falls das eigene Netz öffentliche Adressen nutzt
LIFESPACE_NETZFILTER=an                                      # aus = kein Netzfilter
```

Die Ziele lassen sich auch in der Oberfläche ändern: Konfiguration → Internet → **Interne Ziele**, bestätigt mit dem
Admin-Passwort, sofort wirksam. Der Controller reicht die Änderung nur weiter; geprüft und gespeichert wird sie vom
Root-Prozess des Netzfilters in einem eigenen Volume, das der Controller weder lesen noch schreiben kann. Dort lassen sich nur
einzelne Rechner mit Port freigeben, ganze Netze nur in `.env`. Es gilt, was zuletzt geändert wurde: ein neuer Wert von
`LIFESPACE_NETZ_ERLAUBT` ersetzt die Liste aus der Oberfläche. Nach `alsctl passwort` verlangt der Netzfilter weiter das alte
Passwort, bis du das neue auf dem Rechner übernimmst:

```bash
docker exec -u 0 ai-life-space ai-life-space-start passwort-uebernehmen
```

Grenze dieses Schutzes: Das Passwort läuft bei der Eingabe durch den Controller. Wäre er in diesem Moment schon befallen,
könnte er es mitlesen.

Ist das LLM nicht erreichbar, weil der Filter es sperrt, steht das in der Fehlermeldung. Lässt sich der Filter nicht setzen,
startet der Container nicht (Grund im Log). Nicht erfasst ist die Suchmaschine, sie läuft in einem eigenen Container.

Ohne `config/controller.toml` gilt die Vorlage mit dem Test-LLM `fake` (antwortet „Echo: …“).
Beim ersten Start wird `life-space/` mit den Beispielen aus `examples/` gefüllt.

**Geheimnisse:** `config/controller.toml`, `config/secrets.toml` und `config/*.pem` sind
gitignored und per `.dockerignore` vom Image ausgeschlossen. Ein Pre-commit-Hook
(`scripts/git-hooks/pre-commit`, installiert von `scripts/install-hooks.sh`) blockiert jeden
Commit, der diese Dateien, Werte daraus (Key, URL, Host, Modell) oder Zertifikate enthält.

### Sicherung auf ein anderes Gerät
Eine zweite Installation im Verbund nimmt die Sicherungen auf; beide brauchen mindestens Version 0.11.66. Eine Netzwerkfreigabe,
zusätzliche Rechte für den Container oder weitere Öffnungen im Netzfilter sind nicht nötig, weil alles über die signierte
Verbund-Verbindung läuft.

1. Konfiguration → Verbund: Partner eingetragen, Verbund auf beiden Seiten an.
2. Konfiguration → System → Sicherung: Ziel wählen, „Täglich sichern“ an, speichern.

Gesichert werden Gedächtnis, Gespräche, Gesichter und Stimme, Skripte samt Versionen, Lernstände und Einstellungen. Nicht
gesichert wird, was sich neu laden lässt (Modelle, Pakete), außerdem Protokolle und die Datei `.env`. Übertragen werden nur geänderte
Teile. War der Partner aus, wird die Sicherung nachgeholt.

Die Sicherungen liegen beim Partner **unverschlüsselt** unter `data/fremdsicherungen/`, samt Zugangsdaten. Skripte kommen nicht
heran, wer Zugriff auf diesen Rechner hat, schon.

Die **Probe** holt die letzte Sicherung vollständig zurück und prüft Prüfsummen, Datenbanken, Zahl der Gedächtniseinträge und
Einstellungen. Am laufenden System ändert sie nichts.

**Wenn der Rechner verloren ist:**
1. Neu installieren (`install.sh`) und in `.env` bzw. unter „Interne Ziele“ den Partner freigeben, falls er im eigenen Netz steht.
2. Konfiguration → Verbund: denselben Namen wie vorher eintragen, dazu den Partner mit dem bisherigen Schlüssel. Er steht noch beim
   Partner und lässt sich dort mit dem Auge anzeigen.
3. Konfiguration → System → Sicherung: Ziel wählen, „Sicherungen anzeigen“, „Wiederherstellen“.

Das System prüft die Sicherung, startet neu und setzt sie ein. Der vorige Stand bleibt 30 Tage unter `data/sicherung/vorher-*`.
Auf der Kommandozeile: `scripts/alsctl sicherung liste --ziel NAME` und `scripts/alsctl sicherung wiederherstellen ID --ziel NAME`.

## Ohne Docker (Entwicklung)

Voraussetzungen: `sudo apt install bubblewrap python3 python3-venv git`

```bash
scripts/start.sh                 # Controller samt Weboberfläche im Vordergrund
scripts/alsctl status            # Zustand, LLM, Skripte
scripts/alsctl start reflexion   # Skript außer der Reihe starten   (stop, logs, manifest)
scripts/alsctl commit -m "Text"  # Stand von life-space/ sichern   (git-status, git-log, diff, rollback)
scripts/alsctl llm-test          # Testanfrage an das LLM
scripts/alsctl pip-install numpy # Paket für die Skripte
scripts/alsctl mount-status      # Netzlaufwerk   (mount, umount)
scripts/alsctl sicherung         # Sicherung auf ein anderes Gerät (liste, jetzt, probe, wiederherstellen ID)
scripts/alsctl audit -n 20       # Audit-Log (-t llm_usage | package_log)
scripts/alsctl passwort          # Passwort der Weboberfläche setzen (--gast: Gast, nur ansehen)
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
zeitplan: "*/15 * * * *" # Cron: zu diesen Zeiten starten
ausloeser: [tuer.*]      # Ereignisse, die das Skript starten
test: test.py            # bewertet Selbständerungen; letzte Zeile {"messwert": <Zahl>}
messwert_richtung: hoch  # hoch | niedrig
messwert_abstand: 0.05   # so viel besser muss eine Änderung messen (gegen Messrauschen)
```

```python
import lifespace

lifespace.ping()
antwort = lifespace.llm.ask("Hallo?")
for text in lifespace.llm.stream([{"role": "user", "content": "Erzähl was"}]):
    print(text, end="")
lifespace.packages.install("numpy")

lifespace.memory.set("zaehler", 1)                      # übersteht Neustarts
lifespace.events.publish("sensor.temp", {"wert": 21})   # Ereignis an alle Abonnenten
lifespace.events.subscribe("befehl.*", handler)
erg = lifespace.self.propose_change({"main.py": neuer_code}, beschreibung="schneller")
if erg["status"].startswith("angenommen"):
    lifespace.self.restart()                            # neue Version sofort aktivieren
lifespace.process.spawn("helfer", {"main.py": "print('hallo')"}, manifest={"ziel": "…"})
seite = lifespace.web.fetch("https://www.debian.org/")  # {"titel", "text", "status", …}
treffer = lifespace.web.search("bubblewrap")            # [{"titel", "url", "auszug"}]
jpg = lifespace.kamera.foto()                           # JPEG
print(lifespace.llm.see(jpg, "Was ist zu sehen?"))      # Vision über das LLM
text = lifespace.mikrofon.transkribieren(5)             # aufnehmen + STT
lifespace.lautsprecher.abspielen(wav_bytes, prioritaet=1)
lw = lifespace.leinwand.erstellen("Go-Brett", html, schnittstelle="sendet {zug}, versteht {zug}")
lifespace.events.publish("dialog.antwort", {"text": "Dein Zug!", "leinwaende": [lw["id"]]})   # im Chat zeigen
lifespace.leinwand.senden(lw["id"], {"zug": "Q16"})    # → lifespace.empfangen(fn) im Dokument
```

Im HTML einer Leinwand steht `lifespace` bereit: `bereit(zustand => …)`, `speichern(zustand)`,
`empfangen(nachricht => …)`, `senden(text, daten, {antwort: true, bild: canvas})` und `thema` („hell“/„dunkel“).

Arbeitsverzeichnis in der Sandbox ist `/life-space/<name>`; das ganze `life-space/` ist schreibbar.
Nachrichten- und Tool-Format: siehe `sdk/lifespace/llm.py`.

## Tests

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest                                        # alle Tests, parallel (~10 s)
.venv/bin/python -m pytest -n 0 tests/test_ipc.py -k stream  # ein einzelner Test
# im Container (prüft auch bubblewrap unter Docker):
docker run --rm --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --cap-add KILL --cap-add AUDIT_WRITE \
  --security-opt seccomp=deploy/seccomp.json --security-opt apparmor=unconfined \
  --security-opt systempaths=unconfined ai-life-space:latest /app/.venv/bin/python -m pytest -q tests
```

Die Sandbox-Tests starten echte bubblewrap-Prozesse und werden übersprungen, wenn `bwrap`
fehlt oder User-Namespaces gesperrt sind.
