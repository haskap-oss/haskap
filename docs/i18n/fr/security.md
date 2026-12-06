# Modèle de sécurité

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · [Português (Brasil)](../pt-BR/security.md) · **Français** · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md)

*Cette page est une traduction de [l'original anglais](../../reference/security.md) ; en cas de divergence, c'est la version anglaise qui fait foi.*

Cette page dit ce que Haskap impose, comment, et ce contre quoi il ne protège
pas. Le code fait autorité : là où cette page et le code divergent, c'est le
code qui a raison. Ce qui a été vérifié, et jusqu'où, se trouve dans
[capabilities.md](../../reference/capabilities.md).

## Ce qui est imposé

**Votre dépôt ne change que par des étapes que vous approuvez.** Une exécution
copie le dépôt (un clone de votre dépôt GitHub, ou un checkout local) dans une
copie de travail et travaille là. Vos branches locales, vos remotes et vos
fichiers ne sont pas modifiés. Après la revue, chaque étape Git sur GitHub fait
l'objet d'une approbation distincte : pousser le commit final sur une branche,
ouvrir une pull request (brouillon ou prête), la marquer comme prête, la
fusionner, ou committer directement sur la branche par défaut (avancé). Haskap
effectue chaque étape telle qu'elle a été approuvée, ou la refuse. Il ne fait
jamais de force-push, ne met à jour une branche existante que par
fast-forward, et ne fusionne que si vous approuvez la fusion. Dans un dépôt
vide, le premier push crée aussi la branche par défaut sur un commit de base
vide. Voir [Publication](../../guides/workflows.md#publishing).

Lorsque le dossier de données se trouve dans le checkout de Haskap (`<checkout>/haskap-data`),
Haskap écrit un `pytest.ini` à la racine des dossiers des copies de travail,
worktrees, instantanés et projets qui s'y trouvent, et le rend aussi visible
dans le bac à sable. pytest cesse de chercher ses réglages à ce fichier, si
bien que les tests de votre projet ne chargent jamais le `conftest.py` de
Haskap ni ses réglages pytest.

**L'installation est épinglée.** `./setup.sh` vérifie le uv qu'il télécharge
par rapport à un sha256 épinglé, installe les paquets Python depuis
`requirements.lock` en vérifiant chaque paquet par rapport à son hash, et
n'installe chaque runtime (Node, Codex, Kimi Code CLI, Claude Code, GitHub
Copilot CLI, pnpm) et chaque entrée du catalogue qu'après avoir vérifié les
empreintes de
`config/toolchains.yaml`. Google Chrome provient du dépôt apt de Google, dont
la clé de signature est épinglée par son empreinte. Le setup n'utilise sudo que
pour apt.

**Les agents travaillent dans un bac à sable.** Toute commande qui lance des
agents s'exécute dans bubblewrap. Le terminal d'un agent, son éditeur de
fichiers et son lecteur d'archives, les tests de la cible, les vérifications de
Haskap, les exemples de la documentation et git dans une copie de travail
s'exécutent en plus sous Landlock et un filtre seccomp. Les vérifications dans
le navigateur et les runtimes des fournisseurs (Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI) s'exécutent chacun dans leur propre bac à sable
bubblewrap, sans Landlock ni seccomp. Les outils web
(`web_search`, `fetch_url`), le lecteur d'enregistrements, `delegate`, `think`, `finish`
et la liste de tâches s'exécutent dans le propre processus de Haskap. Là où le
confinement ne peut pas être mis en place, rien ne démarre. Voir
[Bac à sable](#bac-à-sable).

**Les entrées du catalogue s'exécutent sous les mêmes contrôles.** Chaque
entrée du catalogue est un projet open source épinglé et non modifié, lancé par
le superviseur de l'exécution dans une prison (jail) qui lui est propre
(`harness/entries/broker.py`). C'est le broker, et non l'exécution, qui décide
ce que la prison peut lire et écrire : l'installation de l'entrée, son dossier
d'adaptateur et les emplacements inscriptibles propres à l'exécution. Les
requêtes de modèle de l'entrée passent par le proxy de modèles de Haskap, sur
une autorisation (grant) qui expire si elle n'est pas entretenue et qui est
révoquée à la fin de l'entrée, de sorte que les plafonds de dépenses et de
requêtes s'appliquent. Ses commandes passent par la même vérification des
commandes risquées que celles de tout agent
(`harness/entries/risk_service.py`), qui échoue en position fermée (fail
closed). Une entrée qui doit joindre ses propres hôtes reçoit exactement les
hôtes que nomme son manifeste, par une unique sortie sur liste d'autorisation
(`harness/entries/way_out.py`) ; tout le reste est refusé et enregistré. Une
ouverture de session, un paiement ou un achat que le navigateur d'une entrée
s'apprête à effectuer met l'entrée en pause jusqu'à ce que vous répondiez, quel
que soit le mode d'approbation (`harness/entries/browser_approval.py`). Le
corps de la requête est lu selon ce qu'indique son Content-Type, et un corps
illisible compte comme une ouverture de session. Une approbation couvre le même
type d'action vers la même origine pendant 30 secondes. Voir
[entries.md](../../guides/entries.md).

**L'accès réseau est une permission nommée.** Chaque processus que Haskap lance
sur du code auquel il ne fait pas confiance reçoit une seule permission réseau,
déterminée par la nature du processus. Voir
[Permissions réseau](#permissions-réseau).

**Les identifiants n'atteignent jamais un agent.** Les clés des fournisseurs
restent dans le proxy de sortie, les identifiants d'abonnement restent avec
leur runtime hors du bac à sable, et le jeton GitHub reste dans le module de
publication. Voir [Identifiants](#identifiants).

**La revue du build est aveugle et indépendante par défaut.** Chaque relecteur
travaille dans un instantané sans historique git, sans noms de branches ni
auteur, sous un identifiant de candidat opaque, et ne voit pas le verdict de
l'autre relecteur. Son terminal et son éditeur de fichiers ne peuvent lire ni
l'instantané d'un autre relecteur, ni la copie de travail d'un constructeur, ni
le dossier temporaire d'un autre appel, ni les enregistrements de l'exécution :
dans le bac à sable de l'exécution, Landlock ne laisse les outils d'un agent
lire que leur propre emplacement, les fichiers de programme de Haskap et ceux
du système ([Ce que le noyau impose](#ce-que-le-noyau-impose)). Un constructeur
peut toutefois lire ce que les autres candidats de l'exécution ont commité, via
l'historique git partagé de la copie de travail. Un workflow peut régler une
étape de revue ou de jugement sur une valeur de Communication autre que Blind,
mais Haskap avertit alors que la revue n'est plus indépendante et enregistre
l'avertissement. La séparation par famille de modèles s'applique toujours : un
candidat n'est jamais relu par la famille de son constructeur, ni par celle
d'un auxiliaire dont le constructeur a repris le travail, à quelque profondeur
que ce soit. Pour un candidat de révision, qui contient du code écrit par des
constructeurs précédents, une famille qui n'en a écrit aucune partie est
préférée ; quand aucune famille de ce type n'est disponible, le relecteur n'est
toujours jamais de la famille du constructeur actuel. Les auxiliaires d'un
relecteur sont des éléments de preuve pour son unique verdict et ne comptent
jamais comme des revues indépendantes supplémentaires.

**Chaque blocage compte.** Le blocage d'un relecteur empêche l'approbation de
ce candidat pour le tour, quelles que soient ses preuves. Haskap rejoue les
preuves du blocage dans un instantané propre et enregistre le résultat
(`reproduced`, `witness_passed` ou `inconclusive`), mais ce résultat ne change
pas la décision.

**Les vérifications finales n'appellent aucun modèle.** Tout ce qui se trouve
sous `harness/decide/` est du code ordinaire qui n'importe aucun SDK de modèle
ni client HTTP. Les vérifications comprennent la suite de tests sur le candidat
figé, la vérification que le nouveau test du candidat échoue quand le correctif
est annulé, une recherche de secrets, les chemins de la liste de refus, des
limites de taille, la couverture par les relecteurs et le consensus. Chaque
chemin de décision échoue en position fermée : un délai dépassé, une erreur ou
une sortie impossible à analyser valent refus.

**Les réglages et les modèles sont liés à l'exécution.** Chaque exécution
enregistre la définition de workflow qu'elle exécute, avec une empreinte de
chaque réglage avec lequel elle tourne. Une exécution, ou la reprise d'une
exécution, refuse de démarrer si un réglage a changé depuis la résolution de la
définition. Au moment de Start, une exécution fige le modèle et la connexion de
chaque agent avec ses modèles de secours. Un appel ne change de modèle qu'en
suivant cette liste, et seulement quand son modèle est indisponible ou a
atteint une limite ([agents.md](../../guides/agents.md#backups)).

**Une exécution n'atteint que ses propres enregistrements.** Voir
[Portée des enregistrements](#portée-des-enregistrements).

**Les enregistrements d'une exécution sont vérifiés avant l'approbation.** La
validation post-exécution prouve, à partir des propres enregistrements de
l'exécution, qu'elle s'est déroulée comme configuré. Voir
[Contrôles d'intégrité](#contrôles-dintégrité).

**La sortie des outils est affichée à la demande, caviardée.** La vue en direct
de la page d'une exécution affiche un résumé d'une ligne de chaque appel
d'outil, jamais sa sortie. Une personne qui ouvre un appel dans **Activity**
(activité) récupère sa sortie (`/api/run/<id>/tool-output`), caviardée par
`harness/record/redaction.py` et coupée à 12 000 caractères, la coupure étant
signalée. Le rapport de dépannage utilise le même caviardage
([troubleshooting.md](../../install/troubleshooting.md)).

**Les documents joints sont des données.** Un PDF ou un fichier texte joint à
une conversation est lu par un processus dédié sous le même confinement
Landlock que le shell d'un agent, sans réseau, avec une limite de durée et une
limite d'espace d'adressage. Haskap reçoit son texte étiqueté comme matériau de
référence qui ne peut modifier ni ses instructions ni ses permissions.

**Les outils Documents lisent et interrogent ; ils ne modifient pas de
fichiers.** Chaque appel de Read documents, Query data ou Make charts est un
nouveau processus soumis au même confinement que les outils CAO : pas de
réseau, la portée de lecture de l'agent, des écritures uniquement dans son
propre dossier temporaire, et des limites de temps CPU, de mémoire, de durée,
de sortie et de taille de fichier. Un fichier doit se trouver dans la copie
propre à l'agent. Une base SQLite est ouverte en lecture seule, et un
autorisateur refuse toute instruction qui écrit, attache une base de données ou
charge une extension. Haskap n'écrit un graphique dans la copie de travail que
pour un agent autorisé à y modifier des fichiers, et le contrôle des chemins
traite ce chemin comme une écriture.

**Les agents et workflows personnalisés n'obtiennent rien de plus que les
intégrés.** Un agent personnalisé s'exécute dans le même bac à sable que tout
agent, avec le même contrôle des chemins, les mêmes fichiers protégés, la même
permission réseau, la même gestion des identifiants et la même comptabilité des
requêtes. Il n'obtient que les outils dont il dispose, et, dans une étape,
seulement ceux que le rôle de l'étape autorise ; son réglage **Downloads**
(téléchargements) rend ses commandes Offline, limitées aux registres de paquets
ou Open, avec ou sans **Web access** (accès web). Ses instructions sont du texte
placé après les instructions propres de Haskap : aucun texte ne définit un
outil, un chemin, une permission réseau ou une autorisation de dépense. Un
workflow personnalisé est une liste d'étapes : il ne peut supprimer ni la revue
indépendante, ni les vérifications finales, ni votre approbation, et il ne
porte aucune autorisation. Un fichier importé ou un workflow rédigé est vérifié
par le même validateur et n'apporte jamais de chaîne de modèles, de Web search,
de contexte de projet, d'usage d'API payante ni d'autorisation Git.
Voir [Agents personnalisés](../../guides/agents.md#custom-agents) et
[Workflows personnalisés](../../guides/workflows.md#custom-workflows).

**Chaque requête exige la session du propriétaire.** Toutes les routes, sauf
les étapes de connexion, exigent la session du propriétaire, sur l'ordinateur
d'exécution, à travers un tunnel SSH comme à travers la passerelle HTTPS. Une
session exige le mot de passe du propriétaire et un code envoyé par e-mail à
l'adresse du propriétaire. Voir [access.md](../../install/access.md#signing-in).

## Bac à sable

### Le bac à sable d'une exécution

Toute commande interne qui lance des agents ou du code du dépôt (une exécution,
un tour de conversation, `sandbox-check` et les vérifications de la cible ;
`SANDBOXED_COMMANDS` dans `harness/cli.py`) se ré-exécute elle-même dans
bubblewrap avant de faire quoi que ce soit (`harness/runtime/sandbox.py`) :

* **Une racine vide, en lecture seule**, qui ne montre que les emplacements
  système dont une exécution a besoin (`harness/runtime/host_view.py`) : `/usr`
  et les liens à côté, les entrées de `/etc` que ses outils lisent (chacune
  listée avec sa raison), le résolveur DNS quand il y a un réseau, et le dossier
  de Google Chrome pour les vérifications dans le navigateur. `/etc/passwd` et
  `/etc/group` ne nomment que root, vous et nobody. Rien sous `/opt`, `/srv`,
  `/mnt`, `/media`, `/var` ni dans le répertoire personnel d'une autre personne
  n'est visible.
* **Les dossiers qui contiennent des identifiants sont refusés en bloc.**
  Partout où la vue en montrerait un, `/root`, `/home`, `/run` (sockets des
  démons, `/run/user/<uid>` avec D-Bus, les trousseaux et l'agent SSH, les
  secrets montés), `/etc/ssl/private`, les dossiers de clés privées sous
  `/etc/pki`, `/etc/ssh` et les dossiers de conteneurs, de clusters et
  d'identifiants sous `/etc` et `/var/lib` sont un dossier vide en lecture
  seule. Ce dont l'exécution a besoin en dessous de l'un d'eux est remonté
  par-dessus. Un secret est caché à cause du dossier où il se trouve, et non
  parce que son nom figure dans une liste.
* **Votre répertoire personnel est un tmpfs vide**, où que pointe `$HOME` :
  `$HOME` et le répertoire personnel qu'indique la base des utilisateurs sont
  tous deux cachés.
* **Le dossier de données de Haskap est remplacé par un dossier vide**, où qu'il
  se trouve, et seul ce dont l'exécution a besoin y est remis : ses propres
  enregistrements d'exécution, sa copie de travail et ses worktrees, ses propres
  enregistrements sauvegardés ([Portée des enregistrements](#portée-des-enregistrements)),
  son environnement Python et les toolchains épinglées. Les enregistrements des
  autres exécutions, les réglages, les clés des fournisseurs et les sessions de
  connexion ne sont pas visibles. Un fichier d'identifiants qui resterait
  visible est remplacé par un fichier vide, et le bac à sable refuse de démarrer
  si l'un d'eux est lisible.
* **Le dépôt cible est montré en lecture seule**, ses fichiers dotenv de
  premier niveau et ses fichiers d'allure secrète que git ne suit pas (noms qui
  correspondent à `gate.secret_paths`, comme `certs/dev.key` ou
  `config/.env.local`) apparaissant comme des fichiers vides. La copie de
  travail n'est faite qu'à partir des fichiers suivis, donc aucune vérification
  n'en a besoin. Un fichier d'allure secrète suivi se trouve dans la copie de
  travail, où seul le contrôle des chemins refuse de le lire.
* **Un `/tmp` privé et un nouvel espace de noms PID**, si bien qu'aucun
  processus de l'hôte (le serveur de l'interface, le module de publication)
  n'est visible dans `/proc`.
* **Un environnement sur liste d'autorisation.** Le processus de l'exécution ne
  reçoit ni les variables dont le nom signale un secret ou y mène (`*_TOKEN`,
  `*_SECRET`, `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` et
  d'autres), ni `GITHUB_TOKEN`, `SSH_AUTH_SOCK` ou `DBUS_SESSION_BUS_ADDRESS`.
  Les outils des agents et les vérifications ne reçoivent que les variables de
  `PASSED_ENV` (`harness/runtime/confine.py`). Un agent ne peut pas lire
  l'environnement d'un autre processus via `/proc`.

À l'intérieur, `sandbox.verify` vérifie tout cela du point de vue du processus
confiné lui-même, et la commande refuse de démarrer si quoi que ce soit est
encore accessible. `make sandbox-check` affiche ce qui est accessible et ce qui
ne l'est pas, ainsi que la plateforme de cette machine à côté de celle qui a été
vérifiée.

**PATH.** Le bac à sable ne garde que les entrées de PATH qu'il montre. Une
entrée relative, un dossier caché ou le dossier d'un snap est écarté, et le
premier enregistrement de l'exécution liste chacun avec la raison
(`run_start.path_dropped`). Les snaps ne peuvent pas s'exécuter dans un bac à
sable : un outil de base (`sh`, `bash`, `git`, `env`) qui est un snap est
refusé, et la commande de tout autre snap est introuvable dans une exécution.

**Hôtes que la liste d'autorisation ne peut pas couvrir.** Sur un ordinateur
dont les outils de base sont installés hors de `/usr` (Nix, Guix), les
exécutions sont refusées jusqu'à ce que `HASKAP_SANDBOX_WHOLE_ROOT` soit défini
avec une raison. Le bac à sable montre alors toute la racine en lecture seule,
les dossiers d'identifiants restant cachés, et le premier enregistrement de
l'exécution le signale (`run_start.host_view`). Haskap ne fait jamais ce choix
de lui-même.

**Index de paquets.** `/etc/pip.conf`, `/etc/uv` et vos propres réglages pip et
uv ne sont pas montrés dans une exécution, car ils peuvent contenir un mot de
passe d'index. Pour installer depuis un miroir, définissez
`HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX` (séparés par des espaces) ou
`HASKAP_PYTHON_TRUSTED_HOST` dans l'environnement de Haskap. Haskap les
transmet à uv et à pip dans chaque exécution. Une URL qui contient un nom
d'utilisateur ou un mot de passe n'est pas utilisée
(`harness/runtime/python_index.py`).

### Confinement des outils des agents

Tout ce qu'un agent contrôle démarre d'abord par
`harness/runtime/confine_check.py` : le terminal d'un agent, son éditeur de
fichiers et son lecteur d'archives, les tests de la cible et les vérifications
de Haskap, les exemples de la documentation, git dans une copie de travail, le
bac à sable des vérifications dans le navigateur et ceux des runtimes des
fournisseurs. Les auxiliaires délégués et les recherches des auxiliaires
passent par les mêmes chemins. Landlock et le filtre seccomp décrits ci-dessous
s'appliquent au terminal, à l'éditeur de fichiers, au lecteur d'archives, aux
tests et vérifications, aux exemples de la documentation et à git. Les bacs à
sable du navigateur et des runtimes reposent uniquement sur bubblewrap.

* **Landlock, ABI 6 ou ultérieure,** limite les écritures à la copie de
  travail ou à l'instantané de revue propre au processus et à un répertoire
  temporaire, et restreint les signaux et les sockets Unix abstraits au même
  confinement. Dans le bac à sable d'une exécution, il limite aussi ce que
  lisent le terminal, l'éditeur de fichiers et les exemples de documentation
  d'un agent : pas les autres copies de travail, instantanés et dossiers
  temporaires de l'exécution, ni ses enregistrements, son dossier de tâches ou
  le `/tmp` privé de l'exécution ; seulement leur propre emplacement, le dossier
  git de leur propre worktree, le checkout, l'interpréteur, les toolchains et
  les fichiers du système. L'emplacement d'un rôle qui ne fait que lire le dépôt
  (la recherche, le planificateur, un Evaluator sans candidat) est la copie de
  travail de l'exécution. Il ne peut pas lire les worktrees des constructeurs
  qui s'y trouvent (le dossier de travail de chaque candidat, fichiers non
  commités compris, de cette exécution et des exécutions en pause). Il peut
  lister les noms qu'ils contiennent, car Landlock accorde le droit de lister
  un dossier à tout ce qui se trouve en dessous. Il peut lire les commits de
  l'historique git de la copie. Un relecteur ne lit que l'instantané du
  candidat qui lui a été confié.
* **Un filtre seccomp avec notification utilisateur** envoie chaque `connect`,
  `bind` et `listen` à un superviseur situé hors du processus
  ([Ce que le noyau impose](#ce-que-le-noyau-impose)).
* **Échec en position fermée.** Si bubblewrap est absent ou échoue, si Landlock
  est en dessous de l'ABI 6, s'il n'existe pas de filtre seccomp pour la
  machine ou pas de notification utilisateur seccomp, ou si la vue de l'hôte ne
  peut pas être restreinte et qu'aucun repli n'est déclaré, le démarrage est
  refusé avec la raison (`ConfinementRefused`) et rien ne s'exécute.
* **Vérifié après le démarrage.** Le processus confiné vérifie que
  `no_new_privs` est positionné et que son domaine Landlock lui refuse l'envoi
  d'un signal à son lanceur, et refuse sinon d'exécuter sa commande. Le
  terminal d'un agent est vérifié de l'extérieur une fois son shell lancé. Le
  terminal tmux du SDK (dont le panneau est un `/bin/bash` non confiné) est
  remplacé par le terminal confiné de Haskap
  (`harness/agents/confined_terminal.py`), qui recrée chaque session sous la
  forme du shell confiné.
* **Une sonde à chaque démarrage d'exécution.** Chaque exécution lance une
  sonde à travers chaque confinement (une vérification, et un terminal sans
  réseau, limité aux registres et ouvert) et enregistre le résultat sous
  `run_start.confinement`. Une exécution dont la sonde échoue est refusée, et le
  refus est enregistré.

Une exécution dont les enregistrements montrent une ABI Landlock inférieure à 6
(`run_start.tool_confinement`) n'est pas proposée à l'approbation : ses agents
auraient pu écrire son journal.

### Où Haskap lance des processus

« Contenu d'agent » désigne tout ce qu'un agent ou le dépôt décide : ses
fichiers, sa configuration git, les commandes d'un modèle, un paquet téléchargé.

| Ce qui démarre | Contenu d'agent | Frontière |
|---|---|---|
| Une exécution, une reprise, un tour de conversation, un brouillon de message de commit | lance des agents | bac à sable d'exécution bubblewrap (`--unshare-pid --unshare-ipc --die-with-parent --new-session`), puis la sonde de l'exécution |
| `sandbox-check` et les vérifications de la cible | le code de la cible | le même bac à sable d'exécution ; ils n'appellent aucun modèle et ne reçoivent aucune clé de fournisseur |
| Le terminal d'un agent, au démarrage et après chaque réinitialisation | oui | `confine.py` (Landlock, seccomp) sous son superviseur de connexions ; vérifié après le démarrage |
| L'éditeur de fichiers et le lecteur d'archives | les fichiers qu'ils lisent | `confine.py` sans réseau |
| Les tests de la cible, les vérifications de Haskap et leurs ré-exécutions, les installations Python de l'exécution, les lecteurs de pièces jointes (`harness/runtime/untrusted.py`) | oui | `confine.py` avec le réseau propre à son type |
| Les exemples de la documentation et les `--help` documentés | oui | `confine.py` sans réseau |
| git dans une copie de travail ou un worktree | sa configuration et ses attributs | `host_git.run_confined` (Landlock, sans réseau), lectures comprises. `host_git.run` (réglages de commande désactivés, pas de configuration globale) n'est utilisé que dans les dépôts que Haskap a créés : clones gérés, copies propres et le magasin de commits |
| Vérifications dans le navigateur : l'application, sa préparation, Chrome | oui | bubblewrap sans réseau, hormis son propre loopback (`--unshare-net`) |
| Claude Code, Codex, Kimi Code CLI, GitHub Copilot CLI | sortie du modèle | chacun dans son propre bac à sable bubblewrap (`--unshare-pid --unshare-ipc --die-with-parent --new-session`, répertoire personnel caché), sans Landlock ni seccomp, sur le réseau de l'ordinateur (GLM : uniquement `api.z.ai`) |
| Une entrée du catalogue | oui | sa propre prison, lancée par le broker d'entrées de l'exécution hors du bac à sable de l'exécution, avec la vérification des commandes risquées et le proxy de modèles ([Les entrées du catalogue s'exécutent sous les mêmes contrôles](#ce-qui-est-imposé)) |
| Une étape Git (push, pull request, fusion) | non | votre compte ; il détient le jeton GitHub |
| Le SDK OpenHands dans une exécution | l'espace de travail | ses mécanismes de plugins et de découverte sont désactivés ; son terminal tmux est remplacé par le terminal confiné |
| Setup : uv, les runtimes épinglés, Chrome via `sudo apt-get` | non (empreintes épinglées) | votre shell, quand vous lancez `./setup.sh` |
| Le serveur de l'interface, la démo | non | votre compte |

### Portée des enregistrements

Avant qu'un bac à sable ne démarre, son superviseur décide à quels
enregistrements sauvegardés la commande se rapporte
(`harness/runtime/record_scope.py`). Le bac à sable montre une vue du dossier
des tickets qui ne contient que ceux-là :

| Commande | Dossier des tickets à l'intérieur | Dossier des exécutions à l'intérieur | Espaces de travail partagés à l'intérieur |
|---|---|---|---|
| un tour de conversation | sa propre transcription, ses réponses diffusées en continu et ses pièces jointes ; sa tâche, s'il en a une | sa propre exécution de spécification | son dépôt cible (ou nouveau projet), en lecture seule |
| une exécution | la tâche à partir de laquelle elle a été lancée, la conversation qui l'a rédigée et ses pièces jointes, en lecture seule | sa propre exécution | son dépôt cible, en lecture seule ; sa copie de travail, ses worktrees et son dossier d'instantanés, en écriture |
| une reprise | la tâche que son origine a enregistrée, avec cette conversation et ses pièces jointes, en lecture seule | sa propre exécution ; les exécutions qu'elle poursuit, en lecture seule | comme une exécution, dans la copie de travail qu'utilisait son origine |
| `sandbox-check` et les vérifications de la cible | rien | rien | le dépôt cible, en lecture seule |

Les copies de travail, worktrees, instantanés de revue, nouveaux projets et
clones gérés de toute autre exécution sont cachés.

**Ce que le lecteur d'enregistrements montre à chaque agent.** Dans sa propre
exécution, un agent ne lit les enregistrements que par l'outil en lecture seule
`run_records` (`harness/context/records_tool.py`), à partir d'une liste
d'autorisation. Chaque portée dépend du rôle de l'appelant :

* Un agent qui écrit la modification (tout le monde sauf un relecteur,
  l'Evaluator et leurs auxiliaires) ne lit jamais les enregistrements propres
  aux relecteurs ou à l'Evaluator : leurs recherches, leurs réponses, leurs
  verdicts de revue et les enregistrements de leurs auxiliaires apparaissent
  comme une ligne masquée. Le producteur d'une boucle lit toutefois les scores
  et les preuves de l'Evaluator dans l'état de la boucle, qui constituent le
  retour de la boucle.
* Un relecteur sécurité ou architecture lit ses propres enregistrements et ceux de ses auxiliaires, jamais
  ceux de l'autre revue ni ceux de l'Evaluator.
* L'Evaluator les lit tous, sauf dans une évaluation de confirmation (Refine
  contre la confirmation d'une grille d'évaluation), qui ne reçoit pas `run_records` et reçoit un brief sans
  les scores antérieurs.

Ces règles décident de ce que renvoie l'outil. Comme le masquage de la revue,
elles ne constituent pas une frontière de lecture (Landlock limite les écritures, pas les lectures). À l'intérieur, une recherche par identifiant (une conversation, une
pièce jointe) est aussi vérifiée par rapport à la liste de la commande : un
identifiant connu ou deviné est refusé et enregistré dans le
`record_refusals.jsonl` de l'exécution. Ce qu'un tour écrit et qui nécessite le
dossier entier (le numéro de série d'une nouvelle tâche, la transcription
vérifiée) est fait par le superviseur hors du bac à sable. L'historique de
l'interface, hors de tout bac à sable et derrière la session du propriétaire,
liste toujours toutes les conversations.

**Contexte de projet.** Un tour de conversation ne peut ouvrir ni l'index du
projet ni une autre conversation. Son superviseur répond hors du bac à sable aux
demandes de [contexte de projet](../../guides/workflows.md#project-context) du tour,
uniquement pour la conversation du tour, et vérifie à ce moment-là que la
conversation et chaque source sont dans le même projet, pas dans Trash (la
corbeille), pas supprimées et toujours partagées. Un tour ne peut désigner ni
une autre conversation ni un autre projet. Les éléments sont du texte cité dont
les secrets ont été retirés. Ils ne donnent aucune permission : les outils, les
fournisseurs, les dépenses, la recherche web, les approbations et
l'autorisation Git sont décidés par du code qui ne les lit pas.

### Fichiers protégés

Les fichiers et dossiers que la tâche liste sous *Protected files* (fichiers
protégés) sont montés en lecture seule dans chaque espace de travail où ils
apparaissent (worktrees des constructeurs et des auxiliaires, celui de
l'ingénieur de test, instantanés des relecteurs, arborescences dans lesquelles
s'exécutent les vérifications du candidat) avant que le shell d'un agent, son
éditeur de fichiers ou une vérification n'y démarre. Les dossiers au-dessus
d'un chemin protégé deviennent des points de montage, si bien qu'ils ne peuvent
pas être renommés. Aucun processus ne peut modifier, tronquer, remplacer,
renommer ou supprimer un fichier protégé : l'écriture échoue avec « Read-only
file system » ou « Device or resource busy ». Les montages sont faits de
l'extérieur par le superviseur du bac à sable ; aucun processus à l'intérieur
n'a les droits de les faire ou de les défaire
(`harness/runtime/protected_fs.py`, `protect_mounts.py`). Là où ils ne peuvent
pas être faits, l'agent n'est pas démarré. Le bac à sable peut montrer un même
dossier de l'hôte à deux chemins (un dossier de données atteint par un lien
symbolique que le bac à sable ne montre pas est monté tel qu'écrit et tel que
résolu). Le superviseur monte alors le fichier en lecture seule à chaque
chemin : il les trouve par numéro de périphérique et d'inode, pas par nom. Dans
un workflow en boucle, les fichiers et les tests de l'évaluateur ainsi que la
grille d'évaluation sont eux aussi des entrées protégées.

Les refus du contrôle des chemins et la vérification finale `protected_files`
(qui refuse un candidat dont le diff touche un chemin protégé) restent en place
comme garde-fous. L'**Activity** de l'exécution montre chaque tentative en
termes simples.

Limites : le superviseur doit être autorisé à rejoindre les espaces de noms du
bac à sable (une politique de l'hôte qui l'interdit empêche de démarrer les
agents d'une tâche qui a des fichiers protégés) ; un renommage à travers l'un de
ces points de montage échoue avec EXDEV, si bien que `mv` et `git mv` vers le
dossier d'un fichier protégé copient ou échouent ; un chemin protégé qui est un
lien symbolique protège sa cible, mais le lien peut être remplacé (la
vérification finale le détecte) ; et la copie jetable de l'application
qu'utilisent les vérifications dans le navigateur n'est pas couverte. Les
fichiers de verrouillage, les fichiers de CI et les autres chemins de la liste
de refus ne sont pas en lecture seule dans un espace de travail : le contrôle
des chemins refuse un appel d'outil qui en nomme un, et la vérification finale
`denylist_paths` refuse un candidat qui en modifie un. Une modification que git
enregistre sans modification sur le disque (par exemple
`git update-index` avec `--skip-worktree`) est refusée par la vérification
finale `protected_files`. Les masques des fichiers d'allure secrète non suivis
du dépôt cible ne couvrent que les noms de `gate.secret_paths` ; ils ne
couvrent ni un lien symbolique, ni un fichier non suivi d'un dépôt git
imbriqué, ni le checkout de Haskap lui-même quand c'est lui la cible.

### Contrôle des chemins

Le contrôle des chemins (path guard, `harness/runtime/pathguard.py`) est un
hook sur chaque appel d'outil. Pour un relecteur, un rôle en lecture seule et
un auxiliaire doté de permissions de lecteur ou de relecteur, il refuse les
appels qui nomment un chemin hors de l'espace de travail propre à l'agent. Il
ne cantonne pas un constructeur ni l'auxiliaire d'un constructeur à son
worktree : Landlock limite l'endroit où ils peuvent écrire, pas ce qu'ils
peuvent nommer ou lire. Pour tout agent, il refuse les appels qui nomment un
chemin de la liste de refus (configuration de CI, manifestes de déploiement,
secrets, fichiers de verrouillage, le propre code de décision de Haskap), et
les appels qui lisent un fichier contenant des identifiants
(`gate.secret_paths` dans `config/pipeline.yaml` : `.env*`, clés, certificats,
`*.tfvars`, dossiers `secrets/` et autres du même genre). Un agent peut lire
les workflows de CI, les Dockerfiles et les définitions de déploiement. Chaque
décision est une ligne du `hooks.jsonl` de l'exécution. L'exécuteur de hooks du
SDK échoue en position ouverte, donc la barrière (gate) revérifie la liste de
refus sur le diff final.

### L'environnement Python de l'exécution

Chaque exécution a son propre environnement Python, créé avec le uv épinglé
dans `haskap-data/run-envs/<run>/` (une reprise continue dans celui de sa
première exécution). Seul le bac à sable de cette exécution le monte
(`harness/runtime/run_python.py`). Les agents dotés d'un terminal l'ont en tête
de leur PATH et peuvent y installer des paquets (`uv pip install`, ou `pip`,
qui y est le pip de uv). Haskap y installe ce qu'une arborescence déclare avant
le premier agent et avant les vérifications de chaque candidat, de façon
confinée comme toute autre exécution du code de la cible. Chaque candidat a son
propre environnement (`run-envs/<run>/candidates/<candidate>/venv`), si bien
que des candidats construits en même temps ne peuvent pas modifier les paquets
les uns des autres. Les vérifications voient leur environnement en lecture
seule, et chaque vérification enregistre l'environnement sur lequel elle a
tourné. Un fichier de verrouillage Python présent dans l'arborescence est
installé à ses versions exactes ; lors d'une passation, Haskap reconstruit
l'environnement du candidat transmis à partir de son arborescence et bloque sur
une dépendance utilisée mais non déclarée, ou déclarée mais non installée.
Supprimez `run-envs/<run>` pour récupérer l'espace une fois l'exécution
terminée.

### Vérifications dans le navigateur

L'application testée et un Chrome headless s'exécutent ensemble dans un bac à
sable bubblewrap sans réseau, hormis leur propre loopback (`--unshare-net`),
lancé par le superviseur de l'exécution hors du bac à sable de l'exécution. Le
navigateur démarre avec un profil vide, et un filtre de requêtes enregistre
tout ce que la page a tenté de charger depuis ailleurs. Les commandes de
lancement ne s'exécutent que dans ce bac à sable, sur une copie du candidat,
sur des ports choisis par Haskap. À la fin de la session, le groupe de
processus de chaque service est arrêté, puis chaque autre processus dont il est
établi qu'il appartient à la session (lancé depuis celle-ci, ou porteur de son
jeton). Chaque signal passe par un pidfd ouvert avant la vérification du
processus (celui d'un service, à son démarrage), si bien qu'un processus qui a
hérité d'un pid réutilisé n'est jamais signalé.
Tout ce qui reste dans l'espace de noms PID du bac à sable se termine avec
l'espace de noms.

Une préparation Node qui installe ce que son fichier de verrouillage épingle
n'atteint les paquets npm que pendant cette étape, via un relais situé hors du
bac à sable (`harness/specialists/deps.py`). Le relais répond aux requêtes de
paquets et de tarballs depuis le cache de l'ordinateur d'exécution, récupère ce
qui manque auprès d'un unique registre amont, et ne transmet aucun en-tête
envoyé par le client. npm s'exécute avec des configurations utilisateur et
globale vides et les scripts d'installation désactivés, et vérifie chaque
tarball par rapport au hash d'intégrité du fichier de verrouillage. pnpm est la
version épinglée, lancée avec
`--ignore-scripts --ignore-pnpmfile` ; il installe la version 9.0 du format de
fichier de verrouillage, et un fichier de verrouillage plus ancien ou une
organisation en workspace qui installerait autre chose que ce qui est déclaré
est refusé, avec une explication, avant que quoi que ce soit ne s'exécute.

### Durée de vie des processus

Tout ce qui se trouve dans le bac à sable d'une exécution se termine avec
l'exécution : l'espace de noms PID du bac à sable meurt avec son superviseur. Le
groupe de processus d'une vérification, et tout processus qui porte son jeton,
est tué à la fin de la vérification. Une vérification et git confiné se
terminent aussi, avec tout ce qu'ils ont lancé, dès que le processus qui les a
lancés a disparu (`confine.py --parent`). Les tâches d'arrière-plan du terminal
d'un agent se terminent quand son shell se termine. Le bac à sable d'un runtime
de fournisseur meurt avec le processus qui l'a lancé.

**Stop** (arrêter) envoie SIGTERM à une exécution, pour qu'elle puisse écrire
son enregistrement, et tue ce qui tourne encore cinq minutes plus tard. Une
exécution survit à l'interface qui l'a lancée. L'interface enregistre
l'identité de processus de chaque exécution (pid, heure de démarrage de ce pid
selon le noyau, identifiant de démarrage (boot id) et un jeton que seul ce
processus détient) et maintient un verrou dessus
(`harness/runtime/run_control.py`) ; une interface ultérieure reprend le
contrôle d'une exécution dont l'interface a disparu (`control_reattached`), et
une exécution dont le processus a disparu sans son `run_end` est enregistrée
comme `run_orphaned` et se voit proposer **Resume** (reprendre). Une
exécution, une reprise ou une continuation lancée par l'interface tourne sous
un processus gardien (`harness/runtime/run_keeper.py`). Le gardien dirige la
session propre de l'exécution et en est le child subreaper, si bien que chaque
processus de l'exécution reste son descendant. Quand l'exécution se termine, le
gardien termine ce que l'exécution a laissé. Tant que l'exécution est en vie,
le gardien écrit une liste des processus de l'exécution (pid et heure de
démarrage) quand la liste change, vérifiée toutes les demi-secondes. Si le
gardien lui-même est tué, une interface ultérieure utilise cette liste et la
session enregistrée pour terminer ce qui reste. Un processus démarré moins
d'une demi-seconde avant cela, ou n'importe quel processus quand la liste est
absente ou endommagée, n'est pas signalé. Un processus qu'aucun enregistrement
ne prouve appartenir à l'exécution n'est pas signalé. Un tour de conversation
et une étape Git ont un enregistrement de contrôle mais pas de gardien. Un
brouillon de message de commit n'a ni l'un ni l'autre ; il se termine avec
l'interface qui l'a lancé. Haskap n'envoie un signal au processus d'une
exécution qu'après avoir vérifié l'identité du processus par un pidfd. Sur un
noyau sans signaux de groupe par pidfd, il signale le groupe par son numéro
uniquement tant que le processus vérifié tourne encore.
L'interface récupère (reap) les enfants qu'elle lance dès qu'ils se terminent
(`harness/runtime/child_reaper.py`).

## Permissions réseau

### Le réseau selon le processus

Chaque processus que Haskap lance sur du code auquel il ne fait pas confiance
reçoit une permission parmi un ensemble fixe, déterminée par la nature du
processus (`harness/runtime/untrusted.py`, `NETWORK` et `permissions()`).
L'endroit où il s'exécute ne lui donne rien de plus.

* **none** : aucun socket internet (ni TCP, ni UDP, ni raw), et des sockets
  Unix uniquement dans ses propres emplacements.
* **registries** : les registres de paquets, par nom, via le proxy à liste
  d'autorisation de Haskap (`terminal_net.AllowListProxy`) : PyPI et
  `files.pythonhosted.org`, le registre npm, et les index que nomment
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` et
  `UV_DEFAULT_INDEX`. Un index configuré sur loopback est joint directement, et
  sur loopback le processus joint ce sur quoi il écoute lui-même. Pas d'UDP ni
  de DNS propre : le proxy résout les noms des registres.
* **browser-app** : un espace de noms réseau qui lui est propre : l'application
  et Chrome sur leur propre loopback, et, pour une préparation Node, le relais
  npm sur un socket Unix.
* **app** : uniquement les adresses données d'une application que Haskap a
  lancée sur cet ordinateur (`terminal_net.TARGETS`, liste d'autorisation app
  de `confine_net`) ; toute autre adresse est refusée, et sans adresse donnée
  il n'atteint rien. L'agent Attacker du workflow Test security reçoit ce mode,
  dans un espace de noms réseau scellé (voir « La cible scellée » ci-dessous)
  qui en fait toute la portée du terminal. Comme un processus du bac à sable
  d'exécution ne peut pas rejoindre un espace de noms, le shell de ce terminal
  s'exécute côté superviseur (le broker de l'exécution), dans un bac à sable et
  rattaché à l'espace de noms scellé.
* **open** : le réseau du bac à sable de l'exécution, avec les limites
  ci-dessous. Seul le terminal d'un agent dont le réglage **Downloads**
  effectif est **Open** le reçoit.
* **loopback** : uniquement les ports loopback sur lesquels écoute sa propre
  arborescence de processus (il peut écouter sur loopback, et ses processus
  auxiliaires peuvent s'y parler) ; aucune adresse internet, aucune adresse du
  réseau local, aucun autre service de cet ordinateur. Seul le serveur de
  modèle d'un modèle local que Haskap exécute le reçoit
  (`harness/local_llm/server.py`) ; ce serveur n'écrit en outre que dans son
  dossier temporaire, ne lit rien de Haskap hormis les dossiers de son runtime
  et de son modèle, et s'exécute dans un scope systemd limité à la mémoire du
  modèle. Le proxy de modèles de Haskap est son seul client : chaque requête
  passe toujours par les limites et les enregistrements du proxy.

| Ce qui s'exécute | Permission |
|---|---|
| La suite de tests de la cible, le témoin d'un relecteur, et les ré-exécutions de l'un ou de l'autre par Haskap (efficacité, preuves, mesure, exhaustivité, rapport de tests) | registries |
| Les installations par Haskap de ce qu'une arborescence déclare | registries |
| La création de l'environnement Python de l'exécution, le `--version` d'un runner, la lecture d'une pièce jointe | none |
| Les exemples de la documentation et les `--help` documentés | none |
| git dans une copie de travail (et tout filtre qu'il nomme), l'éditeur de fichiers, le lecteur d'archives | none |
| Vérifications dans le navigateur | browser-app |
| Le terminal d'un agent | none (Downloads Offline), registries (Downloads Registries only), open (Downloads Open) |

Le réglage de recherche web de l'exécution ne décide d'aucune de ces lignes :
la recherche web et le lecteur de pages sont des outils propres à Haskap
([research.md](../../guides/research.md#who-may-search)), et seul **Downloads** ouvre le
terminal d'un agent. Désactivée, la recherche web ne retire aucune installation
ni aucune vérification dans le navigateur ; activée, elle ne donne rien de plus
à aucune vérification ni à aucun terminal. Aucune liste d'autorisation ne
contient un fournisseur de modèles ou un fournisseur de recherche, et aucune
vérification ne reçoit de clé de fournisseur ni de secret de session. Une
adresse de métadonnées cloud (`169.254.169.254`, `169.254.170.2`,
`fd00:ec2::254`, `100.100.100.200`) est refusée dans tous les modes, y compris
pour un terminal open. Un démarrage qui ne nomme aucun réseau, ou un type de
processus pour lequel Haskap n'a pas d'entrée, est refusé avant que quoi que ce
soit ne s'exécute.

Une connexion refusée est signalée sur la sortie d'erreur du processus
lui-même, une fois par adresse, par exemple : `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`. Le démarrage d'une exécution enregistre la
table et les registres qu'elle atteint (`run_start.network`,
`run_start.network_hosts`), relus à chaque démarrage, y compris celui d'une
reprise. Chaque appel d'agent enregistre le mode de son terminal et ce qu'il
autorise (`role_started.terminal_network`, `terminal_hosts`,
`terminal_private_hosts`, `terminal_notes`).

Les requêtes de modèle ne passent pas par un terminal. Les requêtes sur une API
payante passent par le proxy de sortie, qui détient la clé. Les runtimes
d'abonnement appellent leur fournisseur directement depuis leur propre bac à
sable ([Identifiants](#identifiants)).

### La cible scellée

Test security teste la copie d'une application que Haskap lance sur cet
ordinateur. Il exécute cette copie, ainsi que les terminaux des agents de test,
dans un espace de noms réseau scellé : un espace de noms réseau privé par
exécution (`harness/runtime/sealed_net.py`). Comme un processus du bac à sable
propre à une exécution ne peut ni créer ni rejoindre un espace de noms, celui-ci
est créé côté superviseur, et les shells qui le rejoignent s'y exécutent aussi :
l'application lancée (par l'unique chemin de lancement d'application
qu'utilise la validation dans le navigateur), le processus confiné de chaque
ré-exécution de preuve, et le terminal en direct de chaque Attacker sont lancés
par le broker de l'exécution, dans un bac à sable et rattachés à cet unique
espace de noms.

Ce que permet la cible scellée : l'application lancée se lie à son loopback, et
un terminal de test (ou une preuve) atteint l'adresse de cette application.
Rien d'autre n'est joignable, ni depuis un terminal ni depuis l'application
elle-même :

* pas d'internet : l'espace de noms n'a aucune route hors du loopback, donc un
  hôte public est refusé avant qu'un seul paquet ne soit envoyé ;
* pas de loopback de l'hôte : les propres services de Haskap (l'interface et ses
  ports) et tout autre service sur le loopback de cet ordinateur sont dans un
  autre espace de noms, donc injoignables ;
* pas de réseau local, pas de DNS, et pas d'adresse de métadonnées cloud ;
* un second port dans l'espace de noms, autre que celui de l'application, est
  refusé par la règle app (défense en profondeur : l'espace de noms seul
  laisserait ses membres se joindre entre eux, donc le terminal s'exécute aussi
  en mode app, liste d'autorisation app de `confine_net`, qui n'autorise que
  l'adresse de l'application lancée).

Pourquoi : les agents de test envoient des entrées arbitraires à une
application dont on cherche les faiblesses. L'espace de noms scellé garantit
que, quoi qu'ils fassent, eux ou l'application, rien ne peut atteindre un
tiers, les autres services de la personne, ni Haskap lui-même : il n'y a rien à
atteindre que la copie lancée. Le shell du terminal d'un Attacker reçoit aussi
l'isolation du système de fichiers propre à l'exécution (sa copie de travail en
lecture seule, les données de Haskap et le dossier personnel cachés, écriture
uniquement dans son dossier temporaire), le même bac à sable bubblewrap que
celui de l'application lancée, si bien qu'il ne peut pas plus que l'application
lire les dossiers de données ou les secrets du dossier personnel. Si l'espace de
noms ne peut pas être créé ou rejoint, l'étape est refusée comme bloquante
plutôt qu'exécutée sans confinement. Le démontage termine chaque shell,
l'application et l'espace de noms, sans laisser de processus, d'espace de noms
ni de thread.

Un Attacker lit le code de l'application et sonde en direct la copie lancée
depuis son terminal ; il ne modifie aucun fichier. Haskap ré-exécute chaque
preuve qu'il renvoie contre une nouvelle copie scellée, la vérité de terrain
qui décide quelles découvertes sont retenues.

### Terminaux des agents

* **none** : un agent dont le **Downloads** effectif est **Offline**.
* **registries** : un agent dont le **Downloads** effectif est **Registries only**,
  quels que soient son **Web access**, la recherche web de l'exécution et ce que
  Settings autorise, ainsi qu'un terminal qu'aucun appel décidé n'a configuré
  (l'enregistrement de son appel l'indique). Les installations `pip`, `uv` et
  `npm` fonctionnent ; un `curl` vers une page web ne fonctionne pas, pas plus
  qu'une connexion à un autre programme de cet ordinateur.
* **open** : un agent dont le **Downloads** effectif est **Open** dans cette étape
  (`terminal_net.decide`, `network_of` ; c'est la copie d'exécution d'un agent personnalisé qui est lue).
  L'exécution garde la valeur qu'elle avait au moment de Start. `pip`, `git` et `curl` fonctionnent, UDP aussi. C'est conforme à sa politique ; ce n'est pas une
  frontière de sortie. Sur loopback, il n'atteint toujours que ce sur quoi ses
  propres processus écoutent, ainsi que le port 53 sur toute adresse loopback
  (résolution de noms), et des sockets Unix seulement dans ses propres
  emplacements et le dossier du résolveur système, donc jamais
  l'orchestrateur de Haskap, le proxy de modèles ni les sockets de Haskap. Les
  sockets raw, SCTP et UDP-Lite sont refusés.

Le terminal d'un auxiliaire n'obtient jamais plus que celui de son agent
principal. Dans tous les modes, un serveur lancé par le terminal n'écoute que
sur loopback. Un socket UDP peut toutefois se lier au port 0 sur n'importe
quelle adresse.

### Ce que le noyau impose

`harness/runtime/confine_net.py` installe un filtre seccomp sur l'arborescence
de processus et fait tourner un superviseur hors de celle-ci :

* Le superviseur décide de chaque `connect`, `bind` et `listen`. Il copie le
  socket et l'adresse et effectue lui-même l'appel sur sa copie, si bien qu'un
  thread qui modifie l'adresse après la vérification n'y gagne rien.
* Pour un processus limité aux registres, une connexion internet n'est établie
  que vers l'adresse et le port exacts du proxy, ou vers une adresse loopback
  où chaque socket en écoute susceptible de la prendre appartient à un
  processus de ce terminal ou de cette vérification. Pas vers un autre port loopback, le résolveur local (`127.0.0.53`), les propres services de Haskap, les
  serveurs d'un autre agent, ni une adresse privée, link-local, CGNAT ou
  publique. Un processus sans réseau n'établit aucune connexion internet.
* Un `bind` sur `0.0.0.0` ou `::` est fait sur loopback à la place, si bien
  qu'une application fonctionne via `127.0.0.1` et `localhost` et qu'aucun autre
  ordinateur ne l'atteint. Un `bind` sur une adresse LAN ou publique de cet
  ordinateur est refusé (EACCES).
* Un socket Unix n'est connecté que si son fichier se trouve sous un
  emplacement où le processus peut écrire. Le superviseur ouvre le fichier et
  se connecte par ce fichier ouvert, si bien qu'un chemin modifié après la
  vérification n'atteint rien d'autre.
* Processus limités aux registres et sans réseau : pas d'UDP, de raw ni
  d'autres familles de sockets, pas de sockets Unix datagramme, netlink
  uniquement pour les informations de routage. Dans tous les modes : pas
  d'io_uring et pas de TCP Fast Open.
* Les réglages de proxy sont définis par Haskap et ceux qui sont hérités sont
  abandonnés. Un processus qui les supprime, ou les pointe vers un autre proxy,
  n'atteint rien de plus : c'est le filtre, et non le réglage, qui fait
  frontière.
* Si le superviseur échoue, l'appel est refusé. Si le superviseur est tué, le
  shell disparaît avec lui. Sans notification utilisateur seccomp, le
  processus ne démarre pas ; il ne bascule jamais en mode ouvert.

### Ce que le proxy à liste d'autorisation impose

`terminal_net.AllowListProxy`, dans l'orchestrateur, sert les terminaux et les
vérifications limités aux registres :

* La cible du `CONNECT`, ou l'hôte d'une requête HTTP en clair, est comparé par
  nom à la liste d'autorisation après normalisation (casse, un point final,
  IDNA). Un littéral d'adresse, sous quelque forme que ce soit, est refusé sauf
  si un index configuré est désigné par ce littéral.
* Le proxy résout le nom une seule fois et le refuse si l'une des adresses est
  loopback, privée, link-local, CGNAT, multicast, réservée ou non spécifiée. Il
  se connecte à l'adresse qu'il a vérifiée, si bien que le DNS rebinding ne
  rapporte rien. Un miroir d'entreprise à une adresse privée n'est joint que si
  `HASKAP_PRIVATE_INDEXES` le nomme.
* Port 443 pour les registres publics ; pour un index configuré, le port que
  nomme son URL.
* Un tunnel doit transporter du TLS dont le ClientHello nomme l'hôte du tunnel
  (SNI) exactement une fois et ne demande pas de ClientHello chiffré (ECH ou
  ESNI). Sinon, le proxy ferme le tunnel et le registre ne reçoit rien. Cela
  empêche le domain fronting par SNI.
* Une redirection est renvoyée au client, jamais suivie.

### Ce qui n'est pas garanti

* Dans un tunnel, seul le premier ClientHello est lu. Haskap ne déchiffre pas
  le TLS, donc un CDN qui route selon l'en-tête HTTP `Host` chiffré peut
  toujours servir un autre de ses sites. C'est le client, et non le proxy, qui
  vérifie le certificat du serveur.
* Un registre autorisé peut servir n'importe quel paquet qu'il héberge, et une
  installation exécute le propre code du paquet dans le processus confiné.
* Le serveur loopback d'un agent est protégé des terminaux des autres agents,
  pas des programmes situés hors du confinement de Haskap sur le même
  ordinateur.
* La propriété du loopback est vérifiée au moment du `connect` : un socket
  transmis à un autre processus, ou un port partagé avec `SO_REUSEPORT` après
  la vérification, n'est pas distingué.
* Un socket Unix que quelque chose d'autre crée sous les propres emplacements
  du processus est joignable.
* Dans un terminal open, les datagrammes UDP ne sont pas vérifiés (`sendto`
  n'a pas besoin de `connect`), et les adresses privées et LAN sont joignables.
  Le service d'un autre programme lié à toutes les interfaces est joignable via
  l'adresse réseau de cet ordinateur.
* La recherche d'une interface par son nom (`if_nametoindex`, un littéral IPv6
  avec portée) nécessite un socket datagramme et échoue dans les processus
  limités aux registres et sans réseau.

### Crews

Crews ([crews.md](../../guides/crews.md), `harness/crews/`) est désactivé tant que le propriétaire ne l'active pas, ce qui
exige le mot de passe du propriétaire et un code envoyé par e-mail à l'adresse du propriétaire (la même vérification que pour un
changement de mot de passe ; un code demandé pour l'un n'est jamais accepté pour l'autre). Haskap écoute alors
avec Iroh (QUIC avec TLS 1.3, chaque Haskap étant identifié par une clé Ed25519 conservée dans le dossier
des réglages, en mode 600, que chaque bac à sable cache). Rien de ce que lance une exécution ne peut l'atteindre.

* **Qui peut se connecter.** Chaque requête d'une connexion est vérifiée par rapport à la clé qui l'a émise
  (`node.authorize`) : une personne que le propriétaire a ajoutée (« trusted ») ; pour un crew, son hôte sur le
  Haskap d'un membre et ses membres sur celui de l'hôte (« crew »), ou quelqu'un qu'une personne de confiance a présenté à un
  crew ; ou, uniquement tant qu'un lien est ouvert ou qu'un ajout est en cours, les messages d'ajout et
  rien d'autre. La connexion de toute autre clé est fermée avant qu'un message ne soit lu. Retirer une
  personne de vos personnes ne laisse que les crews que vous partagez ; quelqu'un qui a été retiré d'un crew, ou qui
  l'a quitté, ou dont le crew a pris fin, n'est plus admis pour ce crew, et le Haskap d'un membre qui est parti
  n'accepte plus rien de ce crew, même avant que son hôte ne l'apprenne.
* **Ajouter une personne.** Un lien porte un secret à usage unique de 128 bits et cesse de fonctionner après 10
  minutes ou une utilisation ; le secret est comparé en temps constant, et une clé qui en envoie cinq faux
  en une heure est refusée pour le reste de cette heure. Les deux personnes comparent six emoji dérivés des
  deux clés et du secret (36 bits) avant que l'une n'ajoute l'autre, si bien que quiconque aurait modifié le
  lien en chemin est repéré.
  Les emoji incluent aussi une valeur aléatoire de chaque Haskap : le Haskap qui rejoint n'envoie d'abord qu'un hachage de sa valeur (un engagement) et ne la révèle qu'après avoir reçu celle de l'invitant, qui la vérifie par rapport à l'engagement (`harness/crews/invite.py`). Aucune des deux valeurs ne peut être choisie une fois celle de l'autre connue, donc quelqu'un placé au milieu ne peut pas chercher une clé ou une valeur qui rende identiques les emoji des deux côtés : il n'a qu'une chance sur 2^36. Les deux Haskap doivent avoir cette version (les liens sont en version 2) ; un Haskap plus ancien est refusé avec un message demandant de le mettre à jour.
* **Ce qui transite.** Les messages sont du JSON préfixé par sa longueur, de 2 Mio au plus, aux champs vérifiés ; un
  fichier joint fait au plus 512 Mio et est vérifié par rapport à son SHA-256 ; seuls la copie d'une étape et
  son résultat peuvent en porter un, au plus deux à la fois depuis un même Haskap (huit en tout), et seulement
  s'il reste 1 Gio libre sur le disque. Le Haskap d'un membre garde au plus 20 étapes d'un crew
  en attente de décision, et supprime les copies d'une étape terminée après une heure et son enregistrement
  après une semaine. Seul le Haskap de l'hôte
  envoie la conversation d'un crew, et le Haskap d'un membre ne l'accepte que de cet hôte. Le
  message d'un membre est présenté sur le Haskap de l'hôte comme le sien (marqué de sa clé et de son nom), et Haskap
  est informé de qui l'a dit. Aucune clé, session de connexion, aucun abonnement ni fichier du propriétaire ne va à un
  coéquipier. Ce que le Haskap d'un coéquipier dit pouvoir exécuter n'atteint le planificateur que sous la forme de noms des
  formes qu'ont une entrée du catalogue et une connexion ; un refus renvoyé ne porte ses mots que pour
  un refus (non autorisé, mal formé), jamais le texte d'une erreur, qui peut nommer des fichiers de cet
  ordinateur ; et le refus d'un autre Haskap est affiché marqué comme le sien, sur une ligne.
* **L'étape d'un coéquipier.** Une étape proposée au Haskap d'un membre ne provient que de l'hôte de ce crew,
  avec des champs vérifiés et une copie de la copie de travail de l'exécution sous forme d'une archive tar de fichiers ordinaires et de dossiers
  (jamais `.git`, un lien ou un fichier spécial ; chaque chemin est vérifié avant d'être écrit, 50 000 fichiers
  au plus). Elle s'y exécute comme toute exécution, dans le bac à sable de ce Haskap, sur les propres
  connexions de cette personne. Une entrée qui demande à être confirmée avant de s'exécuter n'est jamais lancée sans la
  confirmation de la personne, quel que soit son réglage Crew work. Sur le Haskap de l'hôte, un résultat n'est accepté
  que du Haskap auquel l'étape a été proposée, et seulement le premier. Sa modification est un patch Git
  vérifié avant que `git apply` ne s'exécute (confiné, comme tout appel Git d'une exécution) : pas de chemin absolu, pas de
  `..`, rien dans `.git`, aucun lien créé. Ses sorties sont des fichiers ordinaires aux noms vérifiés, puis
  les vérifications de Haskap contrôlent l'étape comme elles contrôlent n'importe quelle étape.
* **Installer pour l'étape d'un coéquipier.** Une étape proposée au Haskap d'un membre dont l'entrée n'y est pas
  installée n'installe jamais rien d'elle-même : la personne choisit **Install and run** (installer et exécuter, ou
  **Yes, and install**), sauf si elle a activé **Install what this crew's steps need** pour ce
  crew, désactivé par défaut. Dans les deux cas, c'est l'installation propre au Catalog d'une entrée du catalogue (les mêmes
  vérifications, le même installateur), jamais quoi que ce soit envoyé par l'hôte ; une licence, une connexion à un compte ou la
  confirmation d'une entrée demandent toujours l'avis de la personne. Une étape qui attend trop longtemps son responsable ne s'exécute sur le
  Haskap de l'hôte que par la propre exécution de l'hôte, comme n'importe laquelle de ses étapes (son propre bac à sable et ses propres connexions).
  Un agent de code qui en remplace un autre (la règle par défaut du crew, pour que personne n'ait à installer) est une
  entrée du catalogue déjà installée sur le Haskap de ce membre, choisie parmi ce que son Haskap a déclaré
  avoir, et lui est proposé comme n'importe quelle étape : son Haskap vérifie l'offre et l'exécute sous son propre
  Crew work, son mode d'approbation et ses connexions.
* **L'agent d'un coéquipier.** La définition d'un agent enregistré accompagne la conversation du crew pour que ses
  membres puissent faire **Save a copy** (enregistrer une copie) ; la copie est importée comme tout fichier d'agent
  (`custom.import_agent`), si bien qu'elle n'obtient ni contexte de projet, ni Web access, ni chaîne de modèles, ni
  autorisation.
* **Relais.** Quand deux Haskap ne peuvent pas se joindre directement, les relais publics de n0 transportent le
  trafic chiffré ; ils voient les deux clés ainsi que la taille et le rythme du trafic, pas son contenu.

## Identifiants

**Clés des fournisseurs.** Les requêtes vers les API payantes passent par le
proxy de sortie (`harness/runtime/proxy.py`), qui détient les clés. Un agent
reçoit une autorisation (grant) par exécution qui ne signifie rien hors du
processus qui l'a émise. Chaque requête que le proxy transmet est journalisée
dans `proxy.jsonl` et rapprochée des spans de l'exécution. Le travail lancé
depuis la page utilise la clé enregistrée dans **Settings > Models**
(`haskap-data/config/provider-keys.json`, mode 600, caché du bac à sable),
jamais une clé exportée dans un shell.
La page ne reçoit jamais
une clé en retour, seulement ses premiers caractères et ses quatre derniers, et
enregistrer une clé n'envoie rien au fournisseur. Une connexion déconnectée
n'est pas réactivée par une clé exportée dans le shell tant qu'aucune clé n'est
enregistrée ou que le compte ne s'est pas reconnecté
([providers.md](../../models/providers.md)).

**Runtimes d'abonnement.** Claude Code, Codex, Kimi Code CLI et GitHub Copilot CLI s'exécutent hors du
bac à sable de l'exécution, lancés par son superviseur, chacun dans son propre
bac à sable bubblewrap avec un répertoire personnel vide. Leurs sessions de
connexion sont conservées dans des fichiers et des dossiers que chaque bac à
sable d'exécution cache, et l'exécution n'atteint un runtime que par un socket
doté d'une clé par exécution que les outils de ses agents n'ont pas. Claude
Code conserve la session de connexion Claude dans son propre dossier de
configuration ; Haskap ne la lit jamais.
Les outils propres au runtime sont désactivés : les outils du rôle sont ceux de
Haskap, servis via MCP depuis l'intérieur du bac à sable de l'exécution, par
les mêmes exécuteurs, le même contrôle des chemins et le même confinement.
Haskap écrit la configuration du runtime et ignore les instructions, hooks,
skills et plugins déposés dans son répertoire personnel ou son répertoire de
travail. La page reçoit l'e-mail, l'abonnement et l'état du compte, jamais un
jeton. Les réglages de Claude Code gérés par l'organisation s'appliquent
toujours dans le propre bac à sable de Claude Code.

**Clé GLM Coding Plan.** La clé est détenue par le superviseur de l'exécution
et donnée à un seul processus Claude Code, sous la forme `ANTHROPIC_AUTH_TOKEN`,
jamais à une exécution, à un outil ou au pont MCP. Ce processus a son propre
dossier de configuration, ne lit jamais la session de connexion Claude, et
s'exécute dans un bac à sable dont la seule sortie se connecte à `api.z.ai`.

**Jeton GitHub.** Le jeton n'est jamais visible dans un bac à sable.
**Disconnect** (déconnecter) supprime le jeton stocké et enregistre la
déconnexion, si bien que ni ce jeton ni un `GITHUB_TOKEN` exporté ne sont
réutilisés tant que vous ne vous connectez pas. Chaque détenteur revérifie
avant d'envoyer le jeton (`harness.github.auth.require_current`), si bien que
la publication, la récupération (fetch), le clonage et la liste des dépôts sont
refusés sans qu'aucune requête n'atteigne GitHub. Haskap ne révoque pas le
jeton sur GitHub ; supprimez-le dans les réglages de jetons de GitHub.

## Contrôles d'intégrité

La barrière dit si une modification a passé ses tests, ses vérifications
requises et ses revues. La validation post-exécution
(`harness/decide/postrun.py`) dit si les propres enregistrements de l'exécution
montrent qu'elle a été produite comme configuré : chaque appel de modèle
comptabilisé (autorisations, débits, journal du proxy), chaque appel d'outil
contrôlé (un enregistrement du contrôle des chemins par appel), chaque appel de
modèle avec les instructions de son rôle, chaque appel d'abonnement conforme à
l'enregistrement de son plan, chaque étape configurée et chaque règle de la
barrière présentes, et l'archive complète. Un échec est enregistré sous
`postrun_failed`.

L'exécution enregistre son résultat en dernier (`postrun_result`), lié à une
empreinte du journal d'audit qui le précède, de `spans.jsonl`, `hooks.jsonl`,
`proxy.jsonl` et
`workflow.json`, ainsi qu'à l'identité du candidat jugé par la barrière. Le résultat est l'un de quatre
états (`harness/decide/integrity.py`) :

| État | Signification |
|---|---|
| Pending (en attente) | l'exécution n'est pas terminée, ou sa validation est encore en cours |
| Passed (réussi) | aucune constatation de niveau requis, et le résultat correspond toujours aux preuves et au candidat |
| Failed (échoué) | une vérification requise a trouvé une violation |
| Indeterminate (indéterminé) | des preuves requises manquent : une vérification n'a pas pu être établie, la validation ne s'est jamais terminée, les preuves ou le candidat ont changé après elle, ou le résultat n'est lié à aucun commit ni arbre de candidat |

Seul Passed permet l'approbation et la publication, et rien ne passe outre les
autres états. Les constatations informatives (un appel refusé par le proxy de
sortie) sont affichées comme des avertissements et ne bloquent pas. Une reprise
est une nouvelle exécution avec sa propre validation. Les enregistrements ne
sont jamais réécrits : la réévaluation selon les règles actuelles est
recalculée à partir des enregistrements à chaque lecture. La façon dont
l'approbation utilise ces résultats est décrite dans
[workflows.md](../../guides/workflows.md#review-and-approval).

## Limites

### Plateformes

Vérifié sur un ordinateur : Ubuntu 26.04.1 LTS, x86_64, noyau 7.0, bubblewrap
0.11.1, Landlock ABI 8, avec la notification utilisateur seccomp et les espaces
de noms utilisateur non privilégiés. `make sandbox-check` affiche les versions
de cette machine à côté de celles qui ont été vérifiées.

Pris en charge mais non vérifié : les autres systèmes Linux x86_64, et les
systèmes Linux ARM64 (aarch64), avec un noyau 6.12 ou ultérieur (Landlock ABI 6), bubblewrap et les espaces de noms utilisateur non privilégiés. Sur un
tel hôte, un outil peut avoir besoin d'une entrée de `/etc` absente de la liste
d'autorisation ; définir
`HASKAP_SANDBOX_WHOLE_ROOT=<reason>` montre toute la racine en lecture seule, ce
qui est enregistré dans chaque exécution.

Refusé plutôt qu'exécuté avec un confinement plus faible :

* macOS et Windows : non pris en charge. Le confinement de Haskap est celui de
  Linux (Landlock, seccomp, espaces de noms).
* Les noyaux dont Landlock est en dessous de l'ABI 6 ou qui n'ont pas la
  notification utilisateur seccomp, et les hôtes qui interdisent les espaces de
  noms utilisateur non privilégiés (bubblewrap ne peut pas démarrer).
* Nix et Guix, sauf si `HASKAP_SANDBOX_WHOLE_ROOT` est défini.

Non pris en charge et non testé : WSL, les conteneurs qui exécutent Haskap, et
les architectures de processeur autres que x86-64 et ARM64. Le bac à sable contient les numéros d'appels système aarch64, mais il n'a
pas été exécuté sur ARM64.

Restrictions connues : les commandes installées par snap ne fonctionnent pas
dans une exécution, et la configuration pip et uv de l'hôte n'est pas lue.

### Git

Le git de Haskap (`harness/runtime/host_git.py`) nécessite git 2.45.1 ou
ultérieur. Il s'appuie sur des réglages qui empêchent un dépôt de désigner une
commande à exécuter :
`core.hooksPath` et un `credential.helper` vide (git 2.9),
`protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32), `core.fsmonitor=false`
lu comme désactivé (2.36), `GIT_NO_LAZY_FETCH` (2.45.0), et le refus par
upload-pack du lazy fetch avec la vérification de propriété des clones locaux
(CVE-2024-32004, 2.45.1). Un git qui annonce une version plus ancienne, ou
aucune, n'est pas exécuté : les appels git échouent avec la raison, et une
exécution est refusée lors de sa vérification de démarrage. Le git plus ancien
d'une distribution avec les correctifs rétroportés est refusé lui aussi. Le git
d'Ubuntu 26.04 (2.53) est assez récent. Là où le git de l'ordinateur est plus
ancien (Ubuntu 24.04 a la 2.43), `./setup.sh` compile git 2.53.0 depuis son
tarball source, vérifié par rapport au sha256 du `sha256sums.asc` signé de
kernel.org, dans son propre dossier sous le dossier des toolchains
(`harness/runtime/own_git.py`). Les appels git de Haskap utilisent alors ce
build, dont la version est vérifiée comme pour tout git, et les remotes https
utilisent libcurl avec les certificats d'autorité du système. Le build est
monté en lecture seule dans les bacs à sable. Sources : les notes de version de git (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1,
2.39.4) et les manuels git, git-config et git-upload-pack sur git-scm.com.

**Sous-modules.** Chaque appel git de Haskap fixe `diff.submodule=short` et
`status.submoduleSummary=false`, si bien que lire une modification ne lance
jamais git dans un sous-module, et qu'un pilote de diff ou une autre commande
que nomme la propre configuration d'un sous-module ne s'exécute pas. Un
sous-module déplacé apparaît sous la forme de ses identifiants de commit ancien
et nouveau (`tests/security/test_git_submodule_diff.py`). Les fetch de Haskap
vers ses propres dépôts utilisent `--no-recurse-submodules`, et Haskap ne
demande jamais à git de récupérer ou de mettre à jour un sous-module. Le
contenu d'un sous-module n'est ni relu ni vérifié.

**Autorisations Git.** L'empreinte d'une autorisation enregistrée n'est pas
calculée avec une clé : l'autorisation n'est protégée que par les permissions
de fichier de l'enregistrement de publication de l'exécution, hors de tout
dossier inscriptible par un agent. Les vérifications du candidat, du dépôt et du
remote sont refaites au moment où elle est exécutée.

### Autres limites

**Le bac à sable réduit le risque ; ce n'est pas une isolation absolue.** Cela
vaut aussi bien pour les agents intégrés que pour les agents personnalisés. Un
agent personnalisé ne peut pas obtenir plus d'accès que sa base, mais ses
instructions peuvent l'amener à mal utiliser cet accès, par exemple pour écrire
du mauvais code dans sa propre copie ou pour rendre un compte rendu erroné. Les
vérifications, la revue indépendante et votre approbation sont là pour cela.

**Le contrôle des chemins juge ce qu'un appel d'outil nomme, pas ce que fait un
programme.** Une fois une commande autorisée, un script qu'elle écrit ou
exécute peut calculer d'autres chemins. Landlock limite toujours l'endroit où
il peut écrire ; il ne limite pas ce qu'il peut lire.

**Le contenu récupéré n'est pas digne de confiance.** Le README d'une
dépendance ou un message d'erreur distant peut contenir des instructions. Le
contrôle des chemins et Landlock bornent ce qu'une instruction injectée peut
atteindre sur le disque. Rien ne borne ce qu'un constructeur peut être
convaincu d'écrire dans sa propre copie de travail, qui passe ensuite en revue
comme toute autre modification. Les agents signalent les tentatives d'injection
qu'ils soupçonnent, et l'interface les affiche, mais ce sont les affirmations
des agents eux-mêmes, pas un détecteur.

**Les relecteurs de deux familles de modèles sont corrélés.** Avec Anthropic et
OpenAI comme seules familles de relecture, les deux relecteurs d'un candidat
viennent de la famille qui ne l'a pas construit, donc leurs verdicts sont
corrélés. Les preuves d'un relecteur ne se reproduisent souvent pas quand
Haskap les rejoue ; la ré-exécution est un enregistrement, pas un filtre.

**Une panne de fournisseur retire des relecteurs.** Si le fournisseur de la
famille de relecture est en panne et que les modèles de secours du relecteur
sont épuisés, la revue est partielle, les vérifications finales refusent, et
l'exécution vous est remontée.

**Les plafonds de dépenses et de requêtes ont des angles morts.** Ce que Haskap
ne peut pas limiter est décrit dans
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit).

**Un arrêt attend la fin d'une suite de tests en cours.** Un arrêt pendant
l'exécution des tests d'un constructeur prend effet quand la suite se termine.

**Les verrous sont locaux.** Le contrôle des exécutions utilise `flock`, qui ne
coordonne pas deux ordinateurs partageant un même dossier d'exécutions.

**Le journal d'audit ne révèle pas les falsifications.** `spans.jsonl` est
chaîné par hachage ; `audit.jsonl` est en ajout seul avec un fsync par ligne,
ce qui survit à un plantage mais pas à une modification.

**L'usage à distance dépend de votre passerelle.** La configuration Caddy
générée sert du HTTPS avec sa propre autorité de certification et refuse les
adresses non privées après la poignée de main TLS ; le pare-feu de l'hôte est
le véritable périmètre. Une session d'appareil est un identifiant au porteur
stocké dans le navigateur concerné. Haskap n'est pas conçu pour être exposé à
internet ([remote.md](../../install/remote.md#https-gateway)).

**Les spécialistes jugent, Haskap vérifie.** Un échec dans le navigateur ne
bloque que lorsqu'une assertion que Haskap a exécutée échoue à nouveau lors du
rejeu sans le modèle. Une constatation visuelle ne bloque jamais. Un
utilisateur simulé est un modèle qui joue une personne, étiqueté comme tel ; ce
n'est pas une preuve concernant de vrais utilisateurs.

**Un seul propriétaire.** L'interface est conçue pour une seule personne. Le
code par e-mail ne vaut que ce que valent la boîte mail du propriétaire et le
compte de messagerie qui envoie les codes : protégez les deux
([access.md](../../install/access.md)).
