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
  <b>Français</b> ·
  <a href="../ja/README.md">日本語</a> ·
  <a href="../ko/README.md">한국어</a> ·
  <a href="../de/README.md">Deutsch</a> ·
  <a href="../he/README.md">עברית</a> ·
  <a href="../ar/README.md">العربية</a> ·
  <a href="../id/README.md">Bahasa Indonesia</a> ·
  <a href="../ru/README.md">Русский</a> ·
  <a href="../tr/README.md">Türkçe</a> ·
  <a href="../vi/README.md">Tiếng Việt</a> ·
  <a href="../pl/README.md">Polski</a>
</p>

<p align="center">
  <i>Ce document est une traduction de <a href="../../../README.md">l'original anglais</a> ; en cas de divergence, c'est la version anglaise qui fait foi.</i>
</p>

<p align="center">
  Une usine logicielle open source : les meilleurs projets d'IA open source, chacun utilisé pour la
  partie du travail qu'il fait le mieux, enchaînés en un seul pipeline, de votre idée jusqu'à une
  pull request fusionnée. Exécutés sans modification sur votre propre ordinateur, chacun sous les
  mêmes contrôles : un bac à sable, votre plafond de dépenses, et rien n'est conservé tant que vous
  ne l'avez pas approuvé.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap fonctionne sous Linux et macOS. Attendez-vous à des bugs et à des changements.

## Ce que fait Haskap

Bien construire un logiciel demande de nombreuses étapes : façonner l'idée, planifier, écrire le
code, le tester, y rechercher des problèmes de sécurité, le relire et le livrer. Les outils
tout-en-un font bien certaines de ces étapes et ne traitent le reste qu'accessoirement. Haskap
confie chaque étape à un projet open source conçu exactement pour elle, déjà utilisé et éprouvé par
de nombreuses personnes, et les enchaîne en un seul pipeline que vous lancez depuis une
conversation.

- **En discuter avant de lancer quoi que ce soit.** Commencez une conversation et @mentionnez des
  agents pour mettre d'abord l'idée à l'épreuve : le Critic, le **Red team**,
  l'**Assumption auditor**, le **Novelty analyst** et le Reviewer, ou des agents que vous avez
  créés vous-même. Rien ne démarre tant que vous ne l'avez pas dit
  ([Agents](../../guides/agents.md)).
- **Un plan construit à partir du catalogue.** Décrivez ce que vous voulez. Haskap demande ce dont
  il a besoin et propose un workflow à partir de 113 entrées du catalogue : agents de code (Claude
  Code, Codex, OpenHands, Aider et d'autres), scanners de sécurité (Trivy, Gitleaks, OSV-Scanner,
  Opengrep), outils de recherche, de documentation et de médias, et packs de skills. Chacune est
  épinglée à une version et exécutée exactement comme ses auteurs l'ont conçue ([Entrées du
  catalogue](../../guides/entries.md)).
- **De l'idée à la pull request fusionnée.** Une exécution construit la modification, lance les
  tests, la vérifie et la fait relire par un modèle d'une autre famille. Vous l'approuvez, Haskap
  ouvre la pull request et suit ses vérifications et ses relectures jusqu'à ce que vous la
  fusionniez. Une vérification en échec propose **Corriger**
  ([Workflows](../../guides/workflows.md)).
- **Les mêmes contrôles pour chaque outil.** Chaque entrée s'exécute dans son propre bac à sable,
  sur vos connexions, dans un seul plafond de dépenses, avec ses commandes risquées vérifiées et ce
  qu'elle a produit vérifié. Rien n'est conservé tant que vous ne l'avez pas approuvé
  ([Sécurité](security.md)).
- **Vos propres agents et workflows.** Demandez à Haskap de créer un agent pour une tâche que vous
  faites souvent, ou enregistrez un workflow qui vous plaît. @mentionnez vos agents dans n'importe
  quelle conversation, utilisez-les comme étapes, et exportez ou importez agents et workflows pour
  les partager.
- **Vos modèles, vos machines.** Utilisez un abonnement Claude, ChatGPT, GitHub Copilot, Kimi ou
  GLM, une clé d'API, OpenRouter ou un modèle local ([Fournisseurs de
  modèles](../../models/providers.md)). Exécutez sur cet ordinateur, dans une VM sur celui-ci, ou
  sur une autre machine que vous ajoutez ([Machines](../../guides/machines.md)).
- **Tout le monde peut ajouter un projet.** Le catalogue s'enrichit par pull request : un projet
  open source ajouté comme entrée bénéficie aussitôt du bac à sable, des limites, des connexions aux
  modèles et des workflows ([Contribuer](CONTRIBUTING.md)).

## Installation

Sous Linux, il vous faut une machine x86-64 avec un noyau 6.12 ou plus récent. ARM64 fonctionne depuis les sources mais n'a pas
été vérifié de bout en bout. Pour l'application Mac, voir [macOS](../../install/macos.md). La prise en charge native de Windows
est expérimentale, sans Docker, WSL ni machine virtuelle ; voir [Windows](../../install/windows.md).

### Application de bureau (.deb)

Téléchargez le `.deb` depuis les [Releases](https://github.com/haskap-oss/haskap/releases), puis :

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Ou construisez vous-même le paquet depuis une copie du code source avec `make deb` ; voir [Construire les paquets](../../install/desktop-app.md#build-the-packages).

Ouvrez **Haskap OSS** depuis le menu des applications. Au premier démarrage, il examine cet ordinateur et
demande quelle taille installer (**Light**, **Medium** ou **Full**) ; rien n'est installé tant que vous n'avez pas
choisi. Il ouvre ensuite Haskap. Pour le désinstaller : `sudo apt remove haskap-desktop`.

[Tailles d'installation](../../install/sizes.md) liste les entrées de chaque taille et l'espace disque que chacune occupe.

### Application Mac

L'application Mac s'exécute nativement, sans machine virtuelle. Téléchargez-la depuis les
[Releases](https://github.com/haskap-oss/haskap/releases), puis lisez [macOS](../../install/macos.md)
pour la première ouverture, ce qui s'exécute sur un Mac et la façon dont les exécutions sont confinées.

### Depuis les sources

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` installe ce qui manque, vérifie chaque téléchargement par rapport à son hash épinglé, et
ouvre Haskap dans votre navigateur. Relancez-le à tout moment pour reprendre ou réparer une
installation. `./setup.sh --required-only` ignore les entrées du catalogue, et
`./setup.sh status` affiche ce qui est installé. Détails : [Premiers pas](../../install/getting-started.md).

## Premier démarrage

1. Appuyez sur **Démarrer sur cet ordinateur** : aucun compte n'est nécessaire. Pour ouvrir Haskap depuis un autre
   appareil, ajoutez plus tard la connexion dans **Réglages, Accès et appareils** ([Accès](../../install/access.md)).
2. Connectez un modèle dans **Settings, Models** (Réglages, Modèles).
3. Décrivez ce que vous voulez dans une nouvelle conversation.

## Modes d'approbation

Haskap vérifie ce qu'une exécution a produit avant que quoi que ce soit ne soit conservé. Le mode d'approbation décide de ce qu'il fait sans vous demander. Choisissez-le avec la pastille à côté du bouton d'envoi ; **Demander** est le mode par défaut.

| | **Demander** | **Si les vérifications passent** | **Tout automatique** |
|---|---|---|---|
| Conserver ce qu'une exécution a produit | vous demande | le conserve si toutes les vérifications ont réussi, sinon demande | le conserve et vous dit ce que les vérifications ont trouvé |
| Changer le plan d'une exécution en cours | vous demande | vous demande | le change et le dit dans la conversation |
| Relever le plafond de dépenses d'une exécution, ou le nombre de fois que son plan peut changer | vous demande | vous demande | le relève quand la suite en vaut la peine, et le dit |
| Push vers GitHub | vous demande | vous demande | vous demande |
| Une action au risque **Très élevé** : une action qui publie, paie ou ne peut pas être annulée | vous demande | vous demande | vous demande |

Dans tous les modes, l'objectif et les vérifications de la fin restent tels quels, et votre plafond quotidien de dépenses pour les clés d'API s'applique. Un nouveau mode s'applique à toute exécution dont les vérifications se terminent à partir de ce moment ([Comment Haskap pilote une exécution](../../guides/workflows.md#haskap-drives-the-run)).

## Documentation

- [Premiers pas](../../install/getting-started.md)
- [Entrées du catalogue](../../guides/entries.md)
- [Fournisseurs de modèles](../../models/providers.md) et [règles des fournisseurs](../../models/providers-policy.md)
- [Facturation et limites](../../models/billing-and-limits.md)
- [Sécurité](security.md)
- [macOS](../../install/macos.md)
- [Windows (expérimental)](../../install/windows.md)
- [Dépannage](../../install/troubleshooting.md)
- [Toute la documentation](../../README.md)

## Libre et non libre

Haskap, et tout ce que contient ce dépôt en dehors de `nonfree_upstream/`, est open source.
Les entrées dont la licence n'est pas libre (par exemple réservée à un usage non commercial) se trouvent dans
`nonfree_upstream/` sous leurs propres licences, et Haskap demande votre accord avant qu'un plan n'en utilise une.
Rien dans Haskap n'en a besoin. Voir [Entrées libres et non libres](../../guides/entries.md#free-and-non-free-entries)
et [Conformité](../../reference/compliance.md).

Licence : Apache-2.0 ([LICENSE](../../../LICENSE)). [Mentions des tiers](../../../THIRD_PARTY_NOTICES.md).

## Contribuer

Vous voulez aider ? Lisez d'abord [Contribuer à Haskap](CONTRIBUTING.md) : ce guide explique ce qu'est Haskap et les règles que suit chaque modification.
