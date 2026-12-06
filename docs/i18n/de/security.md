# Sicherheitsmodell

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · [Português (Brasil)](../pt-BR/security.md) · [Français](../fr/security.md) · [日本語](../ja/security.md) · [한국어](../ko/security.md) · **Deutsch**

Dies ist eine Übersetzung des [englischen Originals](../../reference/security.md); wo die beiden voneinander abweichen, gilt die englische Fassung.

Diese Seite beschreibt, was Haskap durchsetzt, wie es das tut und wovor es nicht
schützt. Maßgeblich ist der Code: Wo diese Seite und der Code sich widersprechen,
hat der Code recht. Was verifiziert wurde und in welchem Umfang, steht in
[capabilities.md](../../reference/capabilities.md).

## Was durchgesetzt wird

**Ihr Repository ändert sich nur durch Schritte, die Sie freigeben.** Ein Lauf kopiert das
Repository (einen Klon Ihres GitHub-Repositorys oder einen lokalen Checkout) in eine
Arbeitskopie und arbeitet dort. Ihre lokalen Branches, Remotes und Dateien werden nicht
verändert. Nach dem Review ist jeder Git-Schritt auf GitHub eine eigene Freigabe: den
finalen Commit auf einen Branch pushen, einen Pull Request öffnen (als Entwurf oder bereit),
ihn als bereit markieren, ihn mergen oder direkt auf den Default-Branch committen (für Fortgeschrittene). Haskap
führt jeden Schritt so aus, wie er freigegeben wurde, oder verweigert ihn. Es macht nie einen Force-Push, es aktualisiert
einen bestehenden Branch nur per Fast-Forward, und es mergt nur, wenn Sie den Merge
freigeben. In einem leeren Repository legt der erste Push außerdem den
Default-Branch auf einem leeren Basis-Commit an. Siehe
[Veröffentlichen](../../guides/workflows.md#publishing).

Liegt der Datenordner im Haskap-Checkout (`<checkout>/haskap-data`),
schreibt Haskap eine `pytest.ini` an die Spitze der dortigen Ordner für Arbeitskopien,
Worktrees, Snapshots und Projekte und zeigt sie auch innerhalb der Sandbox.
pytest hört an dieser Datei auf, nach Einstellungen zu suchen, sodass die Tests Ihres Projekts
nie Haskaps eigene `conftest.py` oder seine pytest-Einstellungen laden.

**Die Installation ist festgepinnt.** `./setup.sh` prüft das heruntergeladene uv gegen einen
festgelegten sha256, installiert die Python-Pakete aus `requirements.lock`, wobei jedes
Paket gegen seinen Hash geprüft wird, und installiert jede Laufzeitumgebung (Node, Codex,
Kimi Code CLI, Claude Code, GitHub Copilot CLI, pnpm) und jeden Katalogeintrag
erst, nachdem es die Digests in
`config/toolchains.yaml` geprüft hat. Google Chrome kommt aus Googles apt-Repository,
dessen Signaturschlüssel per Fingerprint festgelegt ist. Setup nutzt sudo nur für apt.

**Agenten arbeiten in einer Sandbox.** Jeder Befehl, der Agenten ausführt, läuft innerhalb von
bubblewrap. Das Terminal eines Agenten, sein Dateieditor und sein Archivleser, die
Tests des Ziels, Haskaps Prüfungen, Dokumentationsbeispiele und git in einer Arbeitskopie
laufen zusätzlich unter Landlock und einem seccomp-Filter. Die Browser-Prüfungen und die
Provider-Laufzeitumgebungen (Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI) laufen jeweils in einer eigenen
bubblewrap-Sandbox, ohne Landlock oder seccomp. Die Web-Werkzeuge
(`web_search`, `fetch_url`), der Leser für Aufzeichnungen, `delegate`, `think`, `finish`
und die Aufgabenliste laufen in Haskaps eigenem Prozess. Wo sich die Einschränkung nicht
herstellen lässt, startet nichts. Siehe [Sandbox](#sandbox).

**Katalogeinträge laufen unter denselben Kontrollen.** Jeder Katalogeintrag ist ein
festgepinntes, unverändertes Open-Source-Projekt, das der Supervisor des Laufs in einem
eigenen Jail startet (`harness/entries/broker.py`). Der Broker, nicht der Lauf, entscheidet,
was das Jail lesen und schreiben darf: die Installation des Eintrags, seinen Adapter-Ordner
und die beschreibbaren Orte des Laufs selbst. Die Modellanfragen des Eintrags gehen über
Haskaps Modell-Proxy, auf einem Grant, der abläuft, wenn er nicht am Leben gehalten wird, und
widerrufen wird, wenn der Eintrag endet; so gelten die Ausgaben- und Anfragelimits. Seine Befehle durchlaufen
dieselbe Prüfung riskanter Befehle wie die jedes Agenten
(`harness/entries/risk_service.py`), die im Fehlerfall sperrt (fail closed). Ein Eintrag, der
eigene Hosts erreichen muss, bekommt genau die Hosts, die sein Manifest nennt, über einen einzigen
Ausgang mit Allow-List (`harness/entries/way_out.py`); alles andere wird verweigert
und aufgezeichnet. Eine Anmeldung, Zahlung oder ein Kauf, den der Browser eines Eintrags gleich
ausführen würde, hält den Eintrag an, bis Sie darauf antworten, unabhängig vom Freigabemodus
(`harness/entries/browser_approval.py`). Der Body der Anfrage wird so gelesen, wie sein
Content-Type es angibt, und ein Body, der sich nicht lesen lässt, zählt als Anmeldung. Eine Freigabe
gilt 30 Sekunden lang für dieselbe Art von Aktion an denselben Origin. Siehe
[entries.md](../../guides/entries.md).

**Netzwerkzugriff ist eine benannte Berechtigung.** Jeder Prozess, den Haskap mit Code startet,
dem es nicht vertraut, bekommt eine Netzwerkberechtigung, die sich danach richtet, was der Prozess ist.
Siehe [Netzwerkberechtigungen](#netzwerkberechtigungen).

**Zugangsdaten erreichen nie einen Agenten.** Provider-Schlüssel bleiben im Egress-Proxy,
Abo-Zugangsdaten bleiben bei ihrer Laufzeitumgebung außerhalb der Sandbox, und das
GitHub-Token bleibt beim Publisher. Siehe [Zugangsdaten](#zugangsdaten).

**Das Build-Review ist standardmäßig blind und unabhängig.** Jeder Reviewer arbeitet in einem
Snapshot ohne Git-Historie, Branch-Namen oder Autor, unter einer undurchsichtigen Kandidaten-ID,
und sieht das Urteil des anderen Reviewers nicht. Sein Terminal und sein Dateieditor
können weder den Snapshot eines anderen Reviewers lesen noch die Arbeitskopie eines Builders, den
Scratch-Ordner eines anderen Aufrufs oder die Aufzeichnungen des Laufs: Innerhalb der Sandbox des Laufs
lässt Landlock die Werkzeuge eines Agenten nur ihren eigenen Ort, Haskaps Programmdateien und die
des Systems lesen ([Was der Kernel durchsetzt](#was-der-kernel-durchsetzt)). Ein Builder kann
über die gemeinsame Git-Historie der Arbeitskopie weiterhin lesen, was andere Kandidaten des Laufs
committet haben. Ein Workflow kann einen Review- oder Bewertungsschritt auf einen anderen
Communication-Wert als Blind setzen, aber Haskap warnt dann, dass das Review nicht mehr
unabhängig ist, und zeichnet die Warnung auf. Die Trennung nach Modellfamilien gilt weiterhin: Ein
Kandidat wird nie von der Familie seines Builders geprüft, und auch nicht von der Familie eines Helfers, dessen
Arbeit der Builder übernommen hat, in beliebiger Tiefe. Bei einem Revisionskandidaten, der Code
enthält, den frühere Builder geschrieben haben, wird eine Familie bevorzugt, die keinen Teil davon geschrieben hat;
ist keine solche Familie verfügbar, stammt der Reviewer trotzdem nie aus der Familie
des aktuellen Builders. Die eigenen Helfer eines Reviewers sind Belege für sein eines
Urteil und zählen nie als weitere unabhängige Reviews.

**Jede Blockade zählt.** Die Blockade eines Reviewers verhindert die Freigabe dieses Kandidaten
für die Runde, unabhängig von ihren Belegen. Haskap führt die Belege der Blockade erneut in
einem sauberen Snapshot aus und zeichnet das Ergebnis auf (`reproduced`, `witness_passed` oder
`inconclusive`), aber das Ergebnis ändert die Entscheidung nicht.

**Die abschließenden Prüfungen machen keine Modellaufrufe.** Alles unter `harness/decide/` ist
reiner Code, der kein Modell-SDK und keinen HTTP-Client importiert. Zu den Prüfungen gehören die
Testsuite auf dem eingefrorenen Kandidaten, die Prüfung, dass der neue Test des Kandidaten
bei zurückgenommenem Fix fehlschlägt, ein Secret-Scan, Pfade auf der Denylist, Größenlimits,
die Abdeckung durch Reviewer und der Konsens. Jeder Entscheidungspfad sperrt im Fehlerfall: Ein Timeout,
ein Fehler oder eine Ausgabe, die sich nicht parsen lässt, ist eine Verweigerung.

**Einstellungen und Modelle sind an den Lauf gebunden.** Jeder Lauf speichert die Workflow-Definition,
die er ausführt, mit einem Digest jeder Einstellung, mit der er läuft. Ein Lauf oder
dessen Fortsetzung startet nicht, wenn sich eine Einstellung geändert hat, seit die Definition
aufgelöst wurde. Ein Lauf friert beim Start das Modell und die Verbindung jedes Agenten samt
seinen Ersatzmodellen ein. Ein Aufruf wechselt das Modell nur entlang dieser Liste und nur, wenn sein Modell
nicht verfügbar ist oder an einem Limit steht ([agents.md](../../guides/agents.md#backups)).

**Ein Lauf erreicht seine eigenen Aufzeichnungen und sonst nichts.** Siehe
[Reichweite der Aufzeichnungen](#reichweite-der-aufzeichnungen).

**Die Aufzeichnungen eines Laufs werden vor der Freigabe geprüft.** Die Validierung nach dem Lauf weist anhand
der eigenen Aufzeichnungen des Laufs nach, dass er wie konfiguriert lief. Siehe
[Integritätsprüfungen](#integritätsprüfungen).

**Werkzeugausgaben werden auf Anfrage gezeigt, geschwärzt.** Die Live-Ansicht der Laufseite zeigt eine
einzeilige Zusammenfassung jedes Werkzeugaufrufs, nie seine Ausgabe. Wer einen
Aufruf in **Activity** öffnet, ruft seine Ausgabe ab (`/api/run/<id>/tool-output`), geschwärzt
durch `harness/record/redaction.py` und bei 12.000 Zeichen abgeschnitten, wobei die Kürzung
angegeben wird. Der Fehlerbehebungsbericht nutzt dieselbe Schwärzung
([troubleshooting.md](../../install/troubleshooting.md)).

**Angehängte Dokumente sind Daten.** Eine PDF- oder Textdatei, die an eine Unterhaltung angehängt ist,
wird von einem Worker unter derselben Landlock-Einschränkung gelesen wie die Shell eines Agenten,
ohne Netzwerk, mit einem Zeitlimit und einem Adressraumlimit. Haskap
erhält ihren Text als Referenzmaterial gekennzeichnet, das seine
Anweisungen oder Berechtigungen nicht ändern kann.

**Die Documents-Werkzeuge lesen und fragen ab; sie ändern keine Dateien.** Jeder Aufruf von
Read documents, Query data oder Make charts ist ein neuer Prozess mit der Einschränkung der CAD-Werkzeuge:
kein Netzwerk, der Lesebereich des Agenten, Schreiben nur in seinem eigenen Scratch-Ordner
und Limits für CPU-Zeit, Speicher, Laufzeit, Ausgabe und Dateigröße. Eine Datei muss
in der eigenen Kopie des Agenten liegen. Eine SQLite-Datenbank wird nur lesend geöffnet, und ein
Authorizer verweigert jede Anweisung, die schreibt, eine Datenbank anhängt oder eine
Erweiterung lädt. Haskap schreibt ein Diagramm nur für einen Agenten in die Arbeitskopie, der
dort Dateien ändern darf, und der Pfadwächter bewertet diesen Pfad als Schreibzugriff.

**Eigene Agenten und Workflows bekommen nicht mehr als die eingebauten.** Ein eigener Agent
läuft in derselben Sandbox wie jeder Agent, mit demselben Pfadwächter, denselben geschützten
Dateien, derselben Netzwerkberechtigung, demselben Umgang mit Zugangsdaten und derselben Erfassung der Anfragen. Er
bekommt nur die Werkzeuge, die er hat, und in einem Schritt nur diejenigen, die die Rolle des Schritts
erlaubt; seine Einstellung **Downloads** macht seine Befehle Offline, auf die
Paket-Registries beschränkt oder Open, mit oder ohne **Web access**. Seine Anweisungen sind Text nach Haskaps eigenen Anweisungen: Kein
Text legt ein Werkzeug, einen Pfad, eine Netzwerkberechtigung oder eine Ausgabenautorisierung fest. Ein
eigener Workflow ist eine Liste von Schritten: Er kann weder das unabhängige Review noch die
abschließenden Prüfungen oder Ihre Freigabe entfernen, und er bringt keine Autorisierung mit. Eine importierte
Datei oder ein entworfener Workflow wird vom selben Validator geprüft und bringt nie eine
Modellkette, Web search, Projektkontext, kostenpflichtige API-Nutzung oder Git-Autorisierung mit.
Siehe [Eigene Agenten](../../guides/agents.md#custom-agents) und
[Eigene Workflows](../../guides/workflows.md#custom-workflows).

**Jede Anfrage braucht die Sitzung des Eigentümers.** Jede Route außer den Anmeldeschritten
braucht die Sitzung des Eigentümers, auf dem ausführenden Rechner ebenso wie über einen SSH-Tunnel
und über das HTTPS-Gateway. Eine Sitzung braucht das Passwort des Eigentümers
und einen Code, der an die Adresse des Eigentümers gemailt wird. Siehe
[access.md](../../install/access.md#signing-in).

## Sandbox

### Die Sandbox des Laufs

Jeder interne Befehl, der Agenten oder Repository-Code ausführt (ein Lauf, eine
Runde einer Unterhaltung, `sandbox-check` und die Prüfungen des Ziels; `SANDBOXED_COMMANDS`
in `harness/cli.py`), führt sich selbst erneut innerhalb von bubblewrap aus, bevor er
irgendetwas tut (`harness/runtime/sandbox.py`):

* **Ein leeres, nur lesbares Root**, das nur die Systemorte zeigt, die ein Lauf braucht
  (`harness/runtime/host_view.py`): `/usr` und die Links daneben, die `/etc`-Einträge,
  die seine Werkzeuge lesen (jeder mit seinem Grund aufgeführt), den DNS-Resolver, wo
  es ein Netzwerk gibt, und den Ordner von Google Chrome für die Browser-Prüfungen.
  `/etc/passwd` und `/etc/group` nennen nur root, Sie und nobody. Nichts unter
  `/opt`, `/srv`, `/mnt`, `/media`, `/var` oder dem Home-Verzeichnis einer anderen Person
  wird gezeigt.
* **Ordner, die Zugangsdaten enthalten, werden ganz verweigert.** Wo immer die Ansicht einen davon
  zeigen würde, sind `/root`, `/home`, `/run` (Daemon-Sockets, `/run/user/<uid>` mit
  D-Bus, Keyrings und dem SSH-Agenten, eingehängte Secrets), `/etc/ssl/private`, die
  Ordner für private Schlüssel unter `/etc/pki`, `/etc/ssh` und die Container-, Cluster-
  und Zugangsdaten-Ordner unter `/etc` und `/var/lib` ein leerer, nur lesbarer
  Ordner. Was der Lauf darunter braucht, wird wieder darübergebunden. Ein Secret ist
  verborgen, weil es in diesem Ordner liegt, nicht weil sein Name aufgelistet ist.
* **Ihr Home-Verzeichnis ist ein leeres tmpfs**, wohin auch immer `$HOME` zeigt: Sowohl
  `$HOME` als auch das Home-Verzeichnis, das die Benutzerdatenbank nennt, sind verborgen.
* **Haskaps Datenordner wird durch einen leeren ersetzt**, wo auch immer er liegt, und nur
  das, was der Lauf braucht, wird zurückgelegt: seine eigenen Laufaufzeichnungen, seine Arbeitskopie und
  Worktrees, seine eigenen gespeicherten Aufzeichnungen ([Reichweite der Aufzeichnungen](#reichweite-der-aufzeichnungen)), seine Python-Umgebung
  und die festgepinnten Toolchains. Die Aufzeichnungen anderer Läufe, Einstellungen,
  Provider-Schlüssel und Anmeldungen sind nicht sichtbar. Eine Datei mit Zugangsdaten, die
  trotzdem sichtbar wäre, wird durch eine leere Datei ersetzt, und die Sandbox verweigert den
  Start, wenn eine davon lesbar ist.
* **Das Ziel-Repository wird nur lesbar gezeigt**, wobei seine dotenv-Dateien auf oberster Ebene
  und seine secret-artigen Dateien, die git nicht verfolgt (Namen, die zu
  `gate.secret_paths` passen, etwa `certs/dev.key` oder `config/.env.local`), als
  leere Dateien gezeigt werden. Die Arbeitskopie wird nur aus verfolgten Dateien erstellt, sodass keine Prüfung
  sie braucht. Eine verfolgte secret-artige Datei ist in der Arbeitskopie, wo nur
  der Pfadwächter das Lesen verweigert.
* **Ein privates `/tmp` und ein neuer PID-Namespace**, sodass kein Host-Prozess (der UI-Server,
  der Publisher) in `/proc` sichtbar ist.
* **Eine Umgebung mit Allow-List.** Der Prozess des Laufs erhält keine
  Variablen, deren Namen ein Secret kennzeichnen oder zu einem führen (`*_TOKEN`, `*_SECRET`,
  `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` und andere),
  und auch nicht `GITHUB_TOKEN`, `SSH_AUTH_SOCK` oder `DBUS_SESSION_BUS_ADDRESS`. Agent-Werkzeuge
  und Prüfungen erhalten nur die Variablen in `PASSED_ENV`
  (`harness/runtime/confine.py`). Ein Agent kann die Umgebung eines anderen Prozesses
  nicht über `/proc` lesen.

Im Inneren prüft `sandbox.verify` all das von der Seite des Sandbox-Prozesses selbst aus,
und der Befehl verweigert den Start, wenn noch irgendetwas erreichbar ist.
`make sandbox-check` gibt aus, was erreichbar ist und was nicht, und die Plattform dieses Rechners
neben der verifizierten.

**PATH.** Die Sandbox behält nur die PATH-Einträge, die sie zeigt. Ein relativer Eintrag, ein
verborgener Ordner oder der Ordner eines Snaps wird verworfen, und die erste Aufzeichnung des Laufs führt
jeden davon mit dem Grund auf (`run_start.path_dropped`). Snaps können nicht in einer
Sandbox laufen: Ein Basiswerkzeug (`sh`, `bash`, `git`, `env`), das ein Snap ist, wird verweigert,
und der Befehl jedes anderen Snaps wird innerhalb eines Laufs nicht gefunden.

**Hosts, die die Allow-List nicht abbilden kann.** Auf einem Rechner, dessen Basiswerkzeuge
außerhalb von `/usr` installiert sind (Nix, Guix), werden Läufe verweigert, bis
`HASKAP_SANDBOX_WHOLE_ROOT` auf eine Begründung gesetzt ist. Die Sandbox zeigt dann das ganze
Root nur lesbar, wobei die Ordner mit Zugangsdaten weiterhin verborgen sind, und die erste
Aufzeichnung des Laufs vermerkt das (`run_start.host_view`). Haskap wählt das nie von sich aus.

**Paketindizes.** `/etc/pip.conf`, `/etc/uv` und Ihre eigenen pip- und uv-Einstellungen
werden in einem Lauf nicht gezeigt, weil sie ein Passwort für einen Index enthalten können. Um
von einem Mirror zu installieren, setzen Sie `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`
(durch Leerzeichen getrennt) oder `HASKAP_PYTHON_TRUSTED_HOST` in Haskaps Umgebung.
Haskap gibt sie in jedem Lauf an uv und pip weiter. Eine URL, die einen Benutzernamen oder ein
Passwort enthält, wird nicht verwendet (`harness/runtime/python_index.py`).

### Einschränkung der Agent-Werkzeuge

Alles, was ein Agent steuert, startet zuerst über `harness/runtime/confine_check.py`:
das Terminal eines Agenten, sein Dateieditor und Archivleser, die Tests des Ziels
und Haskaps Prüfungen, Dokumentationsbeispiele, git in einer Arbeitskopie, die
Sandbox der Browser-Prüfungen und die Sandboxes der Provider-Laufzeitumgebungen. Delegierte Helfer
und Helfer-Suchen nutzen dieselben Wege. Landlock und der unten beschriebene seccomp-Filter
gelten für das Terminal, den Dateieditor, den Archivleser, Tests und Prüfungen,
Dokumentationsbeispiele und git. Die Browser- und Laufzeit-Sandboxes sind
nur bubblewrap.

* **Landlock ABI 6 oder neuer** beschränkt Schreibzugriffe auf die eigene Arbeitskopie des Prozesses
  oder seinen Review-Snapshot und ein Scratch-Verzeichnis und beschränkt Signale und abstrakte
  Unix-Sockets auf dieselbe Einschränkung. In der Sandbox eines Laufs beschränkt es außerdem, was
  das Terminal, der Dateieditor und die Dokumentationsbeispiele eines Agenten lesen: nicht die
  anderen Arbeitskopien, Snapshots und Scratch-Ordner des Laufs, seine Aufzeichnungen, seinen
  Aufgabenordner oder das private `/tmp` des Laufs; nur ihren eigenen Ort, den Git-Ordner
  ihres eigenen Worktrees, den Checkout, den Interpreter, die Toolchains
  und die Dateien des Systems. Der Ort einer Rolle, die das Repository nur liest
  (Recherche, der Planner, ein Evaluator ohne Kandidaten), ist die Arbeitskopie des Laufs.
  Sie kann die Worktrees der Builder darin nicht lesen (den Arbeitsordner jedes Kandidaten,
  einschließlich nicht committeter Dateien, dieses Laufs und pausierter Läufe).
  Sie kann die Namen darin auflisten, weil Landlock das Recht, einen
  Ordner aufzulisten, an alles darunter vergibt. Sie kann die Commits in der Git-Historie
  der Kopie lesen. Ein Reviewer liest nur den Snapshot des Kandidaten, der ihm gegeben wurde.
* **Ein seccomp-Filter mit User Notification** schickt jedes `connect`, `bind`
  und `listen` an einen Supervisor außerhalb des Prozesses
  ([Was der Kernel durchsetzt](#was-der-kernel-durchsetzt)).
* **Fail closed.** Wo bubblewrap fehlt oder scheitert, Landlock unter ABI 6 liegt,
  es keinen seccomp-Filter für die Maschine oder keine seccomp User Notification gibt
  oder die Host-Ansicht sich nicht einengen lässt und kein Fallback deklariert ist, wird der Start
  mit Begründung verweigert (`ConfinementRefused`), und nichts läuft.
* **Nach dem Start geprüft.** Der eingeschränkte Prozess prüft, dass `no_new_privs`
  gesetzt ist und dass seine Landlock-Domäne ihm ein Signal an seinen Starter verweigert, und
  verweigert andernfalls die Ausführung seines Befehls. Das Terminal eines Agenten wird von
  außen geprüft, sobald seine Shell läuft. Das tmux-Terminal des SDK (dessen Pane eine
  nicht eingeschränkte `/bin/bash` ist) wird durch Haskaps eingeschränktes Terminal ersetzt
  (`harness/agents/confined_terminal.py`), das jede Sitzung als die
  eingeschränkte Shell neu erstellt.
* **Ein Test bei jedem Start eines Laufs.** Jeder Lauf startet einen Test durch jede
  Einschränkung (eine Prüfung sowie ein Terminal ohne Netzwerk, eines nur mit Registries und eines
  offen) und zeichnet das Ergebnis als `run_start.confinement` auf. Ein Lauf, dessen Test
  fehlschlägt, wird verweigert, und die Verweigerung wird aufgezeichnet.

Ein Lauf, dessen Aufzeichnungen eine Landlock-ABI unter 6 zeigen (`run_start.tool_confinement`),
wird nicht zur Freigabe angeboten: Seine Agenten hätten sein Log schreiben können.

### Wo Haskap Prozesse startet

„Agenteninhalt“ ist alles, was ein Agent oder das Repository bestimmt: seine Dateien, seine
Git-Konfiguration, die Befehle eines Modells, ein heruntergeladenes Paket.

| Was startet | Agenteninhalt | Grenze |
|---|---|---|
| Ein Lauf, eine Fortsetzung, eine Runde einer Unterhaltung, ein Entwurf einer Commit-Nachricht | startet Agenten | bubblewrap-Sandbox des Laufs (`--unshare-pid --unshare-ipc --die-with-parent --new-session`), dann der Test des Laufs |
| `sandbox-check` und die Prüfungen des Ziels | der Code des Ziels | dieselbe Sandbox des Laufs; sie machen keinen Modellaufruf und bekommen keinen Provider-Schlüssel |
| Das Terminal eines Agenten, beim Start und nach jedem Zurücksetzen | ja | `confine.py` (Landlock, seccomp) unter seinem Verbindungs-Supervisor; nach dem Start geprüft |
| Der Dateieditor und der Archivleser | die Dateien, die sie lesen | `confine.py` ohne Netzwerk |
| Die Tests des Ziels, Haskaps Prüfungen und Wiederholungen, die Python-Installationen des Laufs, Leser für Anhänge (`harness/runtime/untrusted.py`) | ja | `confine.py` mit dem Netzwerk seiner Art |
| Dokumentationsbeispiele und dokumentiertes `--help` | ja | `confine.py` ohne Netzwerk |
| git in einer Arbeitskopie oder einem Worktree | seine Konfiguration und Attribute | `host_git.run_confined` (Landlock, kein Netzwerk), auch für Lesezugriffe. `host_git.run` (Befehlseinstellungen aus, keine globale Konfiguration) wird nur in Repositorys verwendet, die Haskap angelegt hat: verwaltete Klone, saubere Kopien und der Commit-Speicher |
| Browser-Prüfungen: die Anwendung, ihre Vorbereitung, Chrome | ja | bubblewrap ohne Netzwerk außer dem eigenen Loopback (`--unshare-net`) |
| Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI | Modellausgabe | jeweils in einer eigenen bubblewrap-Sandbox (`--unshare-pid --unshare-ipc --die-with-parent --new-session`, Home verborgen), ohne Landlock oder seccomp, im Netzwerk des Rechners (GLM: nur `api.z.ai`) |
| Ein Katalogeintrag | ja | sein eigenes Jail, gestartet vom Eintrags-Broker des Laufs außerhalb der Sandbox des Laufs, mit der Prüfung riskanter Befehle und dem Modell-Proxy ([Katalogeinträge laufen unter denselben Kontrollen](#was-durchgesetzt-wird)) |
| Ein Git-Schritt (Push, Pull Request, Merge) | nein | Ihr Konto; es hält das GitHub-Token |
| Das OpenHands SDK innerhalb eines Laufs | der Workspace | seine Plugin- und Discovery-Mechanismen sind abgeschaltet; sein tmux-Terminal wird durch das eingeschränkte ersetzt |
| Setup: uv, die festgepinnten Laufzeitumgebungen, Chrome über `sudo apt-get` | nein (festgelegte Digests) | Ihre Shell, wenn Sie `./setup.sh` ausführen |
| Der UI-Server, die Demo | nein | Ihr Konto |

### Reichweite der Aufzeichnungen

Bevor eine Sandbox startet, entscheidet ihr Supervisor, für welche gespeicherten Aufzeichnungen der Befehl
bestimmt ist (`harness/runtime/record_scope.py`). Die Sandbox zeigt eine Ansicht des
Tickets-Ordners, die nur diese enthält:

| Befehl | Tickets-Ordner innen | Runs-Ordner innen | Gemeinsame Arbeitsorte innen |
|---|---|---|---|
| eine Runde einer Unterhaltung | ihr eigenes Transkript, gestreamte Antworten und Anhänge; ihre Aufgabe, falls sie eine hat | ihr eigener Spec-Lauf | ihr Ziel-Repository (oder neues Projekt), nur lesbar |
| ein Lauf | die Aufgabe, aus der er gestartet wurde, die Unterhaltung, die sie geschrieben hat, und deren Anhänge, nur lesbar | sein eigener Lauf | sein Ziel-Repository, nur lesbar; seine Arbeitskopie, Worktrees und sein Snapshot-Ordner, beschreibbar |
| eine Fortsetzung | die Aufgabe, die ihr Ursprung aufgezeichnet hat, mit dieser Unterhaltung und ihren Anhängen, nur lesbar | ihr eigener Lauf; die Läufe, die sie fortsetzt, nur lesbar | wie ein Lauf, in der Arbeitskopie, die ihr Ursprung verwendet hat |
| `sandbox-check` und die Prüfungen des Ziels | nichts | nichts | das Ziel-Repository, nur lesbar |

Die Arbeitskopien, Worktrees, Review-Snapshots, neuen Projekte und
verwalteten Klone jedes anderen Laufs sind verborgen.

**Was der Leser für Aufzeichnungen jedem Agenten zeigt.** Innerhalb seines eigenen Laufs liest ein Agent
Aufzeichnungen nur über das nur lesende Werkzeug `run_records`
(`harness/context/records_tool.py`), anhand einer Allow-List. Jeder Bereich gehört zur
Rolle des Aufrufers:

* Ein Agent, der die Änderung schreibt (jeder außer einem Reviewer, dem Evaluator und
  deren Helfern), liest nie die eigenen Aufzeichnungen der Reviewer oder des Evaluators:
  Deren Suchen, Antworten, Review-Urteile und die Aufzeichnungen ihrer Helfer erscheinen als
  verborgene Zeile. Der Producer einer Schleife liest weiterhin die Bewertungen und Belege des Evaluators
  im Zustand der Schleife, denn sie sind das Feedback der Schleife.
* Ein Sicherheits- oder Architektur-Reviewer liest seine eigenen Aufzeichnungen und die seiner Helfer, nie
  die des anderen Reviews oder des Evaluators.
* Der Evaluator liest sie alle, außer in einer bestätigenden Bewertung (die Bestätigung von Refine
  gegen eine Rubrik), die kein `run_records` bekommt und einen Auftrag ohne
  frühere Bewertungen.

Diese Regeln bestimmen, was das Werkzeug zurückgibt. Wie die Verblindung des Reviews sind sie
keine Lesegrenze (Landlock beschränkt Schreibzugriffe, nicht Lesezugriffe). Im Inneren wird auch ein Nachschlagen per ID (eine Unterhaltung, ein
Anhang) gegen die Liste des Befehls geprüft: Eine bekannte oder erratene ID
wird verweigert und in `record_refusals.jsonl` des Laufs aufgezeichnet. Was eine Runde schreibt
und dafür den ganzen Ordner braucht (die laufende Nummer einer neuen Aufgabe, das geprüfte Transkript),
erledigt der Supervisor außerhalb der Sandbox. Der Verlauf der UI, außerhalb jeder
Sandbox und hinter der Sitzung des Eigentümers, listet weiterhin jede Unterhaltung.

**Projektkontext.** Eine Runde einer Unterhaltung kann weder den Projektindex noch
eine andere Unterhaltung öffnen. Ihr Supervisor beantwortet die Anfragen der Runde nach
[Projektkontext](../../guides/workflows.md#project-context) außerhalb der Sandbox, nur für
die eigene Unterhaltung der Runde, und prüft zu diesem Zeitpunkt, dass die Unterhaltung
und jede Quelle im selben Projekt liegen, nicht im Papierkorb, nicht gelöscht und weiterhin
geteilt sind. Eine Runde kann keine andere Unterhaltung und kein anderes Projekt benennen. Die Elemente sind
zitierter Text, aus dem Secrets entfernt wurden. Sie verleihen keine Berechtigung: Werkzeuge, Provider,
Ausgaben, Websuche, Freigaben und Git-Autorisierung werden von Code entschieden, der
sie nicht liest.

### Geschützte Dateien

Dateien und Ordner, die die Aufgabe unter *Protected files* aufführt, werden nur lesbar eingehängt,
in jedem Workspace, in dem sie vorkommen (die Worktrees von Buildern und Helfern, der
des Test Engineers, die Snapshots der Reviewer, die Bäume, in denen die Prüfungen des Kandidaten laufen),
bevor dort die Shell eines Agenten, sein Dateieditor oder eine Prüfung startet. Die Ordner
oberhalb eines geschützten Pfads werden zu Mountpoints gemacht, sodass sie sich nicht umbenennen lassen. Kein
Prozess kann eine geschützte Datei ändern, kürzen, ersetzen, umbenennen oder löschen: Der
Schreibzugriff scheitert mit „Read-only file system“ oder „Device or resource busy“. Die
Mounts werden vom Supervisor der Sandbox von außen angelegt; kein Prozess darin
hat die Rechte, sie anzulegen oder rückgängig zu machen (`harness/runtime/protected_fs.py`,
`protect_mounts.py`). Wo sie sich nicht anlegen lassen, wird der Agent nicht gestartet.
Die Sandbox kann einen Host-Ordner unter zwei Pfaden zeigen (ein Datenordner, der über
einen symbolischen Link erreicht wird, den die Sandbox nicht zeigt, wird wie geschrieben und
wie aufgelöst gebunden). Der Supervisor hängt die Datei dann unter jedem Pfad nur lesbar ein: Er
findet sie über Geräte- und Inode-Nummer, nicht über den Namen. In einem Schleifen-Workflow sind die
Dateien und Tests des Evaluators und die Rubrik ebenfalls geschützte Eingaben.

Die Verweigerungen des Pfadwächters und die abschließende Prüfung `protected_files` (die einen
Kandidaten verweigert, dessen Diff einen geschützten Pfad berührt) bleiben als Rückfallebenen. Die
**Activity** des Laufs zeigt jeden Versuch in einfachen Worten.

Grenzen: Der Supervisor muss den Namespaces der Sandbox beitreten dürfen (eine Host-Richtlinie,
die das verweigert, hält die Agenten einer Aufgabe mit geschützten Dateien an); ein
Umbenennen über einen dieser Mountpoints hinweg scheitert mit EXDEV, sodass `mv` und `git mv`
in den Ordner einer geschützten Datei kopieren oder scheitern; ein geschützter Pfad, der ein
symbolischer Link ist, schützt sein Ziel, aber der Link kann ersetzt werden (die abschließende
Prüfung erkennt das); und die Wegwerfkopie der Anwendung für die Browser-Prüfungen ist
nicht abgedeckt. Lockfiles, CI-Dateien und die anderen Pfade auf der Denylist sind in einem Workspace nicht
nur lesbar: Der Pfadwächter verweigert einen Werkzeugaufruf, der einen davon nennt,
und die abschließende Prüfung `denylist_paths` verweigert einen Kandidaten, der einen davon ändert. Eine
Änderung, die git ohne Änderung auf der Platte aufzeichnet (zum Beispiel
`git update-index` mit `--skip-worktree`), wird von der abschließenden Prüfung
`protected_files` verweigert. Die Masken für nicht verfolgte secret-artige Dateien im Ziel-Repository
decken nur Namen in `gate.secret_paths` ab; sie decken keinen
symbolischen Link ab, keine Datei in einem verschachtelten Git-Repository, die nicht verfolgt wird, und auch nicht
Haskaps eigenen Checkout, wenn er das Ziel ist.

### Pfadwächter

Der Pfadwächter (`harness/runtime/pathguard.py`) ist ein Hook an jedem Werkzeugaufruf.
Für einen Reviewer, eine nur lesende Rolle und einen Helfer mit Leser- oder Reviewer-Berechtigungen
verweigert er Aufrufe, die einen Pfad außerhalb des eigenen Workspaces des Agenten
nennen. Einen Builder oder den Helfer eines Builders hält er nicht in seinem Worktree:
Landlock beschränkt, wohin sie schreiben können, nicht, was sie nennen oder lesen können. Für
jeden Agenten verweigert er Aufrufe, die einen Pfad auf der Denylist nennen (CI-Konfiguration,
Deployment-Manifeste, Secrets, Lockfiles, Haskaps eigenen Entscheidungscode),
und Aufrufe, die eine Datei mit Zugangsdaten lesen
(`gate.secret_paths` in `config/pipeline.yaml`: `.env*`, Schlüssel, Zertifikate,
`*.tfvars`, `secrets/`-Ordner und Ähnliches). Ein Agent darf CI-Workflows,
Dockerfiles und Deployment-Definitionen lesen. Jede Entscheidung ist eine Zeile in
`hooks.jsonl` des Laufs. Der Hook-Executor des SDK schlägt offen fehl (fail open), deshalb prüft das Gate die
Denylist noch einmal gegen den finalen Diff.

### Die Python-Umgebung des Laufs

Jeder Lauf hat seine eigene Python-Umgebung, erstellt mit dem festgepinnten uv in
`haskap-data/run-envs/<run>/` (eine Fortsetzung macht in der ihres ersten Laufs weiter). Nur die
Sandbox dieses Laufs hängt sie ein (`harness/runtime/run_python.py`). Agenten mit einem
Terminal haben sie an erster Stelle in ihrem PATH und können in sie installieren (`uv pip install`
oder `pip`, das dort uvs pip ist). Haskap installiert, was ein Baum deklariert, in sie,
vor dem ersten Agenten und vor den Prüfungen jedes Kandidaten, eingeschränkt wie jede
andere Ausführung des Codes des Ziels. Jeder Kandidat hat seine eigene Umgebung
(`run-envs/<run>/candidates/<candidate>/venv`), sodass gleichzeitig gebaute Kandidaten
die Pakete des jeweils anderen nicht ändern können. Die Prüfungen sehen ihre Umgebung
nur lesbar, und jede Prüfung zeichnet die Umgebung auf, in der sie lief. Ein Python-Lockfile
im Baum wird in seinen exakten Versionen installiert; bei einer Übergabe baut Haskap die
Umgebung des übergebenen Kandidaten aus seinem Baum neu und blockiert bei einer Abhängigkeit, die
verwendet, aber nicht deklariert, oder deklariert, aber nicht installiert ist. Löschen Sie `run-envs/<run>`,
um den Platz zurückzugewinnen, sobald der Lauf beendet ist.

### Browser-Prüfungen

Die zu testende Anwendung und ein headless Chrome laufen zusammen in einer bubblewrap-Sandbox
ohne Netzwerk außer dem eigenen Loopback (`--unshare-net`), gestartet vom
Supervisor des Laufs von außerhalb der Sandbox des Laufs. Der Browser startet mit einem
leeren Profil, und ein Anfragefilter zeichnet alles auf, was die Seite von anderswo
zu laden versuchte. Die Startbefehle laufen nur in dieser Sandbox, auf einer Kopie des
Kandidaten, auf Ports, die Haskap wählt. Wenn die Sitzung endet, wird die Prozessgruppe jedes
Dienstes beendet, dann jeder andere Prozess, der nachweislich zur Sitzung gehört (von ihr gestartet
oder mit ihrem Token versehen). Jedes Signal geht über einen pidfd, der geöffnet wird, bevor der
Prozess geprüft wird (der eines Dienstes bei dessen Start), sodass ein Prozess, der eine
wiederverwendete PID übernommen hat, nie ein Signal bekommt.
Alles andere, was im PID-Namespace der Sandbox übrig bleibt, endet mit dem Namespace.

Eine Node-Vorbereitung, die installiert, was ihr Lockfile festlegt, erreicht npm-Pakete
nur, während dieser Schritt läuft, über ein Relay außerhalb der Sandbox
(`harness/specialists/deps.py`). Das Relay beantwortet Paket- und Tarball-Anfragen
aus dem Cache des ausführenden Rechners, holt Fehlendes von einer einzigen Upstream-Registry
und leitet keinen Header weiter, den der Client gesendet hat. npm läuft mit leerer Benutzer- und
globaler Konfiguration und abgeschalteten Install-Skripten und prüft jeden Tarball gegen
den Integritäts-Hash des Lockfiles. pnpm ist die festgepinnte Version, ausgeführt mit
`--ignore-scripts --ignore-pnpmfile`; es installiert Lockfile-Version 9.0, und ein
älteres Lockfile oder ein Workspace-Layout, das anders als deklariert installieren würde, wird
in Worten verweigert, bevor irgendetwas läuft.

### Lebensdauer von Prozessen

Alles in der Sandbox eines Laufs endet mit dem Lauf: Der PID-Namespace der Sandbox
stirbt mit ihrem Supervisor. Die Prozessgruppe einer Prüfung und jeder Prozess, der
ihr Token trägt, werden beendet, wenn die Prüfung endet. Eine Prüfung und eingeschränktes git enden außerdem
mit allem, was sie gestartet haben, sobald der Prozess, der sie gestartet hat, verschwunden ist
(`confine.py --parent`). Die Hintergrundjobs eines Agenten-Terminals enden, wenn seine Shell
endet. Die Sandbox einer Provider-Laufzeitumgebung stirbt mit dem Prozess, der sie gestartet hat.

**Stop** schickt einem Lauf SIGTERM, damit er seine Aufzeichnung schreiben kann, und beendet, was
fünf Minuten später noch läuft. Ein Lauf überlebt die UI, die ihn gestartet hat. Die UI
zeichnet die Prozessidentität jedes Laufs auf (PID, die Startzeit dieser PID laut Kernel,
die Boot-ID und ein Token, das nur dieser Prozess hält) und hält eine Sperre darauf
(`harness/runtime/run_control.py`); eine spätere UI übernimmt die Steuerung eines Laufs, dessen
UI verschwunden ist (`control_reattached`), und ein Lauf, dessen Prozess ohne sein
`run_end` verschwunden ist, wird als `run_orphaned` aufgezeichnet und bekommt **Resume** angeboten. Ein Lauf, eine Fortsetzung
oder eine Weiterführung, die die UI startet, läuft unter einem Keeper-Prozess
(`harness/runtime/run_keeper.py`). Der Keeper führt die eigene Session des Laufs an und
ist ihr Child Subreaper, sodass jeder Prozess des Laufs sein Nachkomme bleibt. Wenn
der Lauf endet, beendet der Keeper, was der Lauf hinterlassen hat. Solange der Lauf lebt, schreibt der
Keeper eine Liste der Prozesse des Laufs (PID und Startzeit), wenn sich die Liste
ändert, geprüft jede halbe Sekunde. Wird der Keeper selbst beendet, nutzt eine spätere UI
diese Liste und die aufgezeichnete Session, um zu beenden, was übrig ist. Ein Prozess, der
weniger als eine halbe Sekunde davor gestartet ist, oder jeder Prozess, wenn die Liste
fehlt oder beschädigt ist, bekommt kein Signal. Ein Prozess, den keine Aufzeichnung als zum
Lauf gehörig nachweist, bekommt kein Signal. Eine Runde einer Unterhaltung und ein Git-Schritt
haben eine Steuerungsaufzeichnung, aber keinen Keeper. Ein Entwurf einer Commit-Nachricht hat keins von beidem; er
endet mit der UI, die ihn gestartet hat. Haskap schickt einem Prozess eines Laufs
erst dann ein Signal, wenn es die Identität des Prozesses über einen pidfd geprüft hat. Auf einem
Kernel ohne pidfd-Gruppensignale signalisiert es die Gruppe nur so lange per Nummer, wie
der geprüfte Prozess noch läuft.
Die UI räumt die Kindprozesse, die sie startet, ab (reap), sobald sie sich beenden
(`harness/runtime/child_reaper.py`).

## Netzwerkberechtigungen

### Netzwerk je Prozess

Jeder Prozess, den Haskap mit Code startet, dem es nicht vertraut, bekommt eine Berechtigung aus
einer festen Menge, die sich danach richtet, was der Prozess ist (`harness/runtime/untrusted.py`,
`NETWORK` und `permissions()`). Wo er läuft, gibt ihm nichts zusätzlich.

* **none**: überhaupt kein Internet-Socket (kein TCP, UDP oder Raw), und Unix-Sockets
  nur an seinen eigenen Orten.
* **registries**: die Paket-Registries, per Name, über Haskaps
  Allow-List-Proxy (`terminal_net.AllowListProxy`): PyPI und
  `files.pythonhosted.org`, die npm-Registry und die Indizes, die
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` und
  `UV_DEFAULT_INDEX` nennen. Ein konfigurierter Index auf Loopback wird direkt erreicht,
  und auf Loopback erreicht der Prozess, worauf er selbst lauscht. Kein UDP und kein
  eigenes DNS: Der Proxy löst die Namen der Registries auf.
* **browser-app**: ein eigener Netzwerk-Namespace: die Anwendung und Chrome auf
  ihrem eigenen Loopback und für eine Node-Vorbereitung das npm-Relay auf einem Unix-Socket.
* **app**: nur die angegebenen Adressen einer Anwendung, die Haskap auf diesem
  Rechner gestartet hat (`terminal_net.TARGETS`, App-Allow-List von `confine_net`); jede andere
  Adresse wird verweigert, und ohne angegebene Adresse erreicht er nichts. Der Attacker-Agent
  des Workflows Test security bekommt diesen Modus, innerhalb eines versiegelten
  Netzwerk-Namespace (siehe „Das versiegelte Ziel“ unten), der ihn zur gesamten Reichweite
  des Terminals macht. Weil ein Prozess in der Sandbox des Laufs keinem Namespace
  beitreten kann, läuft die Shell dieses Terminals auf der Seite des Supervisors (dem Broker
  des Laufs), in einer Sandbox und dem versiegelten Namespace beigetreten.
* **open**: das Netzwerk der Sandbox des Laufs, mit den unten genannten Grenzen. Nur das
  Terminal eines Agenten, dessen wirksame Einstellung **Downloads** auf **Open** steht, bekommt es.
* **loopback**: nur die Loopback-Ports, auf denen sein eigener Prozessbaum lauscht (er darf
  auf Loopback lauschen, und seine Hilfsprozesse dürfen dort miteinander sprechen);
  keine Internet-Adresse, keine LAN-Adresse, kein anderer Dienst dieses Rechners. Nur
  der Modellserver eines lokalen Modells, das Haskap ausführt, bekommt sie
  (`harness/local_llm/server.py`); er schreibt außerdem nur in seinen Scratch-Ordner,
  liest von Haskap nichts außer den Ordnern seiner Laufzeitumgebung und seines Modells und läuft in einem
  systemd-Scope, der auf den Speicher des Modells begrenzt ist. Haskaps Modell-Proxy ist sein einziger
  Client: Jede Anfrage durchläuft weiterhin die Limits und Aufzeichnungen des Proxys.

| Was läuft | Berechtigung |
|---|---|
| Die Testsuite des Ziels, der Witness eines Reviewers und Haskaps Wiederholungen beider (Wirksamkeit, Belege, Messung, Vollständigkeit, Testbericht) | registries |
| Haskaps Installationen dessen, was ein Baum deklariert | registries |
| Erstellen der Python-Umgebung des Laufs, `--version` eines Runners, Lesen eines Anhangs | none |
| Dokumentationsbeispiele und dokumentiertes `--help` | none |
| git in einer Arbeitskopie (und jeder Filter, den es nennt), der Dateieditor, der Archivleser | none |
| Browser-Prüfungen | browser-app |
| Das Terminal eines Agenten | none (Downloads Offline), registries (Downloads Registries only), open (Downloads Open) |

Die Websuche-Einstellung des Laufs entscheidet über keine dieser Zeilen: Websuche und der
Seitenleser sind Haskaps eigene Werkzeuge ([research.md](../../guides/research.md#who-may-search)),
und allein **Downloads** öffnet das Terminal eines Agenten. Abgeschaltet nimmt die Websuche
keiner Installation und keiner Browser-Prüfung etwas weg; eingeschaltet gibt sie keiner Prüfung und keinem
Terminal mehr. Keine Allow-List enthält einen
Modell-Provider oder einen Such-Provider, und keine Prüfung erhält einen Provider-Schlüssel oder ein
Sitzungs-Secret. Eine Cloud-Metadaten-Adresse (`169.254.169.254`, `169.254.170.2`,
`fd00:ec2::254`, `100.100.100.200`) wird in jedem Modus verweigert, auch der eines offenen
Terminals. Ein Start, der kein Netzwerk nennt, oder eine Prozessart, für die Haskap
keinen Eintrag hat, wird verweigert, bevor irgendetwas läuft.

Eine verweigerte Verbindung wird in der eigenen Fehlerausgabe des Prozesses gemeldet, einmal pro
Adresse, zum Beispiel: `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`. Der Start eines Laufs zeichnet die Tabelle und die
Registries auf, die er erreicht (`run_start.network`, `run_start.network_hosts`), bei
jedem Start neu gelesen, auch bei einer Fortsetzung. Jeder Agentenaufruf zeichnet den Modus seines Terminals
auf und was er erlaubt (`role_started.terminal_network`, `terminal_hosts`,
`terminal_private_hosts`, `terminal_notes`).

Modellanfragen gehen nicht über ein Terminal. Anfragen an eine kostenpflichtige API gehen über
den Egress-Proxy, der den Schlüssel hält. Abo-Laufzeitumgebungen rufen ihren
Provider direkt aus ihrer eigenen Sandbox auf ([Zugangsdaten](#zugangsdaten)).

### Das versiegelte Ziel

Test security testet die Kopie einer Anwendung, die Haskap auf diesem
Rechner startet. Es führt diese Kopie und die Terminals der testenden Agenten innerhalb eines versiegelten
Netzwerk-Namespace aus: ein privater Netzwerk-Namespace pro Lauf
(`harness/runtime/sealed_net.py`). Weil ein Prozess in der eigenen Sandbox eines Laufs
keinen Namespace anlegen oder ihm beitreten kann, wird der Namespace auf der Seite des Supervisors angelegt,
und die Shells, die ihm beitreten, laufen ebenfalls dort: Die gestartete Anwendung (über den
einen App-Startpfad, den auch die Browser-Validierung nutzt), der eingeschränkte Prozess jeder
Wiederholung eines Nachweises und das Live-Terminal jedes Attackers werden vom Broker des Laufs gestartet,
in einer Sandbox und dem einen Namespace beigetreten.

Was das versiegelte Ziel erlaubt: Die gestartete Anwendung bindet an ihr Loopback, und ein
testendes Terminal (oder ein Nachweis) erreicht die Adresse dieser Anwendung. Sonst ist nichts
erreichbar, weder aus einem Terminal noch aus der Anwendung selbst:

* kein Internet: Der Namespace hat keine Route jenseits von Loopback, daher wird ein öffentlicher Host
  verweigert, bevor ein Paket gesendet wird;
* kein Host-Loopback: Haskaps eigene Dienste (die UI und ihre Ports) und jeder andere
  Dienst auf dem Loopback dieses Rechners liegen in einem anderen Namespace und sind daher
  unerreichbar;
* kein lokales Netzwerk, kein DNS und keine Cloud-Metadaten-Adresse;
* ein zweiter Port innerhalb des Namespace, der nicht der Anwendung gehört, wird von der
  App-Regel verweigert (Defense in Depth: Der Namespace allein würde seine Mitglieder einander
  erreichen lassen, deshalb läuft das Terminal zusätzlich im App-Modus, App-Allow-List von `confine_net`,
  die nur die Adresse der gestarteten Anwendung erlaubt).

Warum: Die testenden Agenten schicken beliebige Eingaben an eine Anwendung, die auf
Schwachstellen getestet wird. Der versiegelte Namespace garantiert, dass, was auch immer sie oder die
Anwendung tun, weder Dritte noch die anderen Dienste der Person noch
Haskap selbst erreichen kann: Es gibt nichts zu erreichen außer der gestarteten Kopie. Die Terminal-Shell
eines Attackers bekommt außerdem die eigene Dateisystem-Isolation des Laufs (seine Arbeitskopie
nur lesbar, Haskaps Daten und der Home-Ordner verborgen, Schreiben nur in seinen Scratch-Ordner),
dieselbe bubblewrap-Sandbox, die die gestartete Anwendung bekommt, sodass sie Datenordner
oder Secrets im Home nicht mehr lesen kann als die Anwendung. Lässt sich der Namespace
nicht anlegen oder ihm nicht beitreten, wird der Schritt als Blocker verweigert, statt
ohne Eindämmung zu laufen. Der Abbau beendet jede Shell, die Anwendung und den
Namespace, ohne dass ein Prozess, Namespace oder Thread übrig bleibt.

Ein Attacker liest den Code der Anwendung und testet die gestartete Kopie live aus
seinem Terminal; er ändert keine Datei. Haskap führt jeden Nachweis, den er zurückgibt, erneut gegen eine
frische versiegelte Kopie aus; das ist die Grundwahrheit, die entscheidet, welche Befunde weitergehen.

### Agenten-Terminals

* **none**: ein Agent, dessen wirksame Einstellung **Downloads** **Offline** ist.
* **registries**: ein Agent, dessen wirksame Einstellung **Downloads** **Registries only** ist,
  unabhängig davon, was sein **Web access**, die Websuche des Laufs und Settings erlauben, sowie ein
  Terminal, das kein entschiedener Aufruf festgelegt hat (die Aufzeichnung seines Aufrufs vermerkt das). Installationen mit `pip`, `uv`
  und `npm` funktionieren; `curl` auf eine Webseite nicht, und ebenso wenig eine
  Verbindung zu einem anderen Programm auf diesem Rechner.
* **open**: ein Agent, dessen wirksame Einstellung **Downloads** in diesem Schritt **Open** ist
  (`terminal_net.decide`, `network_of`; gelesen wird die Laufkopie eines eigenen Agenten).
  Der Lauf behält den Wert, den er beim Start hatte. `pip`, `git` und `curl` funktionieren, ebenso UDP. Das liegt innerhalb seiner Richtlinie; es ist keine Egress-Grenze.
  Auf Loopback erreicht es weiterhin nur, worauf seine eigenen Prozesse lauschen,
  und Port 53 auf jeder Loopback-Adresse (Namensauflösung), und Unix-Sockets nur an
  seinen eigenen Orten und im Ordner des System-Resolvers, also nie
  Haskaps Orchestrator, den Modell-Proxy oder Haskaps Sockets. Raw-, SCTP- und
  UDP-Lite-Sockets werden verweigert.

Das Terminal eines Helfers bekommt nie mehr als das seines Leiters. In jedem Modus lauscht ein Server, den das
Terminal startet, nur auf Loopback. Ein UDP-Socket darf weiterhin Port 0 auf
jeder Adresse binden.

### Was der Kernel durchsetzt

`harness/runtime/confine_net.py` installiert einen seccomp-Filter auf dem Prozessbaum
und betreibt einen Supervisor außerhalb davon:

* Der Supervisor entscheidet jedes `connect`, `bind` und `listen`. Er kopiert den
  Socket und die Adresse und führt den Aufruf selbst auf seiner Kopie aus, sodass ein Thread,
  der die Adresse nach der Prüfung ändert, nichts gewinnt.
* Für einen Prozess, der nur Registries erreicht, wird eine Internet-Verbindung nur zur
  exakten Adresse und zum exakten Port des Proxys hergestellt oder zu einer Loopback-Adresse, bei der jeder
  lauschende Socket, der sie annehmen könnte, einem Prozess dieses Terminals oder dieser
  Prüfung gehört. Nicht zu einem anderen Loopback-Port, dem lokalen Resolver (`127.0.0.53`), Haskaps eigenen Diensten, den Servern
  eines anderen Agenten oder einer privaten, Link-Local-, CGNAT- oder öffentlichen Adresse. Ein Prozess ohne
  Netzwerk stellt überhaupt keine Internet-Verbindung her.
* Ein `bind` an `0.0.0.0` oder `::` wird stattdessen an Loopback ausgeführt, sodass eine Anwendung
  über `127.0.0.1` und `localhost` funktioniert und kein anderer Rechner sie erreicht. Ein
  `bind` an eine LAN- oder öffentliche Adresse dieses Rechners wird verweigert (EACCES).
* Mit einem Unix-Socket wird nur verbunden, wenn seine Datei unterhalb eines Ortes liegt, an dem der
  Prozess schreiben darf. Der Supervisor öffnet die Datei und verbindet über diese
  geöffnete Datei, sodass ein nach der Prüfung geänderter Pfad nichts anderes erreicht.
* Prozesse nur mit Registries und ohne Netzwerk: kein UDP, keine Raw- oder anderen Socket-Familien,
  keine Unix-Datagram-Sockets, Netlink nur für Routing-Informationen. In jedem Modus:
  kein io_uring und kein TCP Fast Open.
* Proxy-Einstellungen setzt Haskap, geerbte werden verworfen. Ein Prozess, der
  sie entfernt oder auf einen anderen Proxy zeigen lässt, erreicht nichts zusätzlich: Der
  Filter, nicht die Einstellung, ist die Grenze.
* Scheitert der Supervisor, wird der Aufruf verweigert. Wird der Supervisor beendet,
  geht die Shell mit ihm. Ohne seccomp User Notification startet der Prozess
  nicht; er fällt nie auf offen zurück.

### Was der Allow-List-Proxy durchsetzt

`terminal_net.AllowListProxy` im Orchestrator bedient Terminals und Prüfungen, die nur
Registries erreichen:

* Das `CONNECT`-Ziel oder der Host einer reinen HTTP-Anfrage wird nach der Normalisierung
  (Groß-/Kleinschreibung, ein abschließender Punkt, IDNA) per Name mit der Allow-List abgeglichen. Ein
  Adressliteral in jeder Form wird verweigert, es sei denn, ein konfigurierter Index wird über
  dieses Literal benannt.
* Der Proxy löst den Namen einmal auf und verweigert ihn, wenn irgendeine Adresse Loopback,
  privat, Link-Local, CGNAT, Multicast, reserviert oder unspezifiziert ist. Er verbindet sich mit
  der Adresse, die er geprüft hat, sodass DNS-Rebinding nichts bringt. Ein Firmen-Mirror an einer
  privaten Adresse wird nur erreicht, wenn `HASKAP_PRIVATE_INDEXES` ihn nennt.
* Port 443 für die öffentlichen Registries; ein konfigurierter Index auf dem Port, den seine URL
  nennt.
* Ein Tunnel muss TLS transportieren, dessen ClientHello den eigenen Host des Tunnels (SNI)
  genau einmal nennt und kein verschlüsseltes ClientHello (ECH oder ESNI) anfordert.
  Andernfalls schließt der Proxy den Tunnel, und die Registry erhält nichts. Das
  verhindert Domain Fronting per SNI.
* Eine Weiterleitung wird an den Client zurückgegeben, nie verfolgt.

### Was nicht garantiert ist

* Innerhalb eines Tunnels wird nur das erste ClientHello gelesen. Haskap entschlüsselt
  kein TLS, daher kann ein CDN, das nach dem verschlüsselten HTTP-`Host` routet, weiterhin
  eine andere seiner Sites ausliefern. Der Client, nicht der Proxy, prüft das
  Zertifikat des Servers.
* Eine erlaubte Registry kann jedes Paket ausliefern, das sie hostet, und eine Installation führt den
  eigenen Code des Pakets innerhalb des eingeschränkten Prozesses aus.
* Der Loopback-Server eines Agenten ist vor den Terminals anderer Agenten geschützt, nicht vor
  Programmen außerhalb von Haskaps Einschränkung auf demselben Rechner.
* Die Loopback-Zugehörigkeit wird zum Zeitpunkt von `connect` geprüft: Ein Socket, der an einen anderen
  Prozess weitergereicht wird, oder ein nach der Prüfung mit `SO_REUSEPORT` geteilter Port wird nicht
  unterschieden.
* Ein Unix-Socket, den etwas anderes unterhalb der eigenen Orte des Prozesses anlegt, ist
  erreichbar.
* In einem offenen Terminal werden UDP-Datagramme nicht geprüft (`sendto` braucht kein
  `connect`), und private und LAN-Adressen sind erreichbar. Ein Dienst eines anderen
  Programms, der an alle Interfaces gebunden ist, ist über die Netzwerkadresse dieses Rechners erreichbar.
* Das Nachschlagen eines Interfaces per Name (`if_nametoindex`, ein IPv6-Literal mit Scope)
  braucht einen Datagram-Socket und scheitert in Prozessen nur mit Registries und ohne Netzwerk.

### Crews

Crews ([crews.md](../../guides/crews.md), `harness/crews/`) ist aus, solange der Eigentümer es nicht einschaltet; dafür
braucht es das Passwort des Eigentümers und einen Code, der an die Adresse des Eigentümers gemailt wird (dieselbe Prüfung wie bei einer
Passwortänderung; ein Code, der für das eine angefordert wurde, wird für das andere nie akzeptiert). Haskap lauscht dann
mit Iroh (QUIC mit TLS 1.3, jedes Haskap identifiziert durch einen Ed25519-Schlüssel, der im Einstellungsordner
liegt, Modus 600, den jede Sandbox verbirgt). Nichts, was ein Lauf startet, kann es erreichen.

* **Wer sich verbinden darf.** Jede Anfrage auf einer Verbindung wird gegen den Schlüssel geprüft, der sie gestellt hat
  (`node.authorize`): eine Person, die der Eigentümer hinzugefügt hat („trusted“); bei einer Crew deren Host auf dem
  Haskap eines Mitglieds und deren Mitglieder auf dem des Hosts („crew“), oder jemand, den eine vertraute Person einer
  Crew vorgestellt hat; oder, nur solange ein Link offen ist oder ein Hinzufügen läuft, die Nachrichten zum Hinzufügen und
  sonst nichts. Die Verbindung jedes anderen Schlüssels wird geschlossen, bevor eine Nachricht gelesen wird. Entfernt man eine
  Person aus seinen Personen, bleiben nur die Crews, die man teilt; wer aus einer Crew genommen wurde, sie
  verlassen hat oder deren Crew beendet ist, wird dafür nicht mehr eingelassen, und das Haskap eines Mitglieds, das ausgetreten ist,
  nimmt nichts mehr von der Crew an, noch bevor ihr Host davon erfährt.
* **Eine Person hinzufügen.** Ein Link trägt ein einmaliges 128-Bit-Secret und funktioniert nach 10
  Minuten oder einer Nutzung nicht mehr; das Secret wird in konstanter Zeit verglichen, und ein Schlüssel, der innerhalb einer Stunde fünf falsche
  sendet, wird für den Rest dieser Stunde verweigert. Beide Personen vergleichen sechs Emoji, die aus
  beiden Schlüsseln und dem Secret abgeleitet sind (36 Bit), bevor einer den anderen hinzufügt, sodass auffällt, wenn jemand den
  Link unterwegs verändert hat.
  Die Emoji enthalten außerdem einen Zufallswert jedes Haskap: Das beitretende Haskap sendet zuerst nur einen Hash seines Werts (eine Festlegung) und gibt den Wert erst preis, nachdem es den des Einladenden hat; dieser prüft ihn gegen die Festlegung (`harness/crews/invite.py`). Keiner der Werte lässt sich wählen, wenn der andere schon bekannt ist, daher kann niemand dazwischen nach einem Schlüssel oder Wert suchen, der die Emoji beider Seiten gleich macht: Er hat einen einzigen Versuch mit 1 zu 2^36. Beide Haskaps brauchen diese Version (Links sind Version 2); ein älteres wird mit dem Hinweis abgelehnt, zu aktualisieren.
* **Was übertragen wird.** Nachrichten sind JSON mit Längenpräfix von höchstens 2 MiB mit geprüften Feldern; eine
  mitgeschickte Datei hat höchstens 512 MiB und wird gegen ihren SHA-256 geprüft; nur die Kopie eines Schritts und
  sein Ergebnis dürfen eine tragen, höchstens zwei gleichzeitig von einem Haskap (acht insgesamt), und nur
  solange 1 GiB auf der Platte frei bleibt. Das Haskap eines Mitglieds hält höchstens 20 Schritte einer Crew
  zur Entscheidung vor und entfernt die Kopien eines abgeschlossenen Schritts nach einer Stunde und seine Aufzeichnung
  nach einer Woche. Nur das Haskap des Hosts
  sendet die Unterhaltung einer Crew, und das Haskap eines Mitglieds nimmt sie nur von diesem Host an. Die
  Nachricht eines Mitglieds wird auf dem Haskap des Hosts als seine wiedergegeben (gekennzeichnet mit seinem Schlüssel und Namen), und Haskap
  wird gesagt, wer sie gesagt hat. Kein Schlüssel, keine Anmeldung, kein Abo und keine Datei des Eigentümers geht an ein
  Teammitglied. Was das Haskap eines Teammitglieds als ausführbar meldet, erreicht den Planner nur als Namen der
  Formen, die ein Katalogeintrag und eine Verbindung haben; eine zurückgeschickte Verweigerung trägt ihren Wortlaut nur bei einer
  Verweigerung (nicht erlaubt, nicht wohlgeformt), nie den Text eines Fehlers, der Dateien dieses
  Rechners nennen kann; und die Verweigerung eines anderen Haskap wird als dessen gekennzeichnet angezeigt, in einer Zeile.
* **Der Schritt eines Teammitglieds.** Ein Schritt, der dem Haskap eines Mitglieds angeboten wird, kommt nur vom Host dieser Crew,
  mit geprüften Feldern und einer Kopie der Arbeitskopie des Laufs als tar aus regulären Dateien und Ordnern
  (nie `.git`, ein Link oder eine Spezialdatei; jeder Pfad wird geprüft, bevor er geschrieben wird, höchstens
  50.000 Dateien). Er läuft dort wie jeder Lauf, in der Sandbox dieses Haskap, auf den eigenen
  Verbindungen dieser Person. Ein Eintrag, der vor seiner Ausführung eine Bestätigung verlangt, wird nie ohne die
  Bestätigung der Person gestartet, unabhängig von ihrer Crew work. Auf dem Haskap des Hosts wird ein Ergebnis nur
  von dem Haskap angenommen, dem der Schritt angeboten wurde, und nur das erste. Seine Änderung ist ein Git-Patch,
  der geprüft wird, bevor `git apply` läuft (eingeschränkt, wie jeder Git-Aufruf eines Laufs): kein absoluter Pfad, kein
  `..`, nichts in `.git`, kein angelegter Link. Seine Ausgaben sind reguläre Dateien unter geprüften Namen, und
  Haskaps Prüfungen prüfen den Schritt dann so, wie sie jeden Schritt prüfen.
* **Installieren für den Schritt eines Teammitglieds.** Ein Schritt, der dem Haskap eines Mitglieds angeboten wird und dessen Eintrag dort nicht
  installiert ist, installiert nie von sich aus etwas: Die Person wählt **Install and run** (oder
  **Yes, and install**), es sei denn, sie hat für diese Crew **Install what this crew's steps need** eingeschaltet,
  das standardmäßig aus ist. So oder so ist es die eigene Installation eines Katalogeintrags durch den Catalog (dieselben
  Prüfungen, derselbe Installer), nie etwas, das der Host schickt; eine Lizenz, eine Anmeldung oder die Bestätigung eines Eintrags
  fragt weiterhin die Person. Ein Schritt, der zu lange auf seinen Eigentümer wartet, läuft auf dem Haskap des Hosts
  nur über den eigenen Lauf des Hosts, wie jeder seiner Schritte (seine eigene Sandbox und Verbindungen).
  Ein Coding-Agent, der für einen anderen einspringt (die Standardregel der Crew, damit niemand installiert), ist ein
  Katalogeintrag, der auf dem Haskap dieses Mitglieds bereits installiert ist, ausgewählt aus dem, was dessen Haskap als
  vorhanden gemeldet hat, und ihm wie jeder Schritt angeboten: Sein Haskap prüft das Angebot und führt es unter seiner eigenen
  Crew work, seinem Freigabemodus und seinen Verbindungen aus.
* **Der Agent eines Teammitglieds.** Die Definition eines gespeicherten Agenten geht mit der Unterhaltung der Crew mit, damit ihre
  Mitglieder **Save a copy** wählen können; die Kopie wird importiert wie jede Agentendatei
  (`custom.import_agent`), sodass sie keinen Projektkontext, kein Web access, keine Modellkette und keine
  Autorisierung gewinnt.
* **Relays.** Wenn zwei Haskaps einander nicht direkt erreichen, transportieren die öffentlichen Relays von n0 den
  verschlüsselten Verkehr; sie sehen die beiden Schlüssel sowie Größe und Zeitverlauf des Verkehrs, nicht seinen Inhalt.

## Zugangsdaten

**Provider-Schlüssel.** Anfragen an kostenpflichtige APIs gehen über den Egress-Proxy
(`harness/runtime/proxy.py`), der die Schlüssel hält. Ein Agent bekommt einen Grant pro Lauf,
der außerhalb des Prozesses, der ihn ausgestellt hat, nichts bedeutet. Jede Anfrage,
die der Proxy weiterleitet, wird in `proxy.jsonl` protokolliert und mit den Spans des Laufs
abgeglichen. Arbeit, die von der Seite aus gestartet wird, nutzt den unter **Settings > Models** gespeicherten Schlüssel
(`haskap-data/config/provider-keys.json`, Modus 600, vor der Sandbox verborgen),
nie einen in einer Shell exportierten Schlüssel.
Die Seite erhält einen Schlüssel nie
zurück, nur seine ersten Zeichen und die letzten vier, und das Speichern eines Schlüssels sendet
nichts an den Provider. Eine getrennte Verbindung wird nicht durch einen in der Shell
exportierten Schlüssel wiederbelebt, bis ein Schlüssel gespeichert wird oder das Konto sich erneut anmeldet
([providers.md](../../models/providers.md)).

**Abo-Laufzeitumgebungen.** Claude Code, Codex, Kimi Code CLI und GitHub Copilot CLI laufen außerhalb der
Sandbox des Laufs, gestartet von ihrem Supervisor, jeweils in einer eigenen bubblewrap-Sandbox
mit leerem Home. Ihre Anmeldungen liegen in Dateien und Ordnern, die jede
Sandbox eines Laufs verbirgt, und der Lauf erreicht eine Laufzeitumgebung nur über einen Socket mit einem
Schlüssel pro Lauf, den die Werkzeuge seiner Agenten nicht haben. Claude Code hält die Claude-Anmeldung
in seinem eigenen Konfigurationsordner; Haskap liest sie nie.
Die eigenen Werkzeuge der Laufzeitumgebung sind abgeschaltet: Die Werkzeuge der Rolle sind die von Haskap, bereitgestellt
über MCP aus der Sandbox des Laufs heraus, über dieselben Executors, denselben Pfadwächter
und dieselbe Einschränkung. Haskap schreibt die Konfiguration der Laufzeitumgebung und ignoriert
Anweisungen, Hooks, Skills und Plugins, die in ihrem Home- oder Arbeitsverzeichnis
platziert wurden. Die Seite erhält die E-Mail-Adresse, das Abo und den Status des Kontos, nie ein
Token. Von einer Organisation verwaltete Claude-Code-Einstellungen gelten weiterhin innerhalb der eigenen
Sandbox von Claude Code.

**Schlüssel für den GLM Coding Plan.** Der Schlüssel wird vom Supervisor des Laufs gehalten und nur einem
einzigen Claude-Code-Prozess übergeben, als `ANTHROPIC_AUTH_TOKEN`, nie einem Lauf, einem Werkzeug oder
der MCP-Brücke. Dieser Prozess hat seinen eigenen Konfigurationsordner, liest nie die
Claude-Anmeldung und läuft in einer Sandbox, deren einziger Ausgang zu `api.z.ai` verbindet.

**GitHub-Token.** Das Token ist in keiner Sandbox sichtbar. **Disconnect** löscht
das gespeicherte Token und zeichnet die Trennung auf, sodass weder dieses Token noch ein
exportiertes `GITHUB_TOKEN` wieder verwendet wird, bis Sie sich verbinden. Jeder Halter prüft erneut,
bevor er das Token sendet (`harness.github.auth.require_current`), sodass
Veröffentlichen, Fetchen, Klonen und die Repository-Liste verweigert werden, ohne dass eine
Anfrage GitHub erreicht. Haskap widerruft das Token nicht auf GitHub; löschen Sie es
in GitHubs Token-Einstellungen.

## Integritätsprüfungen

Das Gate sagt, ob eine Änderung ihre Tests, Pflichtprüfungen und Reviews bestanden hat.
Die Validierung nach dem Lauf (`harness/decide/postrun.py`) sagt, ob die eigenen Aufzeichnungen
des Laufs zeigen, dass sie wie konfiguriert entstanden ist: jeder Modellaufruf belegt
(Grants, Abbuchungen, Proxy-Log), jeder Werkzeugaufruf bewacht (eine Pfadwächter-Aufzeichnung pro
Aufruf), jeder Modellaufruf mit den Anweisungen seiner Rolle, jeder Abo-Aufruf
passend zu seiner Planaufzeichnung, jede konfigurierte Stufe und Gate-Regel vorhanden
und das Archiv vollständig. Ein Fehlschlag wird als `postrun_failed` aufgezeichnet.

Der Lauf zeichnet sein Ergebnis zuletzt auf (`postrun_result`), gebunden an einen Digest des
Audit-Logs davor, von `spans.jsonl`, `hooks.jsonl`, `proxy.jsonl` und
`workflow.json` sowie an die Identität des Kandidaten, den das Gate beurteilt hat. Das Ergebnis ist einer von vier
Zuständen (`harness/decide/integrity.py`):

| Zustand | Bedeutung |
|---|---|
| Pending (ausstehend) | Der Lauf ist nicht beendet, oder seine Validierung läuft noch |
| Passed (bestanden) | kein Pflichtbefund, und das Ergebnis passt weiterhin zu den Belegen und zum Kandidaten |
| Failed (fehlgeschlagen) | eine Pflichtprüfung hat einen Verstoß gefunden |
| Indeterminate (unbestimmt) | Pflichtbelege fehlen: Eine Prüfung ließ sich nicht feststellen, die Validierung wurde nie abgeschlossen, die Belege oder der Kandidat haben sich danach geändert, oder das Ergebnis bindet keinen Commit und keinen Baum eines Kandidaten |

Nur Passed erlaubt Freigabe und Veröffentlichung, und nichts setzt die anderen
Zustände außer Kraft. Informative Befunde (ein Aufruf, den der Egress-Proxy verweigert hat) werden als
Warnungen gezeigt und blockieren nicht. Eine Fortsetzung ist ein neuer Lauf mit eigener Validierung.
Aufzeichnungen werden nie umgeschrieben: Eine Neubewertung nach den aktuellen Regeln wird bei jedem Lesen
aus den Aufzeichnungen ermittelt. Wie die Freigabe diese Ergebnisse nutzt, steht in
[workflows.md](../../guides/workflows.md#review-and-approval).

## Einschränkungen

### Plattformen

Verifiziert auf einem Rechner: Ubuntu 26.04.1 LTS, x86_64, Kernel 7.0, bubblewrap
0.11.1, Landlock ABI 8, mit seccomp User Notification und unprivilegierten User-Namespaces.
`make sandbox-check` gibt die Versionen dieses Rechners neben den
verifizierten aus.

Unterstützt, aber nicht verifiziert: andere Linux-x86_64-Systeme und Linux-ARM64-Systeme
(aarch64) mit Kernel 6.12 oder neuer (Landlock ABI 6), bubblewrap und unprivilegierten User-Namespaces. Auf einem solchen
Host kann ein Werkzeug einen `/etc`-Eintrag brauchen, der in der Allow-List fehlt; das Setzen von
`HASKAP_SANDBOX_WHOLE_ROOT=<reason>` zeigt das ganze Root nur lesbar, aufgezeichnet
in jedem Lauf.

Verweigert statt mit schwächerer Einschränkung ausgeführt:

* macOS und Windows: nicht unterstützt. Haskaps Einschränkung ist die von Linux
  (Landlock, seccomp, Namespaces).
* Kernel mit Landlock unter ABI 6 oder ohne seccomp User Notification sowie
  Hosts, die unprivilegierte User-Namespaces verbieten (bubblewrap kann nicht starten).
* Nix und Guix, es sei denn, `HASKAP_SANDBOX_WHOLE_ROOT` ist gesetzt.

Nicht unterstützt und nicht getestet: WSL, Container, in denen Haskap läuft, und andere
Prozessorarchitekturen als x86-64 und ARM64. Die Sandbox hat die aarch64-Syscall-Nummern, wurde aber
nicht auf ARM64 ausgeführt.

Bekannte Einschränkungen: Per Snap installierte Befehle laufen in einem Lauf nicht, und die pip- und
uv-Konfiguration des Hosts wird nicht gelesen.

### Git

Haskaps git (`harness/runtime/host_git.py`) braucht git 2.45.1 oder neuer. Es
stützt sich auf Einstellungen, die verhindern, dass ein Repository einen auszuführenden Befehl benennt:
`core.hooksPath` und ein leeres `credential.helper` (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
als aus gelesen (2.36), `GIT_NO_LAZY_FETCH` (2.45.0) und die Weigerung von upload-pack,
zusammen mit der Eigentümerprüfung bei lokalen Klonen lazy zu fetchen (CVE-2024-32004, 2.45.1). Ein
git, das eine ältere oder gar keine Version meldet, wird nicht ausgeführt: Git-Aufrufe scheitern mit der
Begründung, und ein Lauf wird bei seiner Startprüfung verweigert. Ein älteres git einer Distribution mit
zurückportierten Fixes wird ebenfalls verweigert. Das git von Ubuntu 26.04 (2.53) ist neu
genug. Wo das git des Rechners älter ist (Ubuntu 24.04 hat 2.43), baut `./setup.sh`
git 2.53.0 aus seinem Quell-Tarball, geprüft gegen den sha256 in
der signierten `sha256sums.asc` von kernel.org, in einen eigenen Ordner unter dem Toolchains-Ordner
(`harness/runtime/own_git.py`). Haskaps Git-Aufrufe nutzen dann diesen Build,
dessen Version wie bei jedem git geprüft wird, und https-Remotes nutzen libcurl mit den
CA-Zertifikaten des Systems. Der Build wird nur lesbar in die Sandboxes gebunden. Quellen: die Release Notes von git (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1,
2.39.4) und die Handbücher zu git, git-config und git-upload-pack auf git-scm.com.

**Submodule.** Jeder Git-Aufruf von Haskap legt `diff.submodule=short` und
`status.submoduleSummary=false` fest, sodass das Lesen einer Änderung nie git innerhalb eines
Submoduls startet und kein Diff-Treiber oder anderer Befehl läuft, den die eigene
Konfiguration eines Submoduls nennt. Ein verschobenes Submodul erscheint als seine alte und neue
Commit-ID (`tests/security/test_git_submodule_diff.py`). Haskaps Fetches
in seine eigenen Repositorys nutzen `--no-recurse-submodules`, und Haskap fordert git nie auf,
ein Submodul zu fetchen oder zu aktualisieren. Was ein Submodul enthält, wird weder reviewt
noch geprüft.

**Git-Autorisierungen.** Der Digest einer aufgezeichneten Autorisierung ist nicht mit einem Schlüssel versehen: Die
Autorisierung ist nur durch die Dateiberechtigungen der Veröffentlichungsaufzeichnung des Laufs geschützt,
außerhalb jedes Ordners, in den ein Agent schreiben kann. Die Prüfungen von Kandidat,
Repository und Remote werden erneut ausgeführt, wenn sie umgesetzt wird.

### Weitere Einschränkungen

**Die Sandbox verringert das Risiko; sie ist keine absolute Isolation.** Das gilt für
eingebaute wie eigene Agenten gleichermaßen. Ein eigener Agent kann keinen weitergehenden Zugriff bekommen als
seine Basis, aber seine Anweisungen können ihn dazu bringen, diesen Zugriff schlecht zu nutzen, zum
Beispiel um in seiner eigenen Kopie schlechten Code zu schreiben oder einen falschen Bericht abzugeben. Dafür
gibt es die Prüfungen, das unabhängige Review und Ihre Freigabe.

**Der Pfadwächter beurteilt, was ein Werkzeugaufruf nennt, nicht, was ein Programm tut.** Sobald
ein Befehl erlaubt ist, kann ein Skript, das er schreibt oder ausführt, andere Pfade berechnen.
Landlock beschränkt weiterhin, wohin es schreiben kann; es beschränkt nicht, was es lesen kann.

**Abgerufene Inhalte sind nicht vertrauenswürdig.** Die README einer Abhängigkeit oder eine entfernte Fehlermeldung
kann Anweisungen enthalten. Der Pfadwächter und Landlock begrenzen, was eine
eingeschleuste Anweisung auf der Platte erreichen kann. Nichts begrenzt, wozu ein Builder
überredet werden kann, in seine eigene Arbeitskopie zu schreiben, die dann wie
jede andere Änderung ins Review geht. Agenten melden vermutete Injection-Versuche, und die UI zeigt
sie an, aber das sind die eigenen Behauptungen der Agenten, kein Detektor.

**Reviewer aus zwei Modellfamilien korrelieren.** Mit Anthropic und OpenAI als
einzigen prüfenden Familien stammen beide Reviewer eines Kandidaten aus der Familie,
die ihn nicht gebaut hat, sodass ihre Urteile korrelieren. Die Belege eines Reviewers lassen sich
oft nicht reproduzieren, wenn Haskap sie erneut ausführt; die Wiederholung ist eine Aufzeichnung, kein
Filter.

**Ein Provider-Ausfall entfernt Reviewer.** Ist der Provider der prüfenden Familie
ausgefallen und sind die Ersatzmodelle des Reviewers erschöpft, ist das Review unvollständig, die abschließenden
Prüfungen verweigern, und der Lauf eskaliert an Sie.

**Ausgaben- und Anfragelimits haben Lücken.** Was Haskap nicht begrenzen kann, steht in
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit).

**Ein Stopp wartet auf eine laufende Testsuite.** Ein Stopp während des Testlaufs eines Builders
wirkt, wenn die Suite zurückkehrt.

**Sperren sind lokal.** Die Laufsteuerung nutzt `flock`, das zwei
Rechner, die sich einen Runs-Ordner teilen, nicht koordiniert.

**Das Audit-Log ist nicht manipulationssicher.** `spans.jsonl` ist per Hash verkettet;
`audit.jsonl` ist nur erweiterbar (append-only) mit einem fsync pro Zeile, was einen Absturz übersteht, aber
keine Bearbeitung.

**Die Nutzung aus der Ferne hängt von Ihrem Gateway ab.** Die generierte Caddy-Konfiguration liefert
HTTPS mit einer eigenen Zertifizierungsstelle aus und verweigert nicht-private Adressen nach dem
TLS-Handshake; die Firewall des Hosts ist der eigentliche Perimeter. Eine Gerätesitzung ist ein
Bearer-Credential im Speicher dieses Browsers. Haskap ist nicht dafür gedacht, dem
Internet zugewandt zu sein ([remote.md](../../install/remote.md#https-gateway)).

**Spezialisten urteilen, Haskap prüft.** Ein Browser-Fehlschlag blockiert nur, wenn eine
von Haskap ausgeführte Assertion bei der Wiederholung ohne das Modell erneut fehlschlägt. Ein visueller
Befund blockiert nie. Ein simulierter Benutzer ist ein Modell, das als Person agiert, und als solches
gekennzeichnet; er ist kein Beleg über echte Benutzer.

**Ein Eigentümer.** Die UI ist für eine Person ausgelegt. Der E-Mail-Code ist nur so
stark wie das Postfach des Eigentümers und das Mailkonto, das die Codes sendet: Schützen Sie
beide ([access.md](../../install/access.md)).
