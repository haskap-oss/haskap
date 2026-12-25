# Modèle de sécurité

[English](../../reference/security.md) · [简体中文](../zh-CN/security.md) · [Español](../es/security.md) · [हिन्दी](../hi/security.md) · [Português (Brasil)](../pt-BR/security.md) · **Français** · [日本語](../ja/security.md) · [한국어](../ko/security.md) · [Deutsch](../de/security.md) · [עברית](../he/security.md) · [العربية](../ar/security.md) · [Bahasa Indonesia](../id/security.md) · [Русский](../ru/security.md) · [Türkçe](../tr/security.md) · [Tiếng Việt](../vi/security.md) · [Polski](../pl/security.md)

*Cette page est une traduction de [l'original anglais](../../reference/security.md) ; en cas de divergence, c'est la version anglaise qui fait foi.*

Cette page dit ce que Haskap impose, comment, et ce contre quoi il ne protège
pas. Le code fait autorité : là où cette page et le code divergent, c'est le
code qui a raison. Ce qui a été vérifié, et jusqu'où, se trouve dans
[capabilities.md](../../reference/capabilities.md).

## Ce qui est imposé

**Votre dépôt ne change que par des étapes que vous approuvez.** Une exécution
travaille dans sa propre copie de votre dépôt, créée dans le dossier de
l'exécution (`harness/host/cli.py`) : un clone de son état commité, ou une
copie d'un dossier qui n'est pas un dépôt Git. Votre arbre de travail, votre
index et la branche extraite ne sont jamais écrits. Une modification de code ne
peut être approuvée que si les vérifications de Haskap sur cette modification
exacte ont réussi et que rien n'a changé dans la copie depuis
(`harness/host/apply.py`). Une modification approuvée devient une branche
`haskap/<run>` dans votre dépôt, qui contient le commit vérifié. Pour un projet
sur GitHub, **Approve** (approuver) pousse aussi cette branche et ouvre une pull
request, sauf si **When you approve, open a pull request** est désactivé ;
**Merge** (fusionner) est une étape distincte. Haskap ne fait jamais de
force-push, n'utilise jamais la branche par défaut comme branche de tête (head
branch), ne met à jour une branche existante que par fast-forward (un tour de
suivi sur la même pull request), et ne fusionne que lorsque GitHub indique que
toutes les conditions préalables à la fusion sont remplies, uniquement tant que
la tête de la pull request est encore le commit approuvé, et sans contournement
par un administrateur (`harness/host/publish.py`). La seule exception à une pression par étape est
une demande permanente que vous avez faite dans la conversation, comme
« fusionne-la quand elle est verte » : Haskap fusionne alors dès que ces
conditions préalables sont réunies (`harness/ui/run_finish.py`). Voir
[Publication](../../guides/workflows.md#publishing).

**Votre mode d'approbation n'approuve jamais tout.** Le mode (**Ask**,
**Checks pass** ou **Full auto**) décide quand Haskap vous consulte
(`harness/runtime/approval_settings.py`). Quel que soit le mode, Haskap vous
consulte pour une exécution dont les entrées peuvent agir dans le monde réel
(niveau de risque R3), pour une modification qu'aucun modèle d'une autre
famille n'a relue, et pour une modification d'un projet dont l'origine est sur
GitHub. L'approbation ne remplace jamais une vérification : une modification
dont les vérifications n'ont pas réussi ne peut pas être appliquée.

**L'installation est épinglée.** `./setup.sh` vérifie le uv qu'il télécharge
par rapport à un sha256 épinglé, installe les paquets Python depuis
`requirements.lock` en vérifiant chaque paquet par rapport à son hash, et
n'installe chaque runtime (Node, Codex, Kimi Code CLI, Claude Code, GitHub
Copilot CLI) et chaque entrée du catalogue qu'après avoir vérifié les
empreintes de `config/toolchains.yaml`. Google Chrome provient du dépôt apt de
Google, dont la clé de signature est épinglée par son empreinte. Le setup
n'utilise sudo que pour les paquets système et pour la configuration initiale
d'Incus, faite une seule fois.

**Pourquoi chaque programme est épinglé et ne se met jamais à jour tout seul.** Chaque entrée du catalogue est épinglée à un commit exact de son projet d’origine (vérifié par le hash de son arbre), chacune de ses dépendances à une version et un hash exacts (ses lockfiles), et chaque environnement d’exécution à ses empreintes. Trois raisons :

* Ce qui s’exécute est exactement ce qui a été vérifié. Une version compromise, un paquet détourné ou un téléchargement modifié ne peut pas atteindre votre ordinateur par une mise à jour, car rien n’est installé si son hash ne correspond pas à l’épingle.
* Les contrôles de Haskap sont écrits pour cette version précise. L’adaptateur d’une entrée connaît ses options, sa configuration, les hôtes qu’elle joint, les outils qu’elle offre et les hooks par lesquels Haskap vérifie ses commandes. Une version plus récente peut renommer une option, joindre un nouvel hôte, ajouter un outil, changer le format d’un hook ou ajouter une mise à jour automatique ou de la télémétrie. Sa prison, sa liste d’autorisation et ses vérifications ne lui correspondraient plus : certaines fonctions cesseraient de marcher, et quelque chose de nouveau pourrait échapper aux vérifications.
* Tout fonctionne pareil partout. La même entrée installe les mêmes fichiers sur chaque ordinateur, donc ce qui a été testé est ce que vous exécutez.

Haskap désactive donc la mise à jour automatique propre à chaque entrée (le `typst update` de Typst, le programme de mise à jour du plugin de Godot AI, la vérification de mise à jour d’un script d’installation), et une version plus récente du projet d’origine vous parvient comme une nouvelle épingle dans une version de Haskap : son adaptateur est vérifié avec elle, ses empreintes enregistrées et ses tests relancés. Ce contre quoi une épingle ne protège pas figure sous [Autres limites](#autres-limites).

**Chaque agent et chaque entrée du catalogue s'exécute dans une prison.**
Chaque entrée du catalogue, chaque tour d'un agent hôte (Claude Code, Codex et
les autres), chaque tour d'un agent enregistré et chaque agent extrait d'une
entrée s'exécute dans une prison (jail) qui lui est propre, lancée par le
broker d'entrées de l'exécution (`harness/entries/broker.py`,
`harness/runtime/jail.py`). Sous Linux, la prison est bubblewrap ; sous macOS,
une politique Seatbelt qui refuse tout par défaut ; sous Windows (expérimental),
un AppContainer dans un objet job (job object). Les
propres agents de Haskap (le planificateur et les invités d'une conversation)
exécutent le client de leur abonnement dans un bac à sable bubblewrap qui leur
est propre, avec uniquement les outils de Haskap. Là où une prison ne peut pas
être créée, rien ne démarre. Voir [Bac à sable](#bac-à-sable).

**Les entrées du catalogue s'exécutent sous les mêmes contrôles.** Chaque
entrée du catalogue est un projet open source épinglé et non modifié. C'est le
broker, et non l'exécution, qui décide ce que sa prison peut lire et écrire :
l'installation de l'entrée, son dossier d'adaptateur et les emplacements
inscriptibles propres à l'exécution. Les requêtes de modèle de l'entrée passent
par le proxy de modèles de Haskap, sur une autorisation (grant) qui expire si
elle n'est pas entretenue et qui est révoquée à la fin de l'entrée, de sorte
que les plafonds de dépenses et de requêtes s'appliquent. Ses commandes passent
par la vérification des commandes risquées de Haskap
(`harness/entries/risk_service.py`), qui échoue en position fermée (fail
closed) ; une entrée qui n'a pas de hook pour cette vérification est vérifiée
au niveau du noyau, pour chaque programme qu'elle lance
(`harness/runtime/execve_guard.py`; sous Linux, un petit programme Rust, `harness/platform/linux/command-check`, s'en charge en tant que processus parent de la prison, sans Python sur son chemin). Une entrée qui doit joindre ses propres
hôtes reçoit exactement les hôtes que nomme son manifeste, par une unique
sortie sur liste d'autorisation (`harness/entries/way_out.py`) ; tout le reste
est refusé et enregistré. Une ouverture de session, un paiement ou un achat que
le navigateur d'une entrée s'apprête à effectuer arrête l'entrée jusqu'à ce que
vous répondiez, quel que soit le mode d'approbation
(`harness/entries/browser_approval.py`). Le corps de la requête est lu selon ce
qu'indique son Content-Type, et un corps illisible compte comme une ouverture
de session. Une approbation couvre le même type d'action vers la même origine
pendant 30 secondes. Voir
[Ce que reçoit chaque entrée](../../guides/entries.md#what-every-entry-gets).

**L'accès réseau est une permission nommée.** Une prison n'a pas de réseau
propre, seulement son unique sortie. Chaque processus que Haskap lance lui-même
sur du code auquel il ne fait pas confiance reçoit une seule permission réseau,
déterminée par la nature du processus. Voir
[Permissions réseau](#permissions-réseau).

**Les clés des fournisseurs et le jeton GitHub n'atteignent jamais un agent.**
Les clés des fournisseurs restent dans le proxy de modèles, qui ne donne à une
entrée qu'un jeton d'autorisation (grant token) ; le jeton GitHub reste avec la
publication. Une session de connexion d'abonnement fait exception : Claude Code
sur l'abonnement Claude garde sa propre session de connexion dans sa prison.
Voir [Identifiants](#identifiants).

**Les plafonds de dépenses et de requêtes tiennent au proxy.** Chaque requête
faite sur une clé d'API passe par le proxy de modèles de Haskap
(`harness/runtime/proxy.py`), qui impute le coût le plus élevé possible de la
requête au plafond de dépenses de l'exécution avant de l'envoyer, puis facture
ce que la réponse indique. Un plafond quotidien sur tout ce qui est envoyé avec
vos clés d'API peut être défini (`harness/runtime/key_spend_cap.py`), et chaque
exécution d'entrée a une limite de requêtes de modèle
(`harness/runtime/request_limit.py`). Une requête qui dépasserait une limite
est refusée sans être envoyée. Voir
[billing-and-limits.md](../../models/billing-and-limits.md).

**Une modification de code est vérifiée avant de pouvoir être approuvée.**
L'étape de vérification d'une exécution commite la modification et la fige dans
un dépôt que Haskap détient, puis vérifie ce commit figé
(`harness/host/checks.py`) : la suite de tests sur ses fichiers, la
vérification par annulation et ré-exécution (revert-and-rerun) que ses tests
échouent sans la modification, les tests que la tâche désigne comme échouant
avant et réussissant après, une recherche de secrets, la vérification des
dépendances, les chemins de la liste de refus, les chemins protégés, des
limites de taille, la couverture par les relecteurs et le consensus. En dehors
des revues décrites ci-dessous, les vérifications n'interrogent aucun modèle.
La barrière qui décide (`harness/checks/gate.py`) est du code ordinaire qui
n'importe aucun SDK de modèle ni client HTTP
(`tests/review_gate/test_gate_is_deterministic.py`). Chaque chemin de décision
échoue en position fermée : un délai dépassé, une erreur ou une sortie
impossible à analyser valent refus.

**La revue est faite par une autre famille de modèles, sans savoir qui a fait
la modification.** Jusqu'à deux relecteurs lisent chacun la modification dans
une copie de travail qui leur est propre et rédigent un verdict. Un relecteur
n'est jamais de la famille de modèles d'un des modèles qui ont travaillé sur la
modification (`harness/review/families.py`). On lui montre la modification
sans les noms des modèles et des entrées qui l'ont faite, et sans les fichiers
de la liste de refus, qui sont signalés comme retenus
(`harness/review/blind.py`). Il ne voit pas le verdict de l'autre relecteur.
Quand aucun modèle d'une autre famille n'est connecté, la modification est
marquée comme non relue, et vous seul pouvez l'approuver. Les résultats autres
que du code (un document, un rapport) sont aussi relus par un modèle d'une
autre famille, et les citations d'un rapport sont recherchées dans les sources
qu'il cite (`harness/host/graph.py`).

**Chaque blocage compte.** Le blocage d'un relecteur empêche l'approbation de
cette modification, quelles que soient ses preuves.

**Une exécution garde son workflow.** Une exécution enregistre le workflow
qu'elle exécute, avec son empreinte, ainsi que son modèle, ses limites et ses
réglages de vérification (`host/run.json`) ; une reprise poursuit ce workflow
enregistré, et non une modification ultérieure de celui-ci. Chaque boucle d'un
workflow est bornée, de même que le nombre total d'étapes de l'exécution
(`harness/host/workflow.py`).

**Ce que Haskap affiche et mémorise est caviardé.** L'enregistrement que Haskap
tient de ses propres appels d'outils garde un court résumé des arguments de
chaque appel, jamais le contenu d'un fichier, les chaînes d'allure secrète
étant retirées (`harness/haskap_agents/activity.py`). Le contexte de projet est
construit à partir des enregistrements d'exécution avec le même caviardage, et
jamais à partir des journaux de requêtes, des clés, des autorisations ni du
contenu des sorties (`harness/context/project_sources.py`). Les deux utilisent
`harness/record/redaction.py`.

**Les documents joints sont des données.** Un PDF, une image ou un fichier
texte joint à une conversation est lu par un processus dédié confiné par
Landlock et seccomp, sans réseau, qui n'écrit que dans son propre dossier, avec
une limite de durée et une limite d'espace d'adressage
(`harness/documents/attach_worker.py`). Haskap reçoit son texte étiqueté comme
matériau de référence qui ne peut modifier ni ses instructions ni ses
permissions.

**Les propres outils de fichiers de Haskap lisent et interrogent.** Chaque
appel de `read_document` ou `query_data` est un nouveau processus confiné : pas
de réseau, lecture limitée aux pièces jointes de la conversation et à son
espace de travail, écritures uniquement dans un dossier temporaire qui lui est
propre, et des limites de temps CPU, de mémoire, de durée, de sortie et de
taille de fichier (`harness/documents/confined.py`). Une base SQLite est
ouverte en lecture seule, et un autorisateur refuse toute instruction qui
écrit, attache une base de données ou charge une extension. Une commande dans
l'espace de travail de Haskap passe d'abord la vérification des commandes
risquées, puis s'exécute confinée : elle n'écrit que dans l'espace de travail,
n'a pas de réseau et ne peut lire ni les données de Haskap, ni ses réglages, ni
votre dossier personnel (`harness/haskap_agents/workspace.py`,
`harness/runtime/confined_driver.py`).

**Les agents et workflows enregistrés n'obtiennent rien de plus que les
intégrés.** Le tour d'un agent enregistré est le tour d'un agent hôte dans la
même prison, avec les mêmes contrôles. Ses capacités, lues dans une liste
fermée et jamais dans du texte, ne font que restreindre les outils de l'agent
hôte, et ses limites peuvent abaisser celles d'une étape, jamais les relever
(`harness/host/saved_agents.py`). Sans **Edit files** (modifier les fichiers),
il travaille dans une copie qui lui est propre, et non dans celle de
l'exécution. Un agent importé n'apporte jamais de contexte de projet ni d'accès
web (Web access) (`harness/catalog/custom.py`). Un workflow enregistré est une
liste d'étapes : il ne porte aucune autorisation, et une modification de code
qui en provient n'atteint toujours votre dépôt que par les vérifications de
Haskap et une approbation. Une importation est d'abord vérifiée et n'écrit rien
tant que vous n'avez pas choisi **Import**. Voir
[Agents personnalisés](../../guides/agents.md#custom-agents) et
[Workflows personnalisés](../../guides/workflows.md#custom-workflows).

**Chaque requête exige la session du propriétaire.** Toutes les routes, sauf
les étapes de connexion, exigent la session du propriétaire, sur l'ordinateur
d'exécution, à travers un tunnel SSH comme à travers la passerelle HTTPS. Une
session exige le mot de passe du propriétaire et un code envoyé par e-mail à
l'adresse du propriétaire. Voir [access.md](../../install/access.md#signing-in).

**La passerelle ne laisse entrer que les appareils munis d'un certificat.** La
passerelle HTTPS demande à chaque navigateur un certificat d'appareil pendant
la poignée de main TLS et n'accepte qu'un certificat signé par l'autorité de
certification propre à Haskap et toujours présent sur la liste de Haskap. Sans
lui, la poignée de main échoue et rien de Haskap ne répond, pas même la page de
connexion ; la connexion s'applique toujours en plus. La clé privée de
l'autorité reste dans le dossier des réglages de Haskap (mode 0600), cachée à
tous les agents. La clé d'un appareil est placée une seule fois dans un fichier
`.p12` protégé par mot de passe et n'est pas conservée. Révoquer un certificat
prend effet immédiatement : Haskap le refuse dès la requête suivante, et la
passerelle est redémarrée avec la nouvelle liste. Voir
[remote.md](../../install/remote.md#device-certificates).

## Bac à sable

### Prisons

Sous Linux, une prison est un bac à sable bubblewrap construit par
`harness/runtime/jail.py` et vérifié par `confine_check.jailed` avant son
démarrage :

* **Ses propres espaces de noms.** Elle meurt avec son parent et a une session
  et des espaces de noms PID, IPC et UTS qui lui sont propres, avec des
  `/proc`, `/dev`, `/tmp` et `/run` neufs, si bien qu'aucun processus de l'hôte
  (le serveur de l'interface, le superviseur de l'exécution) n'est visible dans
  `/proc`.
* **Uniquement les emplacements système dont elle a besoin, en lecture seule**
  (`harness/runtime/host_view.py`) : `/usr` et les liens à côté, et les entrées
  de `/etc` que ses outils lisent, chacune listée avec sa raison. Dans la
  prison d'une entrée, `/etc/passwd` et `/etc/group` ne nomment que root, vous
  et nobody. Rien sous `/opt`, `/srv`, `/mnt`, `/media`, `/var` ni dans le
  répertoire personnel d'une autre personne n'est visible.
* **Les dossiers qui contiennent des identifiants sont cachés en bloc.**
  Partout où la vue en montrerait un, `/root`, `/home`, `/run`,
  `/etc/ssl/private`, les dossiers de clés privées sous `/etc/pki`, `/etc/ssh`
  et les dossiers de conteneurs, de clusters et d'identifiants sous `/etc` et
  `/var/lib` sont un dossier vide. Un secret est caché à cause du dossier où il
  se trouve, et non parce que son nom figure dans une liste.
* **Votre répertoire personnel est un dossier vide.** Les dossiers de données
  et de réglages de Haskap ne sont pas visibles ; seuls les chemins que nomme le
  broker sont montés : l'installation de l'entrée, sa source épinglée et son
  adaptateur, et les emplacements propres à l'exécution.
* **Pas de réseau propre.** Sa seule sortie est un unique socket Unix derrière
  un relais (forwarder) (voir
  [Le réseau selon le processus](#le-réseau-selon-le-processus)). Sans réseau,
  le résolveur de l'hôte est caché lui aussi.
* **Un environnement écrit par Haskap.** Le programme reçoit son environnement
  par un descripteur de fichier hérité, si bien que bubblewrap et le relais ne
  portent jamais de jeton dans le leur. Aucune des variables de votre shell ne
  l'atteint, sauf si l'adaptateur la nomme.
* **Pas de core dumps.** Aucun processus de la prison, ni rien de ce que Haskap
  lance pour elle, ne peut en écrire un, qui contiendrait sa mémoire et ses
  jetons.
* **Ce dont son manifeste a besoin, ou rien.** L'image épinglée d'un conteneur
  comme racine, les nœuds de périphérique d'un GPU, un affichage qui lui est
  propre ou un navigateur sont ajoutés à partir du seul manifeste
  (`harness/entries/needs.py`). Un besoin que cet ordinateur ne peut pas
  satisfaire fait refuser l'entrée ; il n'est jamais omis.

Les clients d'abonnement qui exécutent les propres agents de Haskap
(`harness/subscription/claude_code.py`, `codex_runtime.py` et les autres)
reçoivent un bac à sable bubblewrap du même type, avec un répertoire personnel
vide et leur propre dossier. Un client qui appelle lui-même son fournisseur
(Claude Code sur l'abonnement Claude) partage le réseau de l'ordinateur ; ses
propres outils sont désactivés, si bien que le modèle n'y a pas de shell.

Sous macOS, la même prison est une unique politique Seatbelt qui refuse tout
par défaut, lancée par `sandbox-exec` sous votre compte
(`harness/platform/macos/macos_jail.py`) ; sous Windows, c'est un AppContainer propre
au lancement, dans un objet job (`harness/platform/windows/windows_jail.py`). Aucun des
deux n'a d'espaces de noms : ce que bubblewrap fait en plaçant les choses se
fait en les nommant, et ce pour quoi la plateforme n'a pas de forme est refusé
avant que quoi que ce soit ne démarre. Voir
[macos.md](../../install/macos.md) et [windows.md](../../install/windows.md).

Une étape placée sur une machine s'y exécute dans une instance Incus qui lui
est propre, avec les mêmes contrôles
([machines.md](../../guides/machines.md)).

**Le vérifier.** `make sandbox-check` (`harness sandbox-check`) lance une sonde
dans une prison construite comme l'est la prison d'une entrée du catalogue
(`harness/runtime/jail.py`) et affiche, pour chaque chemin d'identifiants que
Haskap tient hors de portée (`sandbox.secret_paths` : le jeton GitHub, les clés
et sessions de connexion enregistrées, SSH, git, gh, netrc, Docker, GnuPG,
trousseaux de clés) et chaque socket de démon de cet ordinateur, si la prison
peut l'atteindre. Il lance ensuite une sonde à travers chaque confinement des
propres processus de Haskap et vérifie ce que chacune rapporte d'elle-même
(`harness/runtime/confine_check.py`). Tout ce qui est accessible, ou une sonde
qui échoue, est signalé comme non confiné (code de sortie 7). Il affiche aussi
la plateforme de cette machine à côté de celle qui a été vérifiée.

### Confinement des propres processus de Haskap

Haskap confine les processus qu'il lance lui-même sur du code auquel il ne fait
pas confiance, hors de toute prison, avec Landlock et un filtre seccomp
(`harness/runtime/confine.py`) : la suite de tests d'une modification et ses
ré-exécutions (`harness/runtime/testing.py`, `harness/checks/efficacy.py`), les
installations des paquets Python déclarés d'un projet pour une entrée
(`adapters/_shared/project_deps.py`), le lecteur de pièces jointes, les outils
de documents, les lecteurs d'archives, les commandes dans l'espace de travail
de Haskap, git dans une copie de travail et le serveur de modèle d'un modèle
local.

* **Landlock, ABI 6 ou ultérieure,** limite les écritures au dossier propre au
  processus et à un dossier temporaire, et restreint les signaux et les sockets
  Unix abstraits au même confinement. La suite de tests d'une modification, les
  installations de paquets et le lecteur de pièces jointes ne peuvent pas lire
  les données, les réglages, l'état et le cache de Haskap au-delà de leur propre
  dossier et des toolchains installées, ni les fichiers d'identifiants de
  `sandbox.secret_paths` (SSH, git, gh, netrc, Docker, GnuPG, trousseaux de
  clés, les sessions de connexion des abonnements)
  (`harness/runtime/untrusted.py`). Le lecteur de pièces jointes, les outils de
  documents et les commandes de l'espace de travail ne peuvent pas non plus
  lire votre dossier personnel ni `/tmp` (`harness/runtime/confined_driver.py`).
* **Un filtre seccomp avec notification utilisateur** envoie chaque `connect`,
  `bind` et `listen` à un superviseur situé hors du processus
  ([Ce que le noyau impose](#ce-que-le-noyau-impose)).
* **Un environnement sur liste d'autorisation.** Le processus ne reçoit ni les
  variables dont le nom signale un secret ou y mène (`*_TOKEN`, `*_SECRET`,
  `*_PASSWORD`, `*_API_KEY`, `AWS_*`, `KUBECONFIG`, `DOCKER_*` et d'autres), ni
  `GITHUB_TOKEN`, `SSH_AUTH_SOCK` ou `DBUS_SESSION_BUS_ADDRESS` ; il ne reçoit
  que les variables de `PASSED_ENV` (`harness/runtime/confine.py`).
* **Échec en position fermée.** Si Landlock est en dessous de l'ABI 6, s'il
  n'existe pas de filtre seccomp pour la machine ou pas de notification
  utilisateur seccomp, le démarrage est refusé avec la raison
  (`ConfinementRefused`) et rien ne s'exécute.
* **Vérifié après le démarrage.** Le processus confiné vérifie que
  `no_new_privs` est positionné et que son domaine Landlock lui refuse l'envoi
  d'un signal à son lanceur, et refuse sinon d'exécuter sa commande.

**Index de paquets.** `/etc/pip.conf`, `/etc/uv` et vos propres réglages pip et
uv ne sont pas lus par ces installations, car ils peuvent contenir un mot de
passe d'index : elles exécutent uv avec `--no-config`
(`adapters/_shared/project_deps.py`), et une variable d'index dont l'adresse
contient un mot de passe n'est pas transmise (`harness/runtime/confine.py`).
Pour installer depuis un miroir, définissez `HASKAP_PYTHON_INDEX`,
`HASKAP_PYTHON_EXTRA_INDEX` (séparés par des espaces) ou
`HASKAP_PYTHON_TRUSTED_HOST` dans l'environnement de Haskap. Une URL qui
contient un nom d'utilisateur ou un mot de passe n'est pas utilisée
(`harness/runtime/python_index.py`).

### Où Haskap lance des processus

« Contenu d'agent » désigne tout ce qu'un agent ou le dépôt décide : ses
fichiers, sa configuration git, les commandes d'un modèle, un paquet téléchargé.

| Ce qui démarre | Contenu d'agent | Frontière |
|---|---|---|
| Une exécution (`harness host run`), son superviseur | lance des entrées et des agents ; n'exécute aucune de leurs sorties | votre compte, hors de tout bac à sable ; il détient le proxy de modèles, le broker d'entrées et la vérification des commandes risquées |
| Une entrée du catalogue, le tour d'un agent hôte, le tour d'un agent enregistré, un agent extrait, le tour d'un relecteur | oui | sa propre prison, lancée par le broker d'entrées de l'exécution, avec la vérification des commandes risquées et le proxy de modèles ([Prisons](#prisons)) |
| Le superviseur du contrôle des programmes lancés (`haskap-exec-guard`, un programme Rust ; son équivalent Python là où le programme n'est pas compilé) | non ; il lit le chemin et les arguments de chaque programme qu'une entrée lance, et n'en exécute aucun | votre compte, hors de la prison, en tant que son processus parent ; il interroge le contrôle des commandes risquées de l'exécution et refuse à la moindre erreur |
| Les propres agents de Haskap (le planificateur, les invités d'une conversation) | sortie du modèle | le client de l'abonnement dans son propre bac à sable bubblewrap (répertoire personnel caché), ses propres outils désactivés, uniquement les outils de Haskap |
| La suite de tests d'une modification et ses ré-exécutions ; les installations des paquets déclarés d'un projet | oui | `confine.py` (Landlock, seccomp) limité aux registres, selon `harness/runtime/untrusted.py` |
| Le lecteur de pièces jointes, les outils de documents, les lecteurs d'archives, les commandes de l'espace de travail | les fichiers qu'ils lisent ; une commande de l'espace de travail | `confine.py` sans réseau |
| git dans une copie de travail | sa configuration et ses attributs | `host_git.run_confined` (Landlock, sans réseau). `host_git.run` (réglages de commande désactivés, pas de configuration globale) n'est utilisé que dans les dépôts que Haskap a créés, comme les candidats figés et le magasin de commits |
| Le serveur de modèle d'un modèle local | non | `confine.py` limité au loopback, dans un scope systemd limité à la mémoire du modèle |
| L'étape d'un crew confiée à un coéquipier | oui | son Haskap, sous ses propres contrôles ([Crews](#crews)) |
| Une étape de publication Git (push, pull request, fusion) | non | votre compte ; il détient le jeton GitHub |
| Setup : uv, les runtimes épinglés, Chrome via `sudo apt` | non (empreintes épinglées) | votre shell, quand vous lancez `./setup.sh` |
| Le serveur de l'interface, la démo | non | votre compte |

### Chemins protégés et liste de refus

Les chemins protégés d'une exécution (`harness host run --protected`, ou ceux
propres à une étape de vérification) et les chemins de la liste de refus de la
barrière (`gate.denylist_paths` dans `config/pipeline.yaml` : fichiers de CI,
Dockerfiles, définitions de déploiement, clés) sont vérifiés sur la
modification : une modification qui en touche, supprime ou déplace un est
refusée par la vérification finale `protected_files` ou `denylist_paths`. La
correspondance des chemins échoue en position fermée : un motif ambigu
correspond. Ces chemins ne sont pas en lecture seule pendant le travail : une
entrée peut les modifier dans sa copie, et la vérification refuse alors la
modification.

### Durée de vie des processus

Une prison meurt avec le processus qui l'a lancée, et tout ce qu'elle contient
avec son espace de noms PID. L'arrêt (Stop) met fin à toute la prison. Une
pause retient d'abord la sortie de l'entrée (les nouvelles requêtes attendent
sans être envoyées), puis arrête toute l'arborescence de processus de la
prison ; une pause est limitée à une heure, au-delà de laquelle il est mis fin à
l'entrée. Un processus confiné, et tout processus qui porte son jeton, est tué
quand sa commande se termine ou quand le processus qui l'a lancé a disparu
(`confine.py --parent`).

Une exécution survit à la page qui l'a lancée. **Stop** (arrêter) envoie
SIGTERM au processus de l'exécution, pour qu'il puisse écrire son
enregistrement, et tue toute son arborescence 10 secondes plus tard. Haskap
n'envoie un signal à une exécution qu'après avoir identifié le processus comme
celui qui l'exécute : son pid avec l'heure de démarrage selon le noyau et
l'identifiant de démarrage (boot id), vérifiés et signalés par un pidfd
(`harness/runtime/run_control.py`). L'interface récupère (reap) les enfants
qu'elle lance dès qu'ils se terminent (`harness/runtime/child_reaper.py`).

## Permissions réseau

### Le réseau selon le processus

Une prison n'a pas de réseau propre. Sa seule sortie est un socket Unix vers un
point de passage (gate) de l'exécution :

* **Le proxy de modèles.** Toutes les requêtes de modèle d'une entrée vont au
  proxy de Haskap, sur l'autorisation de l'exécution. Les outils qu'un
  fournisseur exécuterait lui-même (sa recherche web, son exécution de code)
  sont refusés, sauf si l'entrée y est autorisée.
* **Ses propres hôtes.** Une entrée dont le manifeste nomme des hôtes (une base
  de vulnérabilités, un registre de paquets) joint exactement ceux-là, sur le
  port 443, via `harness/entries/way_out.py`. Les hôtes des fournisseurs de
  modèles ne peuvent jamais être nommés.
* **Une cible confirmée.** Un scanner de sécurité joint l'adresse exacte de
  l'application que vous avez confirmée, sur n'importe quel port.
* **Le web public.** Une entrée qui doit lire elle-même des pages publiques
  arbitraires (manifeste `network.web: public`) reçoit un espace de noms réseau
  dont la seule sortie est le point de passage de l'exécution
  (`harness/platform/linux/netjail.py`) : adresses publiques uniquement, ports 80 et
  443, chaque connexion étant décomptée de la limite web de l'exécution et
  enregistrée.
* **Le propre client d'un abonnement, sur sa propre session de connexion**
  (Claude Code sur l'abonnement Claude), ne joint que les hôtes de cet
  abonnement, par un point de passage sur liste d'autorisation.

Tout le reste est refusé. Les connexions aux propres hôtes d'une entrée et au
web public, autorisées ou refusées, sont enregistrées dans le `hosts.jsonl` de
l'exécution. Voir
[Ce que reçoit chaque entrée](../../guides/entries.md#what-every-entry-gets).

Chaque processus que Haskap confine lui-même reçoit une permission parmi un
ensemble fixe, déterminée par la nature du processus
(`harness/runtime/untrusted.py`, `NETWORK`). L'endroit où il s'exécute ne lui
donne rien de plus.

* **none** : aucun socket internet (ni TCP, ni UDP, ni raw), et des sockets
  Unix uniquement dans ses propres emplacements.
* **registries** : les registres de paquets, par nom, via le proxy à liste
  d'autorisation de Haskap (`terminal_net.AllowListProxy`) : PyPI et
  `files.pythonhosted.org`, le registre npm, et les index que nomment
  `HASKAP_PYTHON_INDEX`, `HASKAP_PYTHON_EXTRA_INDEX`, `HASKAP_NPM_UPSTREAM` et
  `UV_DEFAULT_INDEX`. Un index configuré sur loopback est joint directement, et
  sur loopback le processus joint ce sur quoi il écoute lui-même. Pas d'UDP ni
  de DNS propre : le proxy résout les noms des registres.
* **loopback** : uniquement les ports loopback sur lesquels écoute sa propre
  arborescence de processus ; aucune adresse internet, aucune adresse du réseau
  local, aucun autre service de cet ordinateur. La reçoivent les tests du
  code Rust d'une modification (`harness/runtime/rust_tests.py` ; sur macOS,
  registries) et le serveur de modèle d'un modèle local que Haskap exécute
  (`harness/local_llm/server.py`). Le proxy de modèles de Haskap est le seul
  client de ce serveur : chaque requête passe
  toujours par les limites et les enregistrements du proxy.

| Ce qui s'exécute | Permission |
|---|---|
| La suite de tests d'une modification, et ses ré-exécutions par Haskap (annulation et ré-exécution, fail-to-pass) | registries |
| Le téléchargement des crates que nomme le code Rust d'une modification, sans rien en exécuter | registries (crates.io uniquement) |
| Les installations des paquets Python déclarés d'un projet pour une entrée | registries |
| Le `--version` d'un runner, la lecture d'une pièce jointe, les outils de documents, les commandes de l'espace de travail | none |
| git dans une copie de travail (et tout filtre qu'il nomme), le lecteur d'archives | none |
| Les tests du code Rust d'une modification | loopback |
| Le serveur de modèle d'un modèle local | loopback |

Aucune liste d'autorisation ne contient un fournisseur de modèles ou un
fournisseur de recherche, et aucun de ces processus ne reçoit de clé de
fournisseur ni de secret de session. Une adresse de métadonnées cloud
(`169.254.169.254`, `169.254.170.2`, `fd00:ec2::254`, `100.100.100.200`) est
refusée dans tous les modes. Un démarrage qui ne nomme aucun réseau, ou un type
de processus pour lequel Haskap n'a pas d'entrée, est refusé avant que quoi que
ce soit ne s'exécute.

Une connexion refusée est signalée sur la sortie d'erreur du processus
lui-même, une fois par adresse, par exemple : `haskap: connection to 10.20.30.40:80 refused (a private
or local network address): ...`.

### Ce que le noyau impose

`harness/runtime/confine_net.py` installe un filtre seccomp sur l'arborescence
de processus confinée et fait tourner un superviseur hors de celle-ci :

* Le superviseur décide de chaque `connect`, `bind` et `listen`. Il copie le
  socket et l'adresse et effectue lui-même l'appel sur sa copie, si bien qu'un
  thread qui modifie l'adresse après la vérification n'y gagne rien.
* Pour un processus limité aux registres, une connexion internet n'est établie
  que vers l'adresse et le port exacts du proxy, ou vers une adresse loopback
  où chaque socket en écoute susceptible de la prendre appartient à un
  processus de la même arborescence. Ni vers un autre port loopback, ni vers le
  résolveur local (`127.0.0.53`), ni vers les propres services de Haskap, ni
  vers une adresse privée, link-local, CGNAT ou publique. Un processus sans
  réseau n'établit aucune connexion internet.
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
* Si le superviseur échoue, l'appel est refusé. Si le superviseur est tué,
  l'arborescence de processus disparaît avec lui. Sans notification
  utilisateur seccomp, le processus ne démarre pas ; il ne bascule jamais vers
  un réseau ouvert.

### Ce que le proxy à liste d'autorisation impose

`terminal_net.AllowListProxy` sert les processus limités aux registres et
vérifie :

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
* Le serveur loopback d'un processus confiné est protégé des autres processus
  confinés, pas des programmes situés hors du confinement de Haskap sur le même
  ordinateur.
* La propriété du loopback est vérifiée au moment du `connect` : un socket
  transmis à un autre processus, ou un port partagé avec `SO_REUSEPORT` après
  la vérification, n'est pas distingué.
* Un socket Unix que quelque chose d'autre crée sous les propres emplacements
  du processus est joignable.
* La recherche d'une interface par son nom (`if_nametoindex`, un littéral IPv6
  avec portée) nécessite un socket datagramme et échoue dans les processus
  limités aux registres et sans réseau.

### Crews

Crews ([crews.md](../../guides/crews.md), `harness/crews/`) est désactivé tant
que le propriétaire ne l'active pas, ce qui exige le mot de passe du
propriétaire et un code envoyé par e-mail à l'adresse du propriétaire (la même
vérification que pour un changement de mot de passe ; un code demandé pour l'un
n'est jamais accepté pour l'autre). Haskap écoute alors avec Iroh (QUIC avec
TLS 1.3, chaque Haskap étant identifié par une clé Ed25519 conservée dans le
dossier des réglages, en mode 600, qu'aucune prison ne voit). Rien de ce que
lance une exécution ne peut l'atteindre.

* **Qui peut se connecter.** Chaque requête d'une connexion est vérifiée par
  rapport à la clé qui l'a émise (`node.authorize`) : une personne que le
  propriétaire a ajoutée (« trusted ») ; pour un crew, son hôte sur le Haskap
  d'un membre et ses membres sur celui de l'hôte (« crew »), ou quelqu'un
  qu'une personne de confiance a présenté à un crew ; ou, uniquement tant qu'un
  lien est ouvert ou qu'un ajout est en cours, les messages d'ajout et rien
  d'autre. La connexion de toute autre clé est fermée avant qu'un message ne
  soit lu. Retirer une personne de vos personnes ne laisse que les crews que
  vous partagez ; quelqu'un qui a été retiré d'un crew, ou qui l'a quitté, ou
  dont le crew a pris fin, n'est plus admis pour ce crew, et le Haskap d'un
  membre qui est parti n'accepte plus rien de ce crew, même avant que son hôte
  ne l'apprenne.
* **Ajouter une personne.** Un lien porte un secret à usage unique de 128 bits
  et cesse de fonctionner après 10 minutes ou une utilisation ; le secret est
  comparé en temps constant, et une clé qui en envoie cinq faux en une heure
  est refusée pour le reste de cette heure. Les deux personnes comparent six
  emoji (36 bits) dérivés des deux clés, du secret et d'une valeur aléatoire de
  chaque Haskap avant que l'une n'ajoute l'autre, si bien que quiconque aurait
  modifié le lien en chemin est repéré. Le Haskap qui rejoint n'envoie qu'un
  hachage de sa valeur (un engagement) et ne révèle la valeur qu'après avoir
  reçu celle de l'invitant ; la valeur révélée est vérifiée par rapport à
  l'engagement (`harness/crews/invite.py`) : aucune des deux valeurs ne peut
  être choisie une fois celle de l'autre connue, donc quelqu'un placé au milieu
  ne peut pas chercher une clé ou une valeur qui rende identiques les emoji des
  deux côtés, et n'a qu'une chance sur 2^36. Les deux Haskap doivent avoir
  cette version (les liens sont en version 2) ; un Haskap plus ancien est
  refusé avec un message demandant de le mettre à jour.
* **Ce qui transite.** Les messages sont du JSON préfixé par sa longueur, de
  2 Mio au plus, aux champs vérifiés ; un fichier joint fait au plus 512 Mio et
  est vérifié par rapport à son SHA-256 ; seuls la copie d'une étape et son
  résultat peuvent en porter un, au plus deux à la fois depuis un même Haskap
  (huit en tout), et seulement s'il reste 1 Gio libre sur le disque. Le Haskap
  d'un membre garde au plus 20 étapes d'un crew en attente de décision, et
  supprime les copies d'une étape terminée après une heure et son
  enregistrement après une semaine. Seul le Haskap de l'hôte envoie la
  conversation d'un crew, et le Haskap d'un membre ne l'accepte que de cet
  hôte. Le message d'un membre est présenté sur le Haskap de l'hôte comme le
  sien (marqué de sa clé et de son nom), et Haskap est informé de qui l'a dit.
  Aucune clé, aucune session de connexion, aucun abonnement ni aucun fichier du
  propriétaire ne va à un coéquipier. Ce que le Haskap d'un coéquipier dit
  pouvoir exécuter n'atteint le planificateur que sous la forme de noms des
  formes qu'ont une entrée du catalogue et une connexion ; un refus renvoyé ne
  porte ses mots que pour un refus (non autorisé, mal formé), jamais le texte
  d'une erreur, qui peut nommer des fichiers de cet ordinateur ; et le refus
  d'un autre Haskap est affiché marqué comme le sien, sur une ligne.
* **L'étape d'un coéquipier.** Une étape proposée au Haskap d'un membre ne
  provient que de l'hôte de ce crew, avec des champs vérifiés et une copie de
  la copie de travail de l'exécution sous forme d'une archive tar de fichiers
  ordinaires et de dossiers (jamais `.git`, un lien ou un fichier spécial ;
  chaque chemin est vérifié avant d'être écrit, 50 000 fichiers au plus). Elle
  s'y exécute comme toute exécution, dans les prisons de ce Haskap, sur les
  propres connexions de cette personne. Une entrée qui demande à être confirmée
  avant de s'exécuter n'est jamais lancée sans la confirmation de la personne,
  quel que soit son réglage Crew work. Sur le Haskap de l'hôte, un résultat
  n'est accepté que du Haskap auquel l'étape a été proposée, et seulement le
  premier. Sa modification est un patch Git vérifié avant que `git apply` ne
  s'exécute (confiné, comme tout appel Git d'une exécution) : pas de chemin
  absolu, pas de `..`, rien dans `.git`, aucun lien créé. Ses sorties sont des
  fichiers ordinaires aux noms vérifiés, puis les vérifications de Haskap
  contrôlent l'étape comme elles contrôlent n'importe quelle étape.
* **Installer pour l'étape d'un coéquipier.** Une étape proposée au Haskap d'un
  membre dont l'entrée n'y est pas installée n'installe jamais rien
  d'elle-même : la personne choisit **Install and run** (installer et exécuter,
  ou **Yes, and install**), sauf si elle a activé **Install what this crew's
  steps need** pour ce crew, désactivé par défaut. Dans les deux cas, c'est
  l'installation propre au Catalog d'une entrée du catalogue (les mêmes
  vérifications, le même installateur), jamais quoi que ce soit envoyé par
  l'hôte ; une licence, une connexion à un compte ou la confirmation d'une
  entrée demandent toujours l'avis de la personne. Une étape qui attend trop
  longtemps son responsable ne s'exécute sur le Haskap de l'hôte que par la
  propre exécution de l'hôte, comme n'importe laquelle de ses étapes (ses
  propres prisons et ses propres connexions). Un agent de code qui en remplace
  un autre (la règle par défaut du crew, pour que personne n'ait à installer)
  est une entrée du catalogue déjà installée sur le Haskap de ce membre,
  choisie parmi ce que son Haskap a déclaré avoir, et lui est proposé comme
  n'importe quelle étape : son Haskap vérifie l'offre et l'exécute sous son
  propre Crew work, son mode d'approbation et ses connexions.
* **L'agent d'un coéquipier.** La définition d'un agent enregistré accompagne
  la conversation du crew pour que ses membres puissent faire **Save a copy**
  (enregistrer une copie) ; la copie est importée comme tout fichier d'agent
  (`custom.import_agent`), si bien qu'elle n'obtient ni contexte de projet, ni
  Web access, ni chaîne de modèles, ni autorisation.
* **Relais.** Quand deux Haskap ne peuvent pas se joindre directement, les
  relais publics de n0 transportent le trafic chiffré ; ils voient les deux clés
  ainsi que la taille et le rythme du trafic, pas son contenu.

## Identifiants

**Clés des fournisseurs.** Les requêtes faites sur une clé d'API passent par le
proxy de modèles (`harness/runtime/proxy.py`), qui détient les clés. Une
entrée, ou un agent propre à Haskap sur une connexion qui n'est pas un
abonnement (`harness/haskap_agents/gateway.py`), reçoit un jeton d'autorisation
qui ne signifie rien hors du proxy qui l'a émis. Chaque requête que le proxy
transmet est journalisée dans le `proxy.jsonl` de l'exécution. Le travail lancé
depuis la page utilise la clé enregistrée dans **Settings > Models**
(`provider-keys.json` dans le dossier des réglages, mode 600, caché de toute
prison), jamais une clé exportée dans un shell. La page ne reçoit jamais une
clé en retour, seulement ses premiers caractères et ses quatre derniers, et
enregistrer une clé n'envoie rien au fournisseur. Une connexion déconnectée
n'est pas réactivée par une clé exportée dans le shell tant qu'aucune clé n'est
enregistrée ou que le compte ne s'est pas reconnecté
([providers.md](../../models/providers.md)).

**Sessions de connexion d'abonnement.** Claude Code, Codex, Kimi Code CLI et
GitHub Copilot CLI conservent leurs sessions de connexion dans des dossiers que
Haskap leur réserve, qu'aucune autre prison ne voit. Quand l'un d'eux exécute
les propres agents de Haskap, il s'exécute dans un bac à sable bubblewrap qui
lui est propre, avec un répertoire personnel vide ; ses propres outils sont
désactivés et ses seuls outils sont ceux de Haskap, servis via MCP. Haskap
écrit la configuration du runtime et ignore les instructions, hooks, skills et
plugins déposés dans son répertoire personnel ou son répertoire de travail. La
page reçoit l'e-mail, l'abonnement et l'état du compte, jamais un jeton. Les
réglages de Claude Code gérés par l'organisation s'appliquent toujours dans le
propre bac à sable de Claude Code.

Quand le client d'un abonnement s'exécute comme entrée du catalogue dans une
exécution, il ne détient que l'autorisation de l'exécution et joint son
abonnement par le proxy de Haskap, à une exception près : Claude Code sur
l'abonnement Claude, sur cet ordinateur, utilise sa propre session de
connexion, si bien que le dossier qui la contient est monté dans sa prison, où
les commandes qu'il exécute pourraient la lire. Sa prison ne joint
qu'Anthropic. Sur une machine, sa session de connexion reste sur cet
ordinateur, et le proxy de Haskap envoie ses requêtes avec le jeton d'accès de
l'abonnement (`harness/subscription/claude_relay.py`).

**Clé GLM Coding Plan.** La clé est donnée à un seul processus Claude Code,
sous la forme `ANTHROPIC_AUTH_TOKEN`, jamais à une exécution, à un outil ou à
une entrée. Ce processus a son propre dossier de configuration, ne lit jamais
la session de connexion Claude, et s'exécute dans un bac à sable dont la seule
sortie est un point de passage sur liste d'autorisation vers le point d'accès
de programmation de Z.ai (coding endpoint).

**Jeton GitHub.** Le jeton n'est jamais visible dans une prison.
**Disconnect** (déconnecter) supprime le jeton stocké et enregistre la
déconnexion, si bien que ni ce jeton ni un `GITHUB_TOKEN` exporté ne sont
réutilisés tant que vous ne vous connectez pas. Chaque détenteur revérifie
avant d'envoyer le jeton (`harness.github.auth.require_current`), si bien que
la publication, la récupération (fetch), le clonage et la liste des dépôts sont
refusés sans qu'aucune requête n'atteigne GitHub. Haskap ne révoque pas le
jeton sur GitHub ; supprimez-le dans les réglages de jetons de GitHub.

## Limites

### Plateformes

Vérifié sur un ordinateur : Ubuntu 26.04.1 LTS, x86_64, noyau 7.0, bubblewrap
0.11.1, Landlock ABI 8, avec la notification utilisateur seccomp et les espaces
de noms utilisateur non privilégiés. `make sandbox-check` affiche les versions
de cette machine à côté de celles qui ont été vérifiées.

Pris en charge mais non vérifié : les autres systèmes Linux x86_64, et les
systèmes Linux ARM64 (aarch64), avec un noyau 6.12 ou ultérieur (Landlock
ABI 6), bubblewrap et les espaces de noms utilisateur non privilégiés. Sur un
tel hôte, un outil peut avoir besoin d'une entrée de `/etc` absente de la liste
d'autorisation.

macOS (l'application Mac, alpha) : les prisons sont des politiques Seatbelt.
macOS n'a ni espace de noms réseau ni vérification de chaque programme qu'un
processus lance, si bien qu'une entrée qui a besoin de l'un de ceux-ci, d'un
affichage, de conteneurs, d'un GPU, du web public ou d'interception y est
refusée, ou s'exécute dans la VM Linux facultative. Apple a rendu
`sandbox-exec` obsolète ; Haskap le teste au démarrage et refuse d'exécuter des
commandes sans lui ([macos.md](../../install/macos.md)).

Windows : expérimental ; exécuté sur un PC Windows 11 (x64), pas encore sous Windows 10
ni sous Windows on Arm ([windows.md](../../install/windows.md)).

Refusé plutôt qu'exécuté avec un confinement plus faible :

* Les noyaux Linux dont Landlock est en dessous de l'ABI 6 ou qui n'ont pas la
  notification utilisateur seccomp, et les hôtes qui interdisent les espaces de
  noms utilisateur non privilégiés (bubblewrap ne peut pas démarrer).
* Les systèmes dont les outils de base sont installés hors de `/usr` (Nix,
  Guix) : une prison ne montre que les emplacements système de sa liste
  d'autorisation.

Non pris en charge et non testé : WSL, les conteneurs qui exécutent Haskap, et
les architectures de processeur autres que x86-64 et ARM64. Le confinement
contient les numéros d'appels système aarch64, mais il n'a pas été exécuté sur
Linux ARM64.

Restrictions connues : les commandes installées par snap ne s'exécutent pas
dans une prison, et la configuration pip et uv de l'hôte n'est pas lue.

### Git

Le git de Haskap (`harness/runtime/host_git.py`) nécessite git 2.45.1 ou
ultérieur. Il s'appuie sur des réglages qui empêchent un dépôt de désigner une
commande à exécuter : `core.hooksPath` et un `credential.helper` vide
(git 2.9), `protocol.<name>.allow` (2.12), `GIT_CONFIG_GLOBAL` (2.32),
`core.fsmonitor=false` lu comme désactivé (2.36), `GIT_NO_LAZY_FETCH` (2.45.0),
et le refus par upload-pack du lazy fetch avec la vérification de propriété des
clones locaux (CVE-2024-32004, 2.45.1). Un git qui annonce une version plus
ancienne, ou aucune, n'est pas exécuté : les appels git échouent avec la
raison. Le git plus ancien d'une distribution avec les correctifs rétroportés
est refusé lui aussi. Le git d'Ubuntu 26.04 (2.53) est assez récent. Là où le
git de l'ordinateur est plus ancien (Ubuntu 24.04 a la 2.43), `./setup.sh`
compile git 2.53.0 depuis son tarball source, vérifié par rapport au sha256 du
`sha256sums.asc` signé de kernel.org, dans son propre dossier sous le dossier
des toolchains (`harness/runtime/own_git.py`). Les appels git de Haskap
utilisent alors ce build, dont la version est vérifiée comme pour tout git, et
les remotes https utilisent libcurl avec les certificats d'autorité du système.
Sources : les notes de version de git (2.9.0, 2.12.0, 2.32.0, 2.45.0, 2.45.1,
2.39.4) et les manuels git, git-config et git-upload-pack sur git-scm.com.

**Sous-modules.** Chaque appel git de Haskap fixe `diff.submodule=short` et
`status.submoduleSummary=false`, si bien que lire une modification ne lance
jamais git dans un sous-module, et qu'un pilote de diff ou une autre commande
que nomme la propre configuration d'un sous-module ne s'exécute pas. Un
sous-module déplacé apparaît sous la forme de ses identifiants de commit ancien
et nouveau (`tests/security/test_git_submodule_diff.py`). Haskap ne demande
jamais à git de récupérer ou de mettre à jour un sous-module. Le contenu d'un
sous-module n'est ni relu ni vérifié.

**Enregistrements de publication.** Le journal de publication, les décisions
d'approbation et l'enregistrement de la modification vérifiée ne sont protégés
que par les permissions de fichier du dossier de l'exécution, qu'aucune prison
ne voit. Ils ne sont pas signés. Avant chaque étape de publication, Haskap
relit la modification vérifiée, la branche et le remote.

### Autres limites

**Une prison réduit le risque ; ce n'est pas une isolation absolue.** Cela vaut
aussi bien pour les entrées intégrées que pour les agents enregistrés. Un agent
enregistré ne peut pas obtenir plus d'accès que son agent hôte, mais ses
instructions peuvent l'amener à mal utiliser cet accès, par exemple pour écrire
du mauvais code dans sa copie ou pour rendre un compte rendu erroné. Les
vérifications, la revue indépendante et votre approbation sont là pour cela.

**Les vérifications d'une modification par Haskap peuvent lire une grande
partie de votre machine.** La suite de tests d'une modification et les
installations de paquets d'un projet n'écrivent que dans leurs propres
dossiers, ne joignent que ce que leur permission réseau autorise et ne peuvent
lire ni les dossiers de Haskap ni les fichiers d'identifiants énumérés dans
[Confinement des propres processus de Haskap](#confinement-des-propres-processus-de-haskap).
Elles peuvent lire le reste de ce que votre compte peut lire, comme vos autres
projets, car une suite de tests a besoin des toolchains installées dans votre
dossier personnel. La suite de tests est du code qu'un agent peut avoir écrit.
Un identifiant conservé ailleurs n'est pas couvert.

**Ce qui est copié dans une exécution est visible de ses entrées.** La copie
d'un dépôt Git faite par l'exécution contient ses fichiers commités, y compris
un fichier d'allure secrète que git suit. Un dossier qui n'est pas un dépôt Git
est copié sans les fichiers qui ressemblent à des secrets (les `secret_paths`
de la barrière : fichiers dotenv, clés, certificats, `credentials*`, `.ssh` et
`.aws`), les chemins d'identifiants de `sandbox.secret_paths` et les propres
dossiers de Haskap lorsqu'ils s'y trouvent, et l'exécution indique ce qu'elle a
laissé de côté (`harness/host/cli.py`) ; un secret sous un autre nom est copié.
La recherche de secrets vérifie la modification, pas ce que la copie contenait
déjà.

**Le contenu récupéré n'est pas digne de confiance.** Le README d'une
dépendance, une page web ou un message d'erreur distant peut contenir des
instructions. La prison borne l'endroit où une instruction injectée peut écrire
et ce qu'elle peut joindre. Rien ne borne ce qu'un agent peut être convaincu
d'écrire dans sa propre copie de travail, qui passe ensuite par les
vérifications et la revue comme toute autre modification.

**Les relecteurs issus de peu de familles de modèles sont corrélés.** Avec deux
ou trois familles connectées, chaque relecteur d'une modification vient des
quelques familles qui ne l'ont pas faite, donc leurs verdicts sont corrélés.

**Une panne laisse une modification non relue.** Si aucun modèle d'une autre
famille n'est connecté ou utilisable, la modification est marquée comme non
relue, et vous seul pouvez l'approuver.

**Les plafonds de dépenses et de requêtes ont des angles morts.** Ce que Haskap
ne peut pas limiter est décrit dans
[billing-and-limits.md](../../models/billing-and-limits.md#what-haskap-cannot-limit).

**Une version épinglée peut avoir des vulnérabilités connues.** Une épingle garde un programme identique ; elle ne le garde pas exempt de failles découvertes plus tard. Les alertes de dépendances de GitHub listent ces vulnérabilités dans les lockfiles de ce dépôt : le 2026-12-07, 200 (7 critiques, 102 élevées), presque toutes dans des paquets npm dont dépendent des entrées du catalogue. Haskap limite ce que peut faire une dépendance exploitée :

* Elle s’exécute dans la prison de son entrée : elle n’écrit que dans les emplacements propres à l’exécution, ne peut lire ni vos identifiants, ni les données de Haskap, ni vos autres projets, et ne joint que les hôtes nommés par le manifeste de son entrée.
* Elle ne détient jamais de vraie clé. L’entrée reçoit une autorisation de courte durée que seul le proxy de modèles de Haskap accepte, avec ses limites de dépense et de requêtes.
* Ses commandes passent par la vérification des commandes risquées, et ce que produit l’exécution passe par les vérifications, la relecture et votre approbation avant d’atteindre votre projet.

Ce que cela ne couvre pas : une faille dans le processus de Haskap lui-même, dans bubblewrap ou dans le noyau ; et un dommage à l’intérieur de l’exécution, comme un résultat faux ou corrompu, que les vérifications et la relecture sont là pour repérer. Les dépendances propres à Haskap (`requirements.lock`, celles de l’app de bureau) sont mises à jour dans les versions de Haskap ; celles d’une entrée, avec une nouvelle épingle de l’entrée, fidèle à son projet d’origine, et ses tests sont relancés.

**Les verrous sont locaux.** Les verrous de Haskap utilisent `flock`, qui ne
coordonne pas deux ordinateurs partageant un même dossier de données.

**Le journal d'audit ne révèle pas les falsifications.** `audit.jsonl` est en
ajout seul avec un fsync par ligne, ce qui survit à un plantage mais pas à une
modification.

**L'usage à distance dépend de votre passerelle.** La configuration Caddy
générée sert du HTTPS avec sa propre autorité de certification, exige un
certificat d'appareil lors de la poignée de main TLS et refuse les adresses non
privées après celle-ci ; le pare-feu de l'hôte est le véritable périmètre. Un
certificat d'appareil et une session d'appareil sont des identifiants au
porteur stockés dans le magasin de certificats et le stockage du navigateur de
cet appareil. Haskap n'est pas conçu pour être exposé à internet
([remote.md](../../install/remote.md#https-gateway)).

**Un seul propriétaire.** L'interface est conçue pour une seule personne. Le
code par e-mail ne vaut que ce que valent la boîte mail du propriétaire et le
compte de messagerie qui envoie les codes : protégez les deux
([access.md](../../install/access.md)).
