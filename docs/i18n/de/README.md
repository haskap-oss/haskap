<p align="center">
  <img src="../../../assets/haskap-oss.png" alt="Haskap logo" width="112">
</p>

<h1 align="center">Haskap</h1>

<p align="center">
  <a href="../../../README.md">English</a> ·
  <a href="../zh-CN/README.md">简体中文</a> ·
  <a href="../es/README.md">Español</a> ·
  <a href="../hi/README.md">हिन्दी</a> ·
  <a href="../pt-BR/README.md">Português (Brasil)</a> ·
  <a href="../fr/README.md">Français</a> ·
  <a href="../ja/README.md">日本語</a> ·
  <a href="../ko/README.md">한국어</a> ·
  <b>Deutsch</b> ·
  <a href="../he/README.md">עברית</a> ·
  <a href="../ar/README.md">العربية</a> ·
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  Dies ist eine Übersetzung des <a href="../../../README.md">englischen Originals</a>; wo die beiden voneinander abweichen, gilt die englische Fassung.
</p>

<p align="center">
  Eine Open-Source-Softwarefabrik: die besten Open-Source-KI-Projekte, jedes für den Teil der Arbeit
  eingesetzt, den es am besten kann, verkettet zu einer Pipeline von Ihrer Idee bis zum gemergten
  Pull Request. Unverändert auf Ihrem eigenen Computer ausgeführt, jedes unter denselben Kontrollen:
  eine Sandbox, Ihr Ausgabenlimit, und nichts wird behalten, bevor Sie es freigeben.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap läuft unter Linux und macOS. Rechnen Sie mit Fehlern und Änderungen.

## Was es tut

Gute Software zu bauen braucht viele Schritte: die Idee ausformen, planen, den Code schreiben, ihn
testen, ihn auf Sicherheitsprobleme scannen, ihn reviewen und ihn ausliefern. All-in-one-Werkzeuge
erledigen einige dieser Schritte gut und den Rest nur nebenbei. Haskap gibt jeden Schritt an ein
Open-Source-Projekt, das genau für diesen Schritt gebaut wurde und schon von vielen Menschen genutzt
und getestet wird, und verkettet sie zu einer Pipeline, die Sie aus einer Unterhaltung heraus
starten.

- **Erst besprechen, dann ausführen.** Starten Sie eine Unterhaltung und erwähnen Sie Agenten per @,
  um die Idee zuerst auf die Probe zu stellen: den Critic, das **Red team**, den
  **Assumption auditor**, den **Novelty analyst** und den Reviewer oder Agenten, die Sie
  selbst erstellt haben. Nichts startet, bevor Sie es sagen ([Agenten](../../guides/agents.md)).
- **Ein Plan aus dem Katalog.** Beschreiben Sie, was Sie wollen. Haskap fragt nach, was es braucht,
  und schlägt einen Workflow aus 113 Katalogeinträgen vor: Coding-Agenten (OpenCode, Codex,
  OpenHands, Aider und mehr), Sicherheitsscanner (Trivy, Gitleaks, OSV-Scanner, Opengrep),
  Recherche-, Dokumentations- und Medienwerkzeuge sowie Skill-Pakete. Jeder Eintrag ist auf eine
  Version festgelegt und wird genau so ausgeführt, wie seine Autoren ihn gebaut haben
  ([Katalogeinträge](../../guides/entries.md)).
- **Von der Idee bis zum gemergten Pull Request.** Ein Lauf baut die Änderung, führt die Tests aus,
  prüft sie und lässt sie von einem Modell aus einer anderen Modellfamilie reviewen. Sie geben sie
  frei, Haskap öffnet den Pull Request und verfolgt seine Checks und Reviews, bis Sie mergen.
  Schlägt ein Check fehl, bietet Haskap **Beheben** an ([Workflows](../../guides/workflows.md)).
- **Dieselben Kontrollen für jedes Werkzeug.** Jeder Eintrag läuft in seiner eigenen Sandbox, über
  Ihre Verbindungen und innerhalb eines einzigen Ausgabenlimits; riskante Befehle werden geprüft,
  und was er erzeugt hat, wird geprüft. Nichts wird behalten, bevor Sie es freigeben
  ([Sicherheit](security.md)).
- **Ihre eigenen Agenten und Workflows.** Lassen Sie Haskap einen Agenten für eine Aufgabe
  erstellen, die Sie oft erledigen, oder speichern Sie einen Workflow, der Ihnen gefällt. Erwähnen
  Sie Ihre Agenten per @ in jeder Unterhaltung, nutzen Sie sie als Schritte, und exportieren oder
  importieren Sie Agenten und Workflows, um sie zu teilen.
- **Ihre Modelle, Ihre Maschinen.** Nutzen Sie ein Claude-, ChatGPT-, GitHub-Copilot-, Kimi- oder
  GLM-Abo, einen API-Schlüssel, OpenRouter oder ein lokales Modell
  ([Modellanbieter](../../models/providers.md)). Lassen Sie Läufe auf diesem Computer laufen, in
  einer VM darauf oder auf einer anderen Maschine, die Sie hinzufügen
  ([Maschinen](../../guides/machines.md)).
- **Jeder kann ein Projekt hinzufügen.** Der Katalog wächst per Pull Request: Ein
  Open-Source-Projekt, das als Eintrag hinzukommt, bekommt sofort die Sandbox, die Limits, die
  Modellverbindungen und die Workflows ([Mitwirken](CONTRIBUTING.md)).

## Installation

Unter Linux brauchen Sie x86-64 mit Kernel 6.12 oder neuer. ARM64 funktioniert aus dem Quellcode, wurde aber nicht
durchgängig verifiziert. Zur Mac-App siehe [macOS](../../install/macos.md). Native Windows-Unterstützung
ist experimentell und kommt ohne Docker, WSL oder virtuelle Maschine aus; siehe [Windows](../../install/windows.md).

### Desktop-App (.deb)

Laden Sie die `.deb` von [Releases](https://github.com/haskap-oss/haskap/releases) herunter, dann:

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Oder bauen Sie das Paket selbst aus einem Checkout des Quellcodes mit `make deb`; siehe [Pakete bauen](../../install/desktop-app.md#build-the-packages).

Öffnen Sie **Haskap OSS** aus Ihrem Anwendungsmenü. Beim ersten Start prüft es diesen Rechner und
fragt, welche Größe installiert werden soll (**Light**, **Medium** oder **Full**); installiert wird erst, wenn Sie
gewählt haben. Danach öffnet es Haskap. Zum Entfernen: `sudo apt remove haskap-desktop`.

[Installationsgrößen](../../install/sizes.md) listet die Einträge jeder Größe und den Speicherplatz, den jede braucht.

### Mac-App

Die Mac-App läuft nativ, ohne virtuelle Maschine. Laden Sie sie von
[Releases](https://github.com/haskap-oss/haskap/releases) herunter und lesen Sie dann [macOS](../../install/macos.md)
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
`./setup.sh status` zeigt, was installiert ist. Details: [Erste Schritte](../../install/getting-started.md).

## Erster Start

1. Klicken Sie auf **Auf diesem Computer starten**: Sie brauchen kein Konto. Um Haskap auf einem anderen
   Gerät zu öffnen, fügen Sie später unter **Einstellungen, Zugriff und Geräte** eine Anmeldung hinzu ([Zugriff](../../install/access.md)).
2. Verbinden Sie ein Modell unter **Settings, Models**.
3. Beschreiben Sie in einer neuen Unterhaltung, was Sie wollen.

## Genehmigungsmodi

Haskap prüft, was ein Lauf gemacht hat, bevor etwas behalten wird. Der Genehmigungsmodus legt fest, wie viel Haskap tut, ohne Sie zu fragen. Sie wählen ihn über den Chip neben der Senden-Schaltfläche; **Fragen** ist die Voreinstellung.

| | **Fragen** | **Prüfungen bestanden** | **Voll automatisch** |
|---|---|---|---|
| Behalten, was ein Lauf gemacht hat | fragt Sie | behält es, wenn jede Prüfung bestanden ist, sonst fragt es | behält es und sagt Ihnen, was die Prüfungen gefunden haben |
| Den Plan eines Laufs ändern, während er läuft | fragt Sie | fragt Sie | ändert ihn und sagt es in der Unterhaltung |
| Das Ausgabenlimit eines Laufs erhöhen, oder wie oft sein Plan sich ändern darf | fragt Sie | fragt Sie | erhöht es, wenn sich der Rest lohnt, und sagt es |
| Push zu GitHub | fragt Sie | fragt Sie | fragt Sie |
| Eine Aktion mit Risiko **Sehr hoch**: eine, die etwas postet, bezahlt oder nicht rückgängig zu machen ist | fragt Sie | fragt Sie | fragt Sie |

In jedem Modus bleiben das Ziel und die Prüfungen am Ende, wie sie sind, und Ihr tägliches Ausgabenlimit für API-Schlüssel gilt. Ein neuer Modus gilt für jeden Lauf, dessen Prüfungen ab dann fertig werden ([Wie Haskap einen Lauf steuert](../../guides/workflows.md#haskap-drives-the-run)).

## Dokumentation

- [Erste Schritte](../../install/getting-started.md)
- [Katalogeinträge](../../guides/entries.md)
- [Modellanbieter](../../models/providers.md) und [Anbieterregeln](../../models/providers-policy.md)
- [Abrechnung und Limits](../../models/billing-and-limits.md)
- [Sicherheit](security.md)
- [macOS](../../install/macos.md)
- [Windows (experimentell)](../../install/windows.md)
- [Fehlerbehebung](../../install/troubleshooting.md)
- [Gesamte Dokumentation](../../README.md)

## Frei und unfrei

Haskap und alles in diesem Repository außerhalb von `nonfree_upstream/` ist Open Source.
Einträge, deren Lizenz nicht frei ist (etwa nur für nicht-kommerzielle Nutzung), liegen in
`nonfree_upstream/` unter ihren eigenen Lizenzen, und Haskap fragt nach, bevor ein Plan einen davon nutzt.
Nichts in Haskap setzt sie voraus. Siehe [Freie und unfreie Einträge](../../guides/entries.md#free-and-non-free-entries)
und [Compliance](../../reference/compliance.md).

Lizenz: Apache-2.0 ([LICENSE](../../../LICENSE)). [Hinweise zu Drittanbieter-Software](../../../THIRD_PARTY_NOTICES.md).

## Mitwirken

Du möchtest mithelfen? Lies zuerst [Zu Haskap beitragen](CONTRIBUTING.md): Dort steht, was Haskap ist und welchen Regeln jede Änderung folgt.
