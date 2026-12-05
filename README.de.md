<p align="center">
  <img src="assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.es.md">Español</a> ·
  <a href="README.hi.md">हिन्दी</a> ·
  <a href="README.pt-BR.md">Português (Brasil)</a> ·
  <a href="README.fr.md">Français</a> ·
  <a href="README.ja.md">日本語</a> ·
  <a href="README.ko.md">한국어</a> ·
  <b>Deutsch</b>
</p>

<p align="center">
  Dies ist eine Übersetzung des <a href="README.md">englischen Originals</a>; wo die beiden voneinander abweichen, gilt die englische Fassung.
</p>

<p align="center">
  Beliebte Open-Source-KI-Agenten und -Workflows, unverändert auf Ihrem eigenen Linux-Rechner oder Mac ausgeführt,
  jeweils unter denselben Kontrollen: eine eigene Sandbox, Ihr Ausgabenlimit, und nichts wird behalten,
  bevor Sie es freigeben.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap läuft unter Linux und macOS. Rechnen Sie mit Fehlern und Änderungen.

## Was es tut

- **Ein Katalog von Open-Source-Projekten.** Coding-Agenten, Recherchewerkzeuge, Sicherheitsscanner,
  Skill-Pakete und mehr, jedes auf eine Version festgelegt und genau so ausgeführt, wie seine Autoren es gebaut haben
  ([Katalogeinträge](docs/entries.md)).
- **Eine Unterhaltung.** Beschreiben Sie, was Sie wollen. Haskap fragt nach, was es braucht, schlägt einen Plan
  mit dem vor, was installiert ist, und führt ihn aus, sobald Sie auf Start run (Lauf starten) klicken.
- **Dieselben Kontrollen für jeden Eintrag.** Jeder Lauf ist in einer Sandbox eingeschlossen, nutzt Ihre Verbindungen,
  bleibt innerhalb Ihres Ausgabenlimits, riskante Befehle werden geprüft, und was er erzeugt hat, wird
  geprüft. Sie geben das Ergebnis frei, bevor irgendetwas behalten wird ([Sicherheit](docs/security.de.md)).
- **Ihre eigenen Agenten und Workflows.** Lassen Sie Haskap einen Agenten für eine Aufgabe erstellen, die Sie oft erledigen,
  und erwähnen Sie ihn dann per @ in jeder Unterhaltung oder nutzen Sie ihn als Schritt in einem Workflow
  ([Agenten](docs/agents.md), [Workflows](docs/workflows.md)).
- **Ihre Modelle.** Verbinden Sie ein Claude-, ChatGPT-, Kimi- oder GLM-Abo, OpenRouter oder einen API-Schlüssel
  unter Settings, Models ([Modellanbieter](docs/providers.md)).

## Installation

Unter Linux brauchen Sie x86-64 mit Kernel 6.12 oder neuer. ARM64 funktioniert aus dem Quellcode, wurde aber nicht
durchgängig verifiziert. Zur Mac-App siehe [macOS](docs/macos.md). Native Windows-Unterstützung
ist experimentell und muss ausdrücklich eingeschaltet werden; siehe [Windows](docs/windows.md).

### Desktop-App (.deb)

Laden Sie die `.deb` von [Releases](https://github.com/haskap-oss/haskap/releases) herunter, dann:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Öffnen Sie **Haskap OSS** aus Ihrem Anwendungsmenü. Beim ersten Start prüft es diesen Rechner und
fragt, welche Größe installiert werden soll (**Light**, **Medium** oder **Full**); installiert wird erst, wenn Sie
gewählt haben. Danach bittet es Sie, den Eigentümer einzurichten. Zum Entfernen: `sudo apt remove haskap-desktop`.

### Mac-App

Die Mac-App läuft nativ, ohne virtuelle Maschine. Laden Sie sie von
[Releases](https://github.com/haskap-oss/haskap/releases) herunter und lesen Sie dann [macOS](docs/macos.md)
zum ersten Öffnen, dazu, was auf einem Mac läuft und wie Läufe eingeschränkt werden.

### Aus dem Quellcode

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` installiert, was fehlt, prüft jeden Download gegen seinen festgelegten Hash und
öffnet Haskap in Ihrem Browser. Führen Sie es jederzeit erneut aus, um eine Installation fortzusetzen
oder zu reparieren. `./setup.sh --required-only` überspringt die Katalogeinträge, und
`./setup.sh check` zeigt, was installiert ist. Details: [Erste Schritte](docs/getting-started.md).

## Erster Start

1. Werden Sie Eigentümer: Ihre Gmail-Adresse, ein Haskap-Passwort, ein Gmail-App-Passwort, dann der
   Code, den Haskap Ihnen per E-Mail schickt ([Anmeldung](docs/access.md)).
2. Verbinden Sie ein Modell unter **Settings, Models**.
3. Beschreiben Sie in einer neuen Unterhaltung, was Sie wollen.

## Dokumentation

- [Erste Schritte](docs/getting-started.md)
- [Katalogeinträge](docs/entries.md)
- [Modellanbieter](docs/providers.md) und [Anbieterregeln](docs/providers-policy.md)
- [Abrechnung und Limits](docs/billing-and-limits.md)
- [Sicherheit](docs/security.de.md)
- [macOS](docs/macos.md)
- [Windows (experimentell)](docs/windows.md)
- [Fehlerbehebung](docs/troubleshooting.md)
- [Gesamte Dokumentation](docs/README.md)

## Frei und unfrei

Haskap und alles in diesem Repository außerhalb von `nonfree_upstream/` ist Open Source.
Einträge, deren Lizenz nicht frei ist (etwa nur für nicht-kommerzielle Nutzung), liegen in
`nonfree_upstream/` unter ihren eigenen Lizenzen, und Haskap fragt nach, bevor ein Plan einen davon nutzt.
Nichts in Haskap setzt sie voraus. Siehe [Freie und unfreie Einträge](docs/entries.md#free-and-non-free-entries)
und [Compliance](COMPLIANCE.md).

Lizenz: Apache-2.0 ([LICENSE](LICENSE)). [Hinweise zu Drittanbieter-Software](THIRD_PARTY_NOTICES.md).
