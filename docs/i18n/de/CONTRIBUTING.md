<h1 align="center">Zu Haskap beitragen</h1>

<p align="center">
  <a href="../../../.github/CONTRIBUTING.md">English</a> ·
  <a href="../zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <a href="../es/CONTRIBUTING.md">Español</a> ·
  <a href="../hi/CONTRIBUTING.md">हिन्दी</a> ·
  <a href="../pt-BR/CONTRIBUTING.md">Português (Brasil)</a> ·
  <a href="../fr/CONTRIBUTING.md">Français</a> ·
  <a href="../ja/CONTRIBUTING.md">日本語</a> ·
  <a href="../ko/CONTRIBUTING.md">한국어</a> ·
  <b>Deutsch</b> ·
  <a href="../he/CONTRIBUTING.md">עברית</a> ·
  <a href="../ar/CONTRIBUTING.md">العربية</a> ·
  <a href="../id/CONTRIBUTING.md">Bahasa Indonesia</a> ·
  <a href="../ru/CONTRIBUTING.md">Русский</a> ·
  <a href="../tr/CONTRIBUTING.md">Türkçe</a> ·
  <a href="../vi/CONTRIBUTING.md">Tiếng Việt</a> ·
  <a href="../pl/CONTRIBUTING.md">Polski</a>
</p>

<p align="center">
  Dies ist eine Übersetzung des <a href="../../../.github/CONTRIBUTING.md">englischen Originals</a>; wo die beiden voneinander abweichen, gilt die englische Fassung.
</p>

Schön, dass du vorbeischaust. Haskap steht noch am Anfang, und jede Hilfe, egal wie groß, macht
einen echten Unterschied: ein Fehlerbericht, ein Fix, eine Übersetzung, Arbeit an der Mac- oder
Windows-Version, ein neuer Katalogeintrag oder ein Feature, das du dir wünschst. Diese Seite
erklärt, was Haskap sein will, wie du es zum Laufen bringst und worauf wir bei einem Pull Request
achten.

## Was wir bauen

Software zu bauen braucht viele Schritte: die Idee ausformen, planen, den Code schreiben, testen,
Sicherheitsprüfungen, Review und Ausliefern. Viele Open-Source-Projekte machen einen dieser
Schritte richtig gut. Haskap bringt sie zusammen. Jeder Schritt geht an das Projekt, das ihn am
besten kann, die Projekte werden zu einer Pipeline verkettet, und das Ganze läuft aus einer
Unterhaltung heraus, mit deinen eigenen Modellen auf deinen eigenen Maschinen.

Haskap will diese Projekte nicht ersetzen oder nachbauen, was sie tun. Es ist die Schicht um sie
herum: die Sandbox, das Ausgabenlimit, die Modellverbindungen, die Workflows und die Freigabe am
Ende. Braucht eine Aufgabe eine neue Art von Werkzeug, ist die Antwort meistens ein neuer
Katalogeintrag und nicht neuer Code in Haskap, der die Aufgabe selbst erledigt.

## Das Versprechen, aus dem alles andere folgt

Jedes Projekt im Katalog soll genau so funktionieren wie ohne Haskap: jedes Feature, jeder Modus
und jeder unterstützte Agent, über jede Modellverbindung und überall, wo es laufen kann. Wenn
etwas, das ein Upstream-Projekt kann, in Haskap nicht funktioniert, ist das ein Fehler in seinem
Adapter. Bitte behebe ihn oder melde ihn, statt ihn als Einschränkung aufzuschreiben. Bevor du an
einem Eintrag arbeitest, lies dir das Upstream-Projekt gründlich durch (README, Doku,
Konfiguration und Kommandozeilenoptionen), damit du alles kennst, was es können soll. Braucht ein
Feature etwas, das die Person selbst mitbringen muss, etwa ein eigenes Konto oder die Zustimmung
zu einer Lizenz, fragt Haskap danach. Das Feature fällt nicht weg.

Daraus ergeben sich ein paar Regeln:

- Upstream-Code wird nie verändert. Jeder Eintrag führt den Upstream-Quellcode auf einem
  festgelegten Commit aus, geprüft über seinen Hash. Haskap ändert, was um ein Projekt herum
  passiert, nicht das Projekt selbst.
- Alles ist festgelegt, und nichts aktualisiert sich selbst. Ein neueres Upstream-Release kommt
  als neuer Pin, sein Adapter wird erneut geprüft und seine Tests laufen noch einmal.
- Schlüssel und Konten kommen immer nur von der Person selbst, über Haskaps Kontosystem. Bau nie
  den Testschlüssel oder die Standard-Zugangsdaten eines Upstream-Projekts ein.
- Jeder Eintrag bekommt dieselben Kontrollen: die Sandbox, die Ausgaben- und Anfragelimits, die
  Prüfung riskanter Befehle, die Prüfungen dessen, was er erzeugt hat, und die Freigabe. Adapter
  unterscheiden sich nur darin, wie sie das umsetzen.
- Sicherheit wird vom System erzwungen, nicht über Vertrauen. Lässt sich eine Sandbox oder eine
  Prüfung nicht einrichten, startet der Lauf nicht, und nichts weicht stillschweigend auf etwas
  Schwächeres aus. Haskap braucht für sich selbst nie Administratorrechte.

Uns ist auch sehr wichtig, wie es sich anfühlt, Haskap zu benutzen. Man soll sagen können, was
man will, aus einfachen Optionen wählen und verstehen, was gerade passiert, ohne eine
Konfigurationsdatei zu lesen oder ein Terminal zu öffnen.

## Einrichten

Du brauchst Linux auf x86-64 mit Kernel 6.12 oder neuer. macOS geht auch, aber der Großteil der
Entwicklung passiert auf der Linux-Seite.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` installiert, was fehlt, und prüft jeden Download gegen seinen festgelegten Hash. Du
kannst es jederzeit erneut ausführen, um eine Installation fortzusetzen oder zu reparieren. Es
baut auch die in Rust geschriebenen Teile von Haskap (`harness/platform/`), mit deinem eigenen Rust oder, wenn
das fehlt oder zu alt ist, mit einem festgelegten, das es herunterlädt. Wenn du diesen Rust-Code
änderst, führ es noch einmal aus.

Um die Oberfläche ganz ohne Schlüssel auszuprobieren, führ `make demo-empty` aus. Das startet die
echte App mit geskripteten Agenten und lokalen Platzhaltern, sodass nichts ein Modell aufruft oder
deinen Computer verlässt.

Tests laufen über `scripts/run_tests.py`. Führ die Tests für den Teil aus, den du geändert hast,
zum Beispiel:

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

Vor dem Mergen muss die gesamte Testsuite durchlaufen. Sie ist groß, also musst du sie nicht
komplett ausführen, während du arbeitest.

## Wie du helfen kannst

**Fehler.** Eröffne ein Issue mit dem Formular für Fehlerberichte. Schreib, was du gemacht hast,
was du erwartet hast und was passiert ist, dazu dein Betriebssystem und wie du Haskap installiert
hast. Fixes sind sehr willkommen, und kleine sind ein guter Weg, den Code kennenzulernen.

**Mac und Windows.** Linux kommt zuerst, dann macOS, dann Windows, und jedes davon soll dasselbe
Versprechen erfüllen, bevor wir es fertig nennen. Wenn du einen Mac oder einen Windows-PC hast,
gehört Testen und Beheben dort gerade zum Nützlichsten überhaupt. In
[TO-DO.md](../../../TO-DO.md) stehen die offenen Punkte.

**Übersetzungen.** Die App gibt es in 15 Sprachen, und jeder Text darin ist in alle übersetzt, in
`harness/ui/words/<code>.json` (manche Texte haben zusätzlich eine Mac-Version). Wenn du Text in der
App änderst oder hinzufügst, muss er ebenfalls übersetzt werden. Muttersprachler, die die
vorhandenen Übersetzungen durchsehen, wären eine große Hilfe. Die Doku bleibt auf Englisch, bis auf
das README, die Sicherheitsseite und diesen Leitfaden, die unter `docs/i18n/` übersetzt sind.
Änderst du eine dieser Seiten, braucht es dieselbe Änderung in allen 15 Übersetzungen.

**Katalogeinträge.** Jeder Eintrag ist ein Upstream-Projekt, festgelegt in
`catalog_upstream/<id>/`, plus ein Adapter in `adapters/<id>_adapter/`.
[Wie ein Eintrag aufgebaut ist](../../guides/entries.md#how-an-entry-is-built) geht die einzelnen
Teile durch. Schau dir einen bestehenden Adapter für eine ähnliche Art von Projekt an, bevor du
einen neuen anfängst. Ein neuer Eintrag kommt in die Installation Full; welche Einträge einen Platz in Light oder Medium verdienen, prüft das Haskap-Team ([Installationsgrößen](../../install/sizes.md)).

**Features.** Für alles, was größer als ein Fix ist, eröffne bitte zuerst ein Issue, damit wir
besprechen können, wie es passt, bevor du Zeit hineinsteckst.

Ein neues Feature von Haskap selbst kommt als eines der [Experimente](../../guides/experiments.md): verborgen, seine Routen abgelehnt, bis die Person die Experimente installiert, und es verlässt sie erst, wenn das Haskap-Team es für fertig hält. Ein neuer oder aktualisierter Katalogeintrag und ein Fix gehören nicht dorthin. [AGENTS.md](../../../AGENTS.md) beschreibt, wie das geht, für dich und deinen Coding-Agenten.

## Wie ein Projekt in den Katalog kommt

Ein Open-Source-Projekt hinzuzufügen oder auf ein neueres Release zu bringen, folgt immer denselben
Schritten:

1. **Lies alles.** README, Doku, Konfiguration, Kommandozeilenoptionen, Plugins, Konnektoren und
   optionale Extras, damit du alles kennst, was es kann.
2. **Prüf die Lizenz.** Eine freie Lizenz kommt in den Hauptkatalog. Eine Lizenz, die nicht frei
   ist, die Weitergabe aber trotzdem erlaubt, kommt in den Non-free-Bereich, so wie bei Debian.
   Bedingungen, die die Weitergabe verbieten oder die Nutzung zusammen mit anderen Werkzeugen,
   halten es draußen.
3. **Leg es unverändert fest.** Importier es mit `scripts/upstream_import.py` auf einem
   festgelegten Commit (einem Release-Tag, wo es einen gibt). Committet wird nur sein Datensatz,
   mit dem Hash des Baums. Alles, was es installiert, ist ebenfalls über einen Hash festgelegt,
   mit abgeschalteten Selbstaktualisierungen und abgeschalteter Telemetrie.
4. **Bring jedes Feature zum Laufen.** Installier, was jedes Feature braucht. Jeder Dienst, den es
   nutzen kann (eine GitHub-Anmeldung, Sentry, Notion, ein Bild- oder Sprachanbieter), bekommt ein
   Konto in `adapters/<id>_adapter/accounts.yaml`, aufgeführt unter `accounts:` im Manifest, mit dem, wofür
   es da ist. Die Person verbindet es einmal in der Einrichtung des Eintrags, und Läufe nutzen es
   von da an. Gehostete Konnektoren werden in `pack.remote_mcp` deklariert, mit OAuth im Browser
   der Person, wo der Dienst das nutzt. Hermes Agent und Knowledge Work Data sind gute Beispiele.
   Markier nie ein Feature als nicht verfügbar, weil es ein Konto braucht. Nur ein echtes
   Hindernis, etwa Bedingungen eines Anbieters, die es verbieten, wird zu einem Hinweis im
   Katalog, mit Begründung.
5. **Gib ihm Haskaps Kontrollen.** Es läuft in der Sandbox mit denselben Limits, Befehlsprüfungen,
   Ergebnisprüfungen und derselben Freigabe wie jeder andere Eintrag. Wo Haskap etwas selbst
   erledigt (einen Pull Request nach deiner Freigabe öffnen, ein neueres Release als neuer Pin),
   ersetzt das den eigenen Weg des Eintrags.
6. **Mach es auffindbar.** Füg seine Zeile zur Katalogübersicht hinzu, seine Skills und
   "People ask for this when"-Zeilen (Leute fragen danach, wenn) zur Werkzeugsuche
   (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`), seine Sterne, Größen und
   seinen Drittanbieter-Hinweis, und seine Katalogtexte in allen 15 Sprachen.
7. **Teste es.** Füg Offline-Tests dafür hinzu und führ es live aus (`scripts/live_entry.py`), wo
   es ein Modell nutzt, und halte die Anfragen, die es dabei gebraucht hat, in seinem Manifest fest.

[Volle Funktionalität](../../guides/entries.md#full-functionality)
und [Wie ein Eintrag aufgebaut ist](../../guides/entries.md#how-an-entry-is-built)
gehen auf jeden Teil im Detail ein.

## Die Änderung schreiben

- Füge Tests für das hinzu, was du änderst, oder passe sie an.
- Wenn deine Änderung Code zurücklässt, den nichts mehr nutzt, lösch ihn. "Ungenutzt" heißt:
  Nichts, was eine Person heute erreichen kann (die App, die Kommandozeile, ein eingebauter
  Workflow, ein Befehl, den ein Agent ausführt), ruft ihn am Ende auf.
- Haskap hatte noch kein stabiles Release, also gibt es keinen Migrations- oder
  Kompatibilitätscode für Daten, die nur während der Entwicklung existiert haben. Ändere Formate
  direkt.
- Jede Datei beginnt mit einem kurzen Kopfkommentar (ihr Pfad, wofür sie da ist und wo sie
  verwendet wird), und über jeder Funktion steht ein Kommentar. Übernimm den Stil der Dateien um deine
  herum.
- Ein Teil von Haskaps Backend ist eine Rust-Bibliothek, `harness/platform/shared/native/`. Von ihr gibt es keine
  Python-Kopie: Der Rest von Haskap und jeder Adapter importiert das Python-Modul davor (zum
  Beispiel `harness/entries/kinds.py`). Adapter werden in Python geschrieben.
- Die Rust-Programme in `harness/platform/` spiegeln Python-Code, der als ihr Fallback bestehen bleibt. Wenn
  du das eine änderst, ändere auch das andere. Die Vergleichstests
  (`tests/entries/test_exec_guard_rust.py` und `tests/entries/test_native_helpers.py`) prüfen,
  dass sich beide weiterhin gleich verhalten.
- Schreib in der Oberfläche für die Person, die sie benutzt, in einfachen Worten. Die Seitenleiste
  kann auf beiden Seiten sitzen, also gehört alles, was in einer Ecke schwebt, auf die Seite, die
  ihr gegenüberliegt. Arabisch und Hebräisch spiegeln das Layout, also prüf deine Änderung auch in
  einer dieser Sprachen.
- Committe nie Zugangsdaten oder persönliche Daten.

## Einen Pull Request schicken

Beschränk jeden Pull Request auf eine Änderung. Schreib in die Beschreibung, was sich für
jemanden ändert, der Haskap benutzt, und wie du es getestet hast, auch was du nicht testen
konntest, etwa ein anderes Betriebssystem oder ein Konto, das du nicht hast. Die Vorlage für Pull
Requests enthält eine kurze Checkliste, die auf dieser Seite beruht.

Commit-Nachrichten in diesem Repo sind ein einfacher Satz, der beschreibt, was Haskap jetzt tut.
Beispiele findest du in `git log`.

Wenn du ein Sicherheitsproblem findest, poste es bitte nicht in einem öffentlichen Issue. Melde es
stattdessen vertraulich über GitHubs Security Advisories für dieses Repository.

Mit deinem Beitrag stimmst du zu, dass deine Arbeit wie der Rest von Haskap unter Apache-2.0
lizenziert ist ([LICENSE](../../../LICENSE)).
