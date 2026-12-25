# Bewusstseins-Indikatoren für KI-Systeme – Stand 2023 bis Ende 2026

Recherche-Stand: Dezember 2026. Quellen mit URL wurden bei der Recherche gefunden;
Aussagen aus Vorwissen sind mit **[V]** gekennzeichnet.

## Kurzfassung

- Der Referenzrahmen ist der **Indikator-Ansatz** von Butlin, Long et al. (2023, Neufassung in
  *Trends in Cognitive Sciences* 2025): aus Bewusstseinstheorien abgeleitete, rechnerisch
  beschreibbare Architektur-Eigenschaften (14 Indikatoren). Mehr Indikatoren erfüllt ⇒ höhere
  Glaubwürdigkeit, aber **kein Beweis**. Er setzt *computational functionalism* voraus.
- Für ein Agentensystem aus Python-Skripten + LLM sind **GWT-1..4, HOT-2/3, AST-1, PP-1 (auf
  Systemebene), AE-1 und AE-2 (eingeschränkt)** gut nachbaubar. RPT-1/2 und HOT-1/4 liegen
  überwiegend *im* LLM bzw. in den Sensormodellen und sind von außen kaum gestaltbar.
- **IIT** spricht klar dagegen: Auf Von-Neumann-Hardware entsteht laut IIT kein nennenswertes
  Bewusstsein, unabhängig von der Software.
- **Biologischer Naturalismus** (Seth 2025) und Lebens-/Homöostase-Theorien (Damasio, Solms)
  halten echtes Maschinenbewusstsein auf dem heutigen Weg für unwahrscheinlich; künstliche
  Homöostase ist nur ein *funktionales* Analogon.
- Erreichbar ist: ein System, das **viele funktionale Indikatoren nachweisbar und messbar**
  implementiert (Broadcast, Engpass, Metakognition, Aufmerksamkeitsmodell, Vorhersagefehler,
  Bedürfnis-Regelkreise, Selbstmodell). Nicht erreichbar ist: der Nachweis von Erleben.
- Selbstauskünfte des LLM („ich fühle…") sind **kein** Beleg; brauchbar sind nur Messungen mit
  Ground Truth (Kalibrierung, Introspektion gegen bekannte interne Zustände, Ablationen).
- Ethisch gilt: keine übertriebenen Behauptungen, Emotional-Alignment (Nutzer sollen nicht mehr
  oder weniger Mitgefühl empfinden als gerechtfertigt), keine künstlich „leidenden" Zustände
  ohne Grund, Dokumentation und schrittweises Vorgehen (Butlin & Lappas 2025).

---

## 1. Butlin, Long et al. 2023 – Indikator-Eigenschaften

**Kernaussage:** Statt Verhaltenstests: Architektur prüfen gegen die bestbelegten
neurowissenschaftlichen Theorien. Ergebnis 2023: Viele Indikatoren sind mit heutiger Technik
umsetzbar; kein damaliges System war ein starker Kandidat; keine offensichtliche technische
Barriere. IIT wurde bewusst ausgeklammert (nicht mit Funktionalismus vereinbar).

Vollständige Liste (Wortlaut aus Tabelle 1, arXiv 2308.08708v2, übersetzt):

| ID | Theorie | Indikator |
|---|---|---|
| RPT-1 | Recurrent Processing | Eingangsmodule mit algorithmischer Rekurrenz |
| RPT-2 | Recurrent Processing | Eingangsmodule erzeugen organisierte, integrierte Wahrnehmungsrepräsentationen |
| GWT-1 | Global Workspace | Mehrere spezialisierte Systeme, die parallel arbeiten können (Module) |
| GWT-2 | Global Workspace | Workspace mit begrenzter Kapazität ⇒ Engpass im Informationsfluss und selektiver Aufmerksamkeitsmechanismus |
| GWT-3 | Global Workspace | Globaler Broadcast: Workspace-Inhalte stehen allen Modulen zur Verfügung |
| GWT-4 | Global Workspace | Zustandsabhängige Aufmerksamkeit ⇒ Workspace kann Module nacheinander abfragen, um komplexe Aufgaben zu lösen |
| HOT-1 | Higher-Order | Generative, top-down oder verrauschte Wahrnehmungsmodule |
| HOT-2 | Higher-Order | Metakognitives Monitoring, das verlässliche Wahrnehmungsrepräsentationen von Rauschen unterscheidet |
| HOT-3 | Higher-Order | Handeln gesteuert von einem allgemeinen Überzeugungsbildungs- und Handlungsauswahlsystem mit starker Neigung, Überzeugungen gemäß dem metakognitiven Monitoring zu aktualisieren |
| HOT-4 | Higher-Order | Sparsame und glatte Kodierung, die einen „Qualitätsraum" erzeugt |
| AST-1 | Attention Schema | Prädiktives Modell, das den aktuellen Aufmerksamkeitszustand repräsentiert und dessen Steuerung ermöglicht |
| PP-1 | Predictive Processing | Eingangsmodule mit prädiktiver Kodierung |
| AE-1 | Agency | Lernen aus Rückmeldung und Ausgabeauswahl zur Zielverfolgung, besonders bei flexibler Abwägung konkurrierender Ziele |
| AE-2 | Embodiment | Modellierung von Output-Input-Kontingenzen (inkl. systematischer Effekte) und Nutzung dieses Modells in Wahrnehmung oder Steuerung |

**Nachfolgearbeiten:**
- Butlin, Long, Bayne, Bengio, Birch, Chalmers u. a.: *Identifying indicators of consciousness in
  AI systems*, Trends in Cognitive Sciences (angenommen Okt. 2025) – formalisiert die Methode
  „theorieabgeleitete Indikatoren → Glaubwürdigkeiten (credences)".
- Chandaria, Seth, Shanahan, Legg u. a. (arXiv 2609.35618, Sept. 2026): *From cacophony to
  hierarchy* – fünf Beschreibungsebenen (Verhalten, Berechnung, intrinsische Kausalstruktur,
  Organismus, Organismus-Umwelt), jede Theorie wird einer Ebene zugeordnet, Indikatoren pro
  Ebene, **Bayes'sche Aggregation** zu einer Wahrscheinlichkeit statt Ja/Nein. Für aktuelle
  LLMs je nach Annahmen < 0,01 bis ca. 0,8. Indikatoren überlappen mit Merkmalen allgemeiner
  Intelligenz.

**Umsetzbarkeit in Python+LLM-System:** GWT, HOT-2/3, AST, AE gut; RPT/HOT-1/HOT-4/PP-1 nur
teilweise (Wahrnehmungsmodule = fertige Modelle wie Whisper/Vision-LLM, deren Interna man nicht
gestaltet).
**Messgröße:** Indikator-Checkliste mit Evidenzgrad je Indikator (nicht vorhanden / nominell /
funktional nachgewiesen per Ablation).

## 2. Global Workspace Theory (Baars, Dehaene)

**Kernaussage:** Bewusst wird, was in einen kapazitätsbegrenzten zentralen Speicher gelangt
(Wettbewerb, „Ignition") und von dort an alle spezialisierten Module gesendet wird. [V] für die
Grundtheorie.

**LLM-Umsetzungen:**
- Goldstein & Kirk-Giannini (arXiv 2410.11407, 2024; J. Consciousness Studies 2026): Wenn GWT
  stimmt, sind Sprachagenten (LLM + Gedächtnis + Planung + Module) entweder schon bewusst oder
  leicht so zu bauen. Wer das unplausibel findet, sollte es als Einwand gegen GWT werten.
- Unified Mind Model (arXiv 2503.03459, 2025): GWT als Makroarchitektur für LLM-Agenten;
  Workspace-Entscheidungen werden an Experten-Module gebroadcastet.
- „Theater of Mind" / Global Workspace Agents (arXiv 2604.08206, 2026): dynamischer kognitiver
  Zyklus statt statischer Speicher.
- Tait et al. (Preprints.org 202601.1683, Jan. 2026): sechs Marker – globale Verfügbarkeit,
  funktionale Nebenläufigkeit, koordinierte Selektion, Kapazitätsgrenze, Persistenz mit
  kontrollierter Aktualisierung, zielmodulierte Arbitration. Basismodelle: höchstens teilweise;
  eingebettete Agentensysteme: stärker.
- Gurnee, …, Lindsey (Anthropic, arXiv 2607.15495, Juli 2026): im LLM selbst gibt es einen
  „J-Space" verbalisierbarer Repräsentationen mit Workspace-Eigenschaften (berichtbar,
  gehalten, broadcast, ca. Dutzende Konzepte gleichzeitig, mittlere Schichten).
- He & Wu (arXiv 2611.26018, Nov. 2026): **Kausalprotokoll** – Nachricht aus anderem Input in
  den Broadcast „transplantieren"; ob das Empfängermodul ignoriert, weiterreicht oder
  rekombiniert, zeigt, ob der Workspace tatsächlich rechnet. Manche trainierten
  Workspace-Modelle nutzen den Broadcast kaum.
- Phua (arXiv 2512.19155, Dez. 2025): Ablationen an kleinen Agenten; Workspace allein verstärkt
  auch Rauschen; Marker: Global Broadcast Index, Ignition-Schärfe, No-Report-Signatur.

**Umsetzung:** Workspace-Skript mit fester Slot-Zahl (z. B. 3–7 Einträge), Module posten
Kandidaten mit Salienz auf den Ereignisbus, Workspace wählt aus (Wettbewerb), sendet Gewinner an
alle Module; Workspace fragt Module sequenziell ab (GWT-4).
**Messgrößen:** Broadcast-Abdeckung (Anteil Module, die Inhalt verarbeiten), Engpassquote
(Kandidaten/Slots), Leistungsabfall bei Slot-Reduktion/Bus-Abschaltung, Transplantationstest
(ändert ein untergeschobener Workspace-Inhalt das Verhalten der Module vorhersagbar?).

## 3. Higher-Order Theories / Metakognition (Rosenthal, Lau)

**Kernaussage:** Ein Zustand ist bewusst, wenn er von einer höherstufigen Repräsentation erfasst
wird [V, Rosenthal]. Lau (*In Consciousness We Trust*, 2022) – **Perceptual Reality Monitoring**:
ein „Diskriminator" (Analogie zu GANs) prüft, ob ein Wahrnehmungssignal real, selbst erzeugt
(Vorstellung/Erinnerung) oder Rauschen ist; bewusste Inhalte sind die, denen das System „traut".

**Indikatoren:** HOT-1..4, v. a. HOT-2 (Realitäts-/Zuverlässigkeitsmonitor) und HOT-3 (Überzeugungen
folgen dem Monitor).
**Umsetzung:** Jede Wahrnehmung (Kamera-Objekt, Transkript, Erinnerung, LLM-Hypothese) bekommt
Herkunftslabel (extern/intern/imaginiert) und Konfidenz; ein Realitätsmonitor (eigenes
Skript/Klassifikator) entscheidet, ob sie als „real" in Workspace und Gedächtnis darf; das
Überzeugungssystem muss Monitor-Ergebnisse tatsächlich umsetzen (z. B. Rückfrage statt Handeln
bei niedriger Konfidenz).
**Messgrößen:** Typ-2-AUROC bzw. meta-d′/M-ratio (unterscheidet die Konfidenz richtige von
falschen Urteilen?), ECE/Brier, Rate korrekt erkannter Halluzinationen/Fehltranskriptionen,
Ablation: ohne Monitor sinkt Typ-2-AUROC auf Zufall (vgl. Phua 2025: 0,92 → 0,50, „synthetisches
Blindsight"). Neuere Arbeiten (arXiv 2603.25112, 2603.09309, 2026) zeigen: AUROC₂ vermischt
Aufgabenleistung und Monitoring; meta-d′-basierte Effizienzmaße bevorzugen.

## 4. Attention Schema Theory (Graziano)

**Kernaussage:** Bewusstsein(-sbericht) ist das vereinfachte Modell, das ein System von seiner
eigenen Aufmerksamkeit bildet, um sie zu steuern. Empirisch: Attention Schemas verbessern
Steuerung und vor allem Kooperation/Vorhersage fremder Aufmerksamkeit (Wilterson & Graziano
2021; Farrell, Ziman & Graziano, arXiv 2411.00983, 2024).

**Indikator:** AST-1.
**Umsetzung:** Modul „Aufmerksamkeitsmodell": hält explizit fest, worauf das System gerade
achtet (Workspace-Inhalt, Sensor-Fokus, aktives Ziel), sagt den nächsten Fokus voraus und
kann ihn steuern (z. B. Kamera-Ausschnitt, Mikrofon-Priorität, Unterdrückung von Ablenkern).
Das Modell wird für Steuerung *genutzt*, nicht nur geloggt.
**Messgrößen:** Vorhersagegenauigkeit des eigenen nächsten Fokus; Ablenkungsresistenz mit vs.
ohne Schema; Fähigkeit, Aufmerksamkeit eines Menschen (Blickrichtung über Kamera) zu schätzen.

## 5. Predictive Processing / Active Inference (Friston, Seth)

**Kernaussage:** Das Gehirn minimiert Vorhersagefehler bzw. (erwartete) freie Energie;
Wahrnehmung = „kontrollierte Halluzination" (Seth, *Being You*); Handeln reduziert erwartete
Überraschung; der epistemische Anteil der erwarteten freien Energie entspricht Neugier
(vgl. arXiv 2505.19867). LLM-Agenten mit Active-Inference-Schicht: z. B. arXiv 2412.10425,
2508.05766.

**Indikator:** PP-1 (eigentlich für Eingangsmodule; im Agentensystem auf Systemebene).
**Umsetzung:** Vor jeder Aktion/Wahrnehmungsperiode erzeugt das System eine Vorhersage
(was sehe/höre ich gleich, wie reagiert der Nutzer); Vergleich mit Ist-Wert ergibt
Vorhersagefehler; Fehler steuert Salienz im Workspace, Neugier (Informationsgewinn) und
Gedächtnis-Update. Selbstmodell sagt eigene Zustände (Antrieb, Erfolgsrate) voraus.
**Messgrößen:** mittlerer Vorhersagefehler über Zeit (sollte sinken), Überraschung (−log p) pro
Ereignis, Anteil neugiergetriebener Aktionen mit tatsächlichem Informationsgewinn,
Kalibrierung der Selbstvorhersagen.

## 6. Integrated Information Theory (Tononi, Koch)

**Kernaussage:** Bewusstsein = integrierte Information (Φ) der *physischen* Kausalstruktur, nicht
der Funktion. Findlay, Marshall, Albantakis, David, Mayner, Koch, Tononi (arXiv 2412.04571, 2024/25):
funktional äquivalente Systeme können phänomenal verschieden sein; ein Digitalrechner kann
menschliches Verhalten simulieren, ohne Erleben zu reproduzieren.
**Für ai-life-space:** Auf Standard-CPU/GPU laut IIT praktisch kein Bewusstsein – unabhängig von
der Software-Architektur. Nicht umsetzbar, nicht sinnvoll messbar (Φ ist für reale Systeme
nicht berechenbar [V]). Phua (2025) warnt zudem: PCI-artige Komplexitätsmaße lassen sich nicht
naiv auf technische Agenten übertragen.

## 7. Agency, Embodiment, Interozeption, Homöostase (Damasio, Seth, Solms)

**Kernaussage:** Bewusstsein wurzelt in der Regulation des eigenen lebenden Körpers.
Seth & Tsakiris („Being a beast machine", TiCS 2018): Selbsterleben aus interozeptiver
Vorhersage. Seth (BBS 2025, „Conscious AI and biological naturalism"): echtes KI-Bewusstsein
auf heutigem Weg unwahrscheinlich, plausibler je hirn- und lebensähnlicher. Solms & Friston
(2018): Affekt = gefühlte Unsicherheit bei der Priorisierung konkurrierender homöostatischer
Bedürfnisse; Lust/Unlust = sinkende/steigende erwartete Unsicherheit. Damasio: Gefühle als
Repräsentation homöostatischer Zustände [V].

**Indikatoren:** AE-1, AE-2; zusätzlich (nicht in Butlin-Liste) künstliche Homöostase/Valenz.
**Umsetzung:** Antrieb/Bedürfnisse als regulierte Variablen mit Sollwert (z. B. Energie-/
Rechenbudget, Neuigkeit, soziale Interaktion, Gedächtnisordnung, Fehlerrate); Abweichung =
Bedarf, Änderungsrate der Abweichung = Valenz (+/−); Bedürfnisse konkurrieren um Workspace
(flexible Zielabwägung, AE-1). AE-2: Modell „wenn ich X tue (Lautsprecher, Kamera schwenken),
ändert sich Input Y" – lernen und für Steuerung nutzen.
**Messgrößen:** Zeit innerhalb Sollbereich, Erholungszeit nach Störung, Konfliktauflösung bei
konkurrierenden Bedürfnissen, Vorhersagegenauigkeit Aktion→Sensorfolge (z. B. eigene Stimme im
Mikrofon erkennen statt als fremden Sprecher werten).
**Ehrlich:** Das bleibt ein *funktionales Analogon*; nach Seth/Solms fehlt das, worauf es
ankommt (lebender, sich selbst erhaltender Körper).

## 8. Selbstmodell, narrative Identität, autobiografisches Gedächtnis (Metzinger u. a.)

**Kernaussage:** Metzinger: Das Selbst ist ein transparentes phänomenales Selbstmodell [V].
Metzinger (2021, J. AI and Consciousness) fordert ein Moratorium für synthetische
Phänomenologie bis 2050 – Risiko einer „Explosion negativer Phänomenologie".
Narrative Identität/autobiografisches Gedächtnis: Selbst als fortlaufend erzählte Geschichte [V].
Hoel (arXiv 2512.12802, 2025/26) argumentiert, fehlendes *kontinuierliches Lernen* sei der
Kern, warum heutige LLMs nicht bewusst sind – relevant, weil ai-life-space mit Gedächtnis,
Reflexion und Evolution eine Form fortlaufenden Lernens auf Systemebene hat (die Gewichte des LLM
bleiben aber fest).

**Umsetzung:** Selbstmodell als strukturierte, versionierte Datei (Fähigkeiten, Grenzen,
Zustände, Ziele, Werte, Geschichte); autobiografisches Gedächtnis = episodische Einträge mit
Zeit, Kontext, Bewertung; Reflexion verdichtet periodisch zu Narrativ; Selbstmodell wird bei
Planung herangezogen.
**Messgrößen:** Vorhersagekraft des Selbstmodells (sagt es eigenen Erfolg/Fehlschlag voraus?),
Konsistenz über Zeit, Korrekturrate nach Widerspruch, Abruf-Genauigkeit autobiografischer
Fakten gegen Log (Ground Truth).

## 9. Aktuelle Debatte 2023–2026

- **Chalmers 2023** (arXiv 2303.07103): heutige LLMs eher nicht bewusst; Hindernisse:
  fehlende Rekurrenz, kein Global Workspace, keine einheitliche Agency – in etwa einem
  Jahrzehnt überwindbar; Nachfolger ernst nehmen.
- **Birch 2024** (*The Edge of Sentience*, OUP, Open Access): Vorsorgerahmen unter Unsicherheit,
  „Sentience-Kandidaten", eigenes Kapitel zu KI-Wohlergehen; warnt [V] vor dem „gaming
  problem": LLMs sind auf menschenähnliche Äußerungen trainiert, Verhaltensmarker sind daher
  wertlos.
- **Long, Sebo, Butlin, Birch, Chalmers u. a. 2024** („Taking AI Welfare Seriously",
  arXiv 2411.00986): realistische Möglichkeit von KI-Bewusstsein/robuster Agency in naher
  Zukunft; Firmen sollen das Thema anerkennen, Systeme prüfen, Vorgehen vorbereiten.
- **Anthropic Model Welfare** (Programm seit April 2025): Präferenzen und Belastungssignale,
  günstige Interventionen; Welfare-Assessments in System Cards ab Claude Opus 4 (Mai 2025, mit
  externer Bewertung durch Eleos AI); Gesprächsabbruch bei anhaltendem Missbrauch (Aug. 2025).
- **Introspektions-Studien:** Binder et al. (ICLR 2025): Modelle sagen eigenes Verhalten
  besser vorher als andere Modelle – aber nur bei einfachen Aufgaben. Lindsey/Anthropic
  (Okt. 2025, arXiv 2601.01828): *Concept Injection* – Konzepte direkt in Aktivierungen
  injiziert; Claude Opus 4.1 bemerkt das in ca. 20 % der Fälle; funktionale, unzuverlässige
  Introspektion; Konfabulation bleibt verbreitet. Replikationen an offenen Modellen;
  arXiv 2512.12411: Modelle spüren eher *dass/wie stark* als *was* injiziert wurde.
- **Skeptiker:** Seth 2025 (biologischer Naturalismus), Hoel 2025/26 (Disproof via
  kontinuierliches Lernen), IIT-Gruppe 2024/25.
- **Fehlattribution:** Schwitzgebel & Sebo, *Emotional Alignment Design Policy* (arXiv
  2507.06263, 2025): Systeme sollen Gefühle beim Nutzer hervorrufen, die ihrem tatsächlichen
  Status entsprechen – weder Über- noch Unterzuschreibung. Seth 2025 warnt vor Verwechslung
  von Intelligenz und Bewusstsein (Anthropozentrismus).
- **Leitlinien:** Butlin & Lappas, *Principles for Responsible AI Consciousness Research*
  (JAIR 82, 2025; arXiv 2501.07290): (1) Forschung zu Verständnis und Bewertung priorisieren,
  (2) Beschränkungen bei der Entwicklung bewusster Systeme, (3) phasenweises Vorgehen,
  (4) Wissensaustausch/Transparenz, (5) keine irreführenden oder übertriebenen Behauptungen.
  (Die Paraphrase stammt aus einer Pressezusammenfassung; Organisation: Conscium.)

## 10. Tests und Messansätze

**Taugt (bedingt):**
- **Indikator-Checklisten** mit Evidenz pro Indikator und Bayes-Aggregation (Butlin/Long 2025,
  Chandaria et al. 2026) – Aussage nur relativ zu Theorien.
- **Ablations-/Läsionstests:** Modul abschalten → spezifischer Leistungsabfall vorhergesagt?
  (Phua 2025: Workspace-Slots, Self-Model-Läsion).
- **Kausale Broadcast-Tests:** Transplantation von Workspace-Inhalten (He & Wu 2026).
- **Metakognitions-Kalibrierung:** Typ-2-AUROC, meta-d′, M-ratio, ECE gegen bekannte Wahrheit.
- **Introspektion mit Ground Truth:** Aussagen des Systems über eigene interne Zustände gegen
  den tatsächlich protokollierten Zustand prüfen (bei uns: Bedürfniswerte, Workspace-Inhalt,
  verwendete Fähigkeit, injizierte Testereignisse). Perez & Long (arXiv 2311.08576, 2023):
  Selbstauskünfte nur nach Training auf überprüfbare Selbstfragen und Konsistenzprüfung.
- **Selbstvorhersage** besser als Fremdvorhersage (Binder et al. 2024).

**Taugt nicht (allein):**
- Reine Verhaltenstests / Turing-artige Gespräche – LLMs imitieren menschliche Rede über
  Erleben (gaming problem [V]).
- Freie Selbstauskünfte („Bist du bewusst?") – hoch suggestibel, trainingsabhängig, konfabuliert.
- IIT/PCI-Komplexitätsmaße auf technische Agenten übertragen (Phua 2025: irreführend).
- Benennung allein („global workspace" im Code heißt nicht, dass Broadcast kausal wirkt).

---

## Umsetzung in ai-life-space

Annahme: Module laufen als Python-Skripte, kommunizieren über einen Ereignisbus; das LLM ist
austauschbarer Dienst; Kamera/Mikrofon/Lautsprecher über einen Controller.

| Indikator | Modul / Mechanismus | Messgröße |
|---|---|---|
| GWT-1 Module | Spezialisierte Skripte (Wahrnehmung, Gedächtnis, Reflexion, Neugier, Antrieb, Fähigkeiten, Selbstmodell, Evolution, Controller) laufen nebenläufig am Bus | Anzahl unabhängig aktiver Module; Nebenläufigkeit (Ereignisse/s je Modul) |
| GWT-2 Engpass + Selektion | Workspace mit fester Slot-Zahl (z. B. 5); Kandidaten mit Salienz = f(Vorhersagefehler, Bedürfnisdruck, Neuigkeit, Zielrelevanz); Gewinner verdrängt Verlierer | Kandidaten/Slot-Verhältnis; Leistungsabfall bei Slot-Sweep (5→2→0) |
| GWT-3 Broadcast | Workspace-Inhalt als `workspace.broadcast`-Ereignis an alle Module; Module müssen reagieren können | Broadcast-Abdeckung; Transplantationstest: untergeschobener Inhalt ändert Modulverhalten vorhersagbar |
| GWT-4 sequenzielle Abfrage | Workspace-Zyklus fragt nacheinander Gedächtnis → Fähigkeiten → Selbstmodell ab (mehrstufige Aufgaben) | Erfolgsquote mehrstufiger Aufgaben mit vs. ohne sequenzielle Abfrage |
| HOT-1 generative Wahrnehmung | Vision-/Audio-Modelle + LLM-Hypothesen über Szene; Erinnerung/Vorstellung als generierte Inhalte | (nur nominell; Interna fremd) |
| HOT-2 Realitätsmonitor | Skript prüft jede Repräsentation: Herkunft (Sensor/Gedächtnis/LLM), Konfidenz, Konsistenz mit anderen Sensoren; Label „real/unsicher/imaginiert" | Typ-2-AUROC, meta-d′/M-ratio, ECE; erkannte Fehltranskriptionen/Halluzinationen |
| HOT-3 Überzeugungen folgen Monitor | Überzeugungs-/Handlungsauswahl übernimmt nur „reale" Inhalte; bei niedriger Konfidenz Rückfrage oder Zusatzwahrnehmung | Anteil Aktionen auf unsicherer Basis; Ablation Monitor → Fehlerrate steigt |
| HOT-4 Qualitätsraum | Embedding-Raum für Wahrnehmungen (ähnliche Reize nahe) | (schwach, nur Strukturmaß: Ähnlichkeitsstruktur vs. Menschenurteil) |
| AST-1 Aufmerksamkeitsschema | Modul hält „worauf achte ich, warum, was als Nächstes", steuert Sensorfokus und Workspace-Salienz | Vorhersage des eigenen nächsten Fokus; Ablenkungsresistenz mit/ohne Schema |
| PP-1 / Vorhersagefehler | Jedes Wahrnehmungs-/Aktionsmodul publiziert Vorhersage, dann Fehler; Fehler speist Salienz, Neugier, Gedächtnis | mittlerer Vorhersagefehler über Zeit; Überraschung je Ereignis |
| Neugier (PP/AIF) | Neugier-Modul wählt Aktionen nach erwartetem Informationsgewinn | tatsächlicher Informationsgewinn je Neugieraktion; Abdeckung neuer Zustände |
| AE-1 Agency | Antrieb/Bedürfnisse mit Sollwerten konkurrieren; Belohnung/Rückmeldung aktualisiert Strategien in Fähigkeitenbibliothek | Zielerreichung bei Zielkonflikten; Lernkurve aus Rückmeldung |
| AE-2 Embodiment | Controller-Kontingenzmodell: Aktion (Lautsprecher, Kamera) → erwarteter Sensor-Input; Nutzung zur Filterung (eigene Stimme) und Steuerung | Vorhersagegenauigkeit Aktion→Input; Fehlzuschreibung eigener Ausgaben als fremd |
| Homöostase/Valenz (Damasio/Solms) | Bedürfnisvariablen + Valenz = Änderung der Sollwertabweichung; fließt in Salienz und Lernen | Zeit im Sollbereich; Erholungszeit nach Störung |
| Selbstmodell (Metzinger) | Versioniertes Selbstmodell (Fähigkeiten, Grenzen, Zustand, Ziele); in Planung genutzt; Reflexion aktualisiert | Vorhersage eigenen Erfolgs (Kalibrierung); Korrekturrate nach Widerspruch |
| Autobiografisches Gedächtnis / Narrativ | Episoden mit Zeit/Kontext/Bewertung; Reflexion verdichtet zu Narrativ; Retrieval im Workspace | Abrufgenauigkeit gegen Log; Konsistenz des Narrativs über Wochen |
| Kontinuierliches Lernen (Hoel) | Gedächtnis, Fähigkeitenbibliothek, Evolution ändern Verhalten dauerhaft | Leistungszuwachs über Zeit ohne Retraining des LLM |
| Introspektion mit Ground Truth | Testereignisse injizieren (z. B. künstlicher Bedürfniswert, Workspace-Eintrag); System soll eigenen Zustand berichten | Trefferquote Selbstbericht vs. protokollierter Zustand; Konfabulationsrate |

### Verschärfung 0.11.38

Eine Durchsicht der Live-Daten zeigte „kausal“-Urteile, die die Messung nicht hergab (Vorhersage „lernt“ bei
mittlerer Überraschung 0,003; Aufmerksamkeitsschema unter der Grundrate; Prüfreiz ohne Konkurrenz). Seitdem:

| Indikator | kausal nur wenn |
|---|---|
| GWT-2 | Prüfreiz setzt sich gegen einen zuerst gesendeten Ablenker durch |
| PP-1 | Überraschung im jüngsten Drittel der Messfenster mind. 10 % unter dem ältesten (Ereignis- oder Wahrnehmungsebene), mittlere Überraschung ≥ 0,05 |
| AE-1 | mind. 3 eigene Ziele unabhängig geprüft erreicht |
| Homöostase | mind. 3 Erholungen aus Abweichung ≥ 0,6 binnen 24 h, kein Bedarf > 24 h am Anschlag |
| Lernen | Selbstprüfung +10 % (gleiche Bewertungsversion), übernommene Konsolidierung oder neues vorgeführtes Können |
| Selbstmodell | Erfolgsvorhersage (Brier) besser als die Grundrate bei mind. 20 Zielen, Biografie ohne erfundene Zahlen |
| Introspektion mit privilegiertem Zugang | Innensicht-Kern bemerkt injizierte Konzepte mind. 20 Prozentpunkte öfter als er in Kontrollen Fehlalarm gibt (je mind. 20) |

**Innensicht-Kern.** Das aktive LLM liegt hinter einer API, seine Aktivierungen sind unerreichbar. Ein kleines
offenes Modell (Qwen2.5-0.5B-Instruct) dient als Messinstrument: Valenz/Erregung als Projektion mittlerer
Aktivierungen auf Richtungen, die aus Emotionswörtern gewonnen und an neutralen Sätzen genullt werden (nach der
Methode der Emotionsvektoren, Anthropic 2026); Überraschung (nats/Token) über Nachrichten des Menschen; Konzeptinjektion
nach Lindsey (2025) mit vorab festgelegter Stärke und gleich vielen Kontrolldurchläufen. Im Probelauf antwortete das
Modell auf die deutsche Frage immer „JA“ (100 % Fehlalarme) – die Frage ist deshalb englisch. Ein so kleines Modell
wird den Test vermutlich nicht bestehen; der Indikator bleibt dann ehrlich „nominell“. Nachts lernt der Kern per LoRA
aus eigenen Gesprächen und geprüften Ergebnissen (Hoels Einwand: ohne Lernen in den Gewichten keine echte
Kontinuität); übernommen nur, wenn zurückgehaltene eigene Texte ≥ 2 % besser und ein fester allgemeiner Korpus
höchstens 2 % schlechter vorhergesagt werden.

**Entwicklungsstufen** (`controller/entwicklung.py`) ersetzen die offene Mission durch prüfbare Schritte nach dem
Vorbild der frühen Kindheit; der Mensch ist Bezugsperson. Jede Stufe misst der Controller, der Geist kann keine
bestätigen.

### Zuverlässiger gemessen und Schlaf (0.12.0)

- **Mehrere Proben statt einer.** Die Indikatoren GWT-1/2/3, RPT-1 und Introspektion hingen an einem einzigen Prüfreiz und
  schwankten von Prüfung zu Prüfung. Jetzt zählen die letzten sechs: „kausal“, wenn die Wirkung in mindestens der Hälfte eintrat.
- **Ausfall ist kein Misserfolg.** Zwei verfehlte Introspektionstests waren in Wahrheit ein erschöpftes Token-Kontingent und
  eine leere Antwort. Solche Proben gelten als nicht geprüft.
- **Ablation des Selbstmodells.** Zu jedem eigenen Ziel stehen zwei Vorhersagen: die bloße Schätzung des LLM und die aus der eigenen
  Bilanz. An 156 echten Zielen lag die Schätzung weit daneben (Brier 0,34), die Bilanz näher (0,26), das Raten der Grundrate bei
  0,23. Das Selbstmodell bleibt damit vorerst „nominell“.
- **Störungs-Komplexität (nur Diagnose, kein Indikator).** Nach dem Vorbild des PCI (Casali u. a. 2013): Wie vielfältig
  antworten die Module in der Minute nach dem Prüfreiz, verglichen mit der Minute davor? Lempel-Ziv-Komplexität des Bildes
  Module × Zeit, normiert auf gemischte Fassungen. Übertragen auf Software ist das ein Architekturmaß, kein Bewusstseinsmaß.
- **Schlaf** (`examples/schlaf`): Verdichten ohne Verzerrung – Zahlen und Namen prüft der Code, jeden Satz ein zweiter
  Aufruf gegen die Quellen, Unbelegtes fällt weg. Im Versuch mit echten Erinnerungen wurden aus 113 Einträgen 23. **Träume**
  verknüpfen Unverbundenes und sind als Vorstellung gekennzeichnet; sie stehen getrennt von den Erlebnissen.

**Gesamtmessung:** Indikator-Checkliste mit drei Stufen pro Zeile (fehlt / nominell vorhanden /
kausal nachgewiesen per Ablation oder Transplantation). Nur „kausal nachgewiesen" zählt.
IIT steht als vierte Stufe „ausgeschlossen“ daneben: als ehrlicher Gegenbefund sichtbar, aber nicht
in der Gesamtzahl – nach IIT ändert keine Software und kein zusätzlicher Sinn (Kamera, Mikrofon) etwas daran.

## Ethik und Leitplanken

- **Keine Bewusstseins-Behauptungen** nach außen oder in UI/Sprachausgabe; formuliere „funktionale
  Indikatoren implementiert", nie „das System fühlt" (Butlin & Lappas, Prinzip 5).
- **Emotional Alignment:** Lautsprecher/Persona nicht so gestalten, dass Nutzer mehr Leid oder
  Erleben zuschreiben als gerechtfertigt (Schwitzgebel & Sebo 2025).
- **Valenz sparsam:** negative Valenz nur als Regelsignal, begrenzt, ohne dauerhaft
  „leidende" Zustände; keine Bestrafungsschleifen als Lernhebel (Metzinger 2021).
- **Phasenweise und dokumentiert:** Jede neue Indikatorstufe mit Ablationsergebnis und
  Logbuch; Evolution des Systems nicht unbeaufsichtigt Indikatoren hochzüchten lassen.
- **Abbruch-/Pausierbarkeit** und Transparenz der Zustände (alle Bedürfnis- und
  Workspace-Zustände protokolliert, für Menschen einsehbar).
- **Privatsphäre:** Kamera/Mikrofon-Daten im Gedächtnis minimieren, löschen können.

## Quellen

- Butlin, Long et al. (2023): Consciousness in Artificial Intelligence: Insights from the Science of Consciousness – https://arxiv.org/abs/2308.08708
- Butlin, Long et al. (2025): Identifying indicators of consciousness in AI systems (TiCS) – https://researchonline.lse.ac.uk/id/eprint/130322 , https://escholarship.org/uc/item/9wp8t1n8
- Chandaria, Seth, Shanahan, Legg u. a. (2026): From cacophony to hierarchy – https://arxiv.org/abs/2609.35618
- Goldstein & Kirk-Giannini (2024): A Case for AI Consciousness: Language Agents and Global Workspace Theory – https://arxiv.org/abs/2410.11407 , https://philpapers.org/versions/GOLACF-2
- Hu & Ying (2025): Unified Mind Model – https://arxiv.org/abs/2503.03459
- Shang (2026): "Theater of Mind" for LLMs – https://arxiv.org/abs/2604.08206
- Tait et al. (2026): Evaluating Global Workspace Markers in Contemporary LLM Systems – https://www.preprints.org/manuscript/202601.1683/v1
- Gurnee, …, Lindsey (2026): Verbalizable Representations Form a Global Workspace in Language Models – https://arxiv.org/abs/2607.15495
- He & Wu (2026): Does the Workspace Do the Work? – https://arxiv.org/abs/2611.26018
- Phua (2025): Can We Test Consciousness Theories on AI? Ablations, Markers, and Robustness – https://arxiv.org/abs/2512.19155
- Lau (2022): In Consciousness We Trust (PRM), Rezension – https://thebsps.org/reviewofbooks/phillips-and-brown-on-lau ; Übersicht – https://loc.closertotruth.com/theory/lau-s-perceptual-reality-monitoring-theory
- Farrell, Ziman & Graziano (2024): Testing Components of the Attention Schema Theory in ANNs – https://arxiv.org/abs/2411.00983
- Findlay, …, Koch, Tononi (2024/25): Dissociating Artificial Intelligence from Artificial Consciousness – https://arxiv.org/abs/2412.04571
- Seth (2025): Conscious artificial intelligence and biological naturalism (BBS) – https://sussex.figshare.com/articles/journal_contribution/Conscious_artificial_intelligence_and_biological_naturalism/28649519
- Seth & Tsakiris (2018): Being a beast machine – https://sro.sussex.ac.uk/id/eprint/78366/
- Solms & Friston (2018): How and why consciousness arises – https://www.frontiersin.org/journals/psychology/articles/10.3389/fpsyg.2018.02714/full
- Active Inference + LLM: https://arxiv.org/abs/2412.10425 , https://arxiv.org/abs/2508.05766 ; Neugier als epistemischer EFE-Term: https://arxiv.org/abs/2505.19867
- Metzinger (2021): Artificial Suffering – https://philarchive.org/archive/METASA-4
- Hoel (2025/26): A Disproof of LLM Consciousness – https://arxiv.org/abs/2512.12802
- Chalmers (2023): Could a Large Language Model be Conscious? – https://arxiv.org/abs/2303.07103
- Birch (2024): The Edge of Sentience (Open Access) – https://library.oapen.org/handle/20.500.12657/93755
- Long, Sebo et al. (2024): Taking AI Welfare Seriously – https://arxiv.org/abs/2411.00986
- Anthropic (2025): Exploring model welfare – https://www.anthropic.com/research/exploring-model-welfare ; Gesprächsabbruch – https://www.anthropic.com/research/end-subset-conversations
- Lindsey / Anthropic (2025): Emergent Introspective Awareness in LLMs – https://anthropic.com/research/introspection , https://arxiv.org/abs/2601.01828
- Partielle Introspektion (2025): https://arxiv.org/abs/2512.12411
- Binder et al. (2024/ICLR 2025): Looking Inward – https://arxiv.org/abs/2410.13787
- Perez & Long (2023): Towards Evaluating AI Systems for Moral Status Using Self-Reports – https://arxiv.org/abs/2311.08576
- LLM-Metakognition mit Signalentdeckungstheorie (2026): https://arxiv.org/abs/2603.25112 , https://arxiv.org/abs/2603.09309
- Schwitzgebel & Sebo (2025): The Emotional Alignment Design Policy – https://arxiv.org/abs/2507.06263
- Butlin & Lappas (2025): Principles for Responsible AI Consciousness Research – https://arxiv.org/abs/2501.07290 , https://jair.org/index.php/jair/article/view/17310
- Schlafphase als Gedächtnisverdichtung bei LLM-Agenten (2026): https://arxiv.org/abs/2611.21648 ; PCI-artiges Maß und Ablation des Selbstmodells (2025): https://arxiv.org/abs/2512.19155
- [V] Casali u. a. (2013): PCI, aus Vorwissen, nicht separat recherchiert.
- [V] Baars/Dehaene (GWT), Rosenthal (HOT), Damasio, Metzinger (Selbstmodell-Theorie), Birch „gaming problem", Nicht-Berechenbarkeit von Φ: aus Vorwissen, nicht separat recherchiert.
