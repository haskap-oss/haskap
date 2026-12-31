<h1 align="center">Contribuer à Haskap</h1>

<p align="center">
  <a href="../../../.github/CONTRIBUTING.md">English</a> ·
  <a href="../zh-CN/CONTRIBUTING.md">简体中文</a> ·
  <a href="../es/CONTRIBUTING.md">Español</a> ·
  <a href="../hi/CONTRIBUTING.md">हिन्दी</a> ·
  <a href="../pt-BR/CONTRIBUTING.md">Português (Brasil)</a> ·
  <b>Français</b> ·
  <a href="../ja/CONTRIBUTING.md">日本語</a> ·
  <a href="../ko/CONTRIBUTING.md">한국어</a> ·
  <a href="../de/CONTRIBUTING.md">Deutsch</a> ·
  <a href="../he/CONTRIBUTING.md">עברית</a> ·
  <a href="../ar/CONTRIBUTING.md">العربية</a> ·
  <a href="../id/CONTRIBUTING.md">Bahasa Indonesia</a> ·
  <a href="../ru/CONTRIBUTING.md">Русский</a> ·
  <a href="../tr/CONTRIBUTING.md">Türkçe</a> ·
  <a href="../vi/CONTRIBUTING.md">Tiếng Việt</a> ·
  <a href="../pl/CONTRIBUTING.md">Polski</a>
</p>

<p align="center">
  <i>Ce document est une traduction de <a href="../../../.github/CONTRIBUTING.md">l'original anglais</a> ; en cas de divergence, c'est la version anglaise qui fait foi.</i>
</p>

Merci de passer par ici. Haskap n'en est qu'à ses débuts, et toute aide, petite ou grande, change
vraiment les choses : un rapport de bug, un correctif, une traduction, du travail sur les versions
Mac ou Windows, une nouvelle entrée du catalogue, ou une fonctionnalité qui vous manque. Cette page
explique ce que Haskap veut être, comment le faire tourner, et ce que nous attendons d'une pull
request.

## Ce que nous construisons

Construire un logiciel demande beaucoup d'étapes : façonner l'idée, planifier, écrire le code,
tester, faire les vérifications de sécurité, relire et livrer. Beaucoup de projets open source font
une de ces étapes vraiment bien. Haskap les rassemble. Chaque étape va au projet qui la fait le
mieux, les projets sont enchaînés en un seul pipeline, et le tout se pilote depuis une
conversation, avec vos propres modèles et sur vos propres machines.

Haskap ne cherche pas à remplacer ces projets ni à refaire ce qu'ils font. C'est la couche autour
d'eux : le bac à sable, le plafond de dépenses, les connexions aux modèles, les workflows et
l'étape d'approbation à la fin. Quand une tâche demande un nouveau type d'outil, la réponse est en
général une nouvelle entrée du catalogue, pas du nouveau code dans Haskap qui ferait le travail
lui-même.

## La promesse dont tout le reste découle

Chaque projet du catalogue doit fonctionner exactement comme il le fait sans Haskap : chaque
fonctionnalité, chaque mode et chaque agent pris en charge, avec chaque connexion de modèle et
partout où il peut s'exécuter. Si quelque chose qu'un projet d'origine sait faire ne marche pas
dans Haskap, c'est un bug de son adaptateur. Merci de le corriger ou de le signaler, plutôt que de
le noter comme une limitation. Avant de travailler sur une entrée, prenez le temps de bien lire le
projet d'origine (son README, sa documentation, sa configuration et ses options en ligne de
commande), pour savoir tout ce qu'il est censé faire. Si une fonctionnalité a besoin de quelque
chose que la personne doit fournir, comme son propre compte ou l'acceptation d'une licence, Haskap
le lui demande. La fonctionnalité n'est pas abandonnée.

Quelques règles en découlent :

- Le code d'origine n'est jamais modifié. Chaque entrée exécute le code source d'origine à un commit
  épinglé, vérifié par son hash. Haskap change ce qui entoure un projet, pas le projet lui-même.
- Tout est épinglé et rien ne se met à jour tout seul. Une version plus récente du projet d'origine arrive
  sous la forme d'une nouvelle épingle, avec son adaptateur revérifié et ses tests relancés.
- Les clés et les comptes viennent toujours de la personne elle-même, via le système de comptes de
  Haskap. N'intégrez jamais la clé d'essai ou les identifiants par défaut d'un projet d'origine.
- Chaque entrée a droit aux mêmes contrôles : le bac à sable, les plafonds de dépenses et de
  requêtes, la vérification des commandes risquées, les vérifications de ce qu'elle a produit, et
  l'approbation. Les adaptateurs ne diffèrent que par la façon de les appliquer.
- La sécurité est imposée par le système, pas fondée sur la confiance. Si un bac à sable ou une
  vérification ne peut pas être mis en place, l'exécution ne démarre pas, et rien ne se rabat
  discrètement sur une solution plus faible. Haskap n'a jamais besoin de droits administrateur pour
  son propre usage.

Nous tenons aussi beaucoup à ce que Haskap soit agréable à utiliser. On doit pouvoir dire ce qu'on
veut, choisir parmi des options simples et comprendre ce qui se passe, sans lire de fichier de
configuration ni ouvrir de terminal.

## Mise en route

Il vous faut Linux sur x86-64 avec un noyau 6.12 ou plus récent. macOS fonctionne aussi, mais
l'essentiel du développement se fait côté Linux.

```bash
git clone https://github.com/haskap-oss/haskap
cd haskap
./setup.sh
```

`setup.sh` installe ce qui manque et vérifie chaque téléchargement par rapport à son hash épinglé.
Vous pouvez le relancer à tout moment pour reprendre ou réparer une installation. Il compile
aussi les parties de Haskap écrites en Rust (`harness/platform/`), avec votre propre Rust ou, s'il manque ou
est trop ancien, avec une version épinglée qu'il télécharge. Après avoir modifié ce code Rust, relancez-le.

Pour essayer l'interface sans aucune clé, lancez `make demo-empty`. Cela démarre la vraie
application avec des agents scriptés et des substituts locaux : rien n'appelle de modèle et rien ne
quitte votre ordinateur.

Les tests passent par `scripts/run_tests.py`. Lancez ceux de la partie que vous avez modifiée, par
exemple :

```bash
.venv/bin/python scripts/run_tests.py -n 4 tests/ui/test_projects_ui.py
```

Toute la suite doit passer avant qu'un changement soit fusionné. Elle est grosse, donc inutile de
la lancer en entier pendant que vous travaillez.

## Comment aider

**Bugs.** Ouvrez une issue avec le formulaire de rapport de bug. Dites ce que vous avez fait, ce
que vous attendiez et ce qui s'est passé, ainsi que votre système d'exploitation et la façon dont
vous avez installé Haskap. Les correctifs sont les bienvenus, et les petits sont une bonne façon de
découvrir le code.

**Mac et Windows.** Linux passe en premier, puis macOS, puis Windows, et chacun doit tenir la même
promesse avant qu'on le considère comme terminé. Si vous êtes sur un Mac ou un PC Windows, tester
et corriger des choses là-dessus fait partie du travail le plus utile en ce moment.
[TO-DO.md](../../../TO-DO.md) liste les points ouverts.

**Traductions.** L'application existe en 15 langues, et chaque texte qu'elle contient est traduit
dans toutes, dans `harness/ui/words/<code>.json` (certains textes ont aussi une version Mac). Si
vous modifiez ou ajoutez du texte dans l'application, il faut aussi le traduire. Des locuteurs
natifs qui relisent les traductions existantes, ça aiderait énormément. La documentation reste en
anglais, à part le README, la page sur la sécurité et ce guide, qui sont traduits sous `docs/i18n/`.
Toute modification de l'un d'eux doit être reportée dans les 15 traductions.

**Entrées du catalogue.** Chaque entrée est un projet d'origine épinglé dans
`catalog_upstream/<id>/` plus un adaptateur dans `adapters/<id>_adapter/`.
[Comment une entrée est construite](../../guides/entries.md#how-an-entry-is-built) en détaille les
morceaux. Regardez un adaptateur existant pour un projet du même genre avant d'en commencer un
nouveau. Une nouvelle entrée est livrée dans l'installation Full ; l'équipe Haskap examine quelles entrées méritent une place dans Light ou Medium ([Tailles d'installation](../../install/sizes.md)).

**Fonctionnalités.** Pour tout ce qui dépasse un correctif, ouvrez d'abord une issue, pour qu'on
puisse discuter de la façon dont ça s'intègre avant que vous y passiez du temps.

Une nouvelle fonctionnalité de Haskap lui-même arrive comme l'une des [Expériences](../../guides/experiments.md) : cachée, ses routes refusées, jusqu'à ce que la personne installe les Expériences, et elle n'en sort que lorsque l'équipe Haskap la juge prête. Une entrée du catalogue nouvelle ou mise à jour, et un correctif, n'y vont pas. [AGENTS.md](../../../AGENTS.md) explique comment faire, pour vous et pour votre agent de code.

## Comment un projet entre dans le catalogue

Ajouter un projet open source, ou le passer à une version plus récente, suit toujours les mêmes
étapes :

1. **Tout lire.** Son README, sa documentation, sa configuration, ses options en ligne de commande,
   ses plugins, ses connecteurs et ses extras optionnels, pour savoir tout ce qu'il sait faire.
2. **Vérifier sa licence.** Une licence libre va dans le catalogue principal. Une licence qui n'est
   pas libre, mais qui permet quand même de le redistribuer, va dans la zone non libre, comme le
   fait Debian. Des conditions qui interdisent de le redistribuer, ou de l'utiliser avec d'autres
   outils, le laissent dehors.
3. **L'épingler, sans le modifier.** Importez-le à un commit épinglé avec
   `scripts/upstream_import.py` (un tag de version quand il y en a un). Seul son enregistrement,
   avec le hash de l'arborescence, est commité. Tout ce qu'il installe est aussi épinglé par hash,
   avec les mises à jour automatiques et la télémétrie désactivées.
4. **Faire marcher chaque fonctionnalité.** Installez ce dont chaque fonctionnalité a besoin. Chaque
   service qu'il peut utiliser (une connexion GitHub, Sentry, Notion, un fournisseur d'images ou de
   voix) a un compte dans `adapters/<id>_adapter/accounts.yaml`, listé sous `accounts:` dans le manifeste
   avec ce à quoi il sert. La personne le connecte une fois dans la Configuration de l'entrée, et
   les exécutions l'utilisent ensuite. Les connecteurs hébergés sont déclarés dans
   `pack.remote_mcp`, avec OAuth dans le navigateur de la personne quand le service l'utilise.
   Hermes Agent et Knowledge Work Data sont de bons exemples. Ne marquez jamais une fonctionnalité
   comme indisponible parce qu'elle demande un compte. Seul un vrai blocage, comme des conditions
   d'un fournisseur qui l'interdisent, devient un avis dans le catalogue, avec la raison.
5. **Lui donner les contrôles de Haskap.** Il s'exécute dans le bac à sable avec les mêmes
   plafonds, vérifications des commandes, vérifications des résultats et la même approbation que
   toute autre entrée. Là où Haskap fait quelque chose lui-même (ouvrir une pull request après votre
   approbation, une version plus récente sous la forme d'une nouvelle épingle), cela remplace la
   façon de faire propre à l'entrée.
6. **Le rendre facile à trouver.** Ajoutez sa ligne au guide du catalogue, ses skills et ses lignes
   "People ask for this when" (on le demande quand) à la recherche d'outils
   (`scripts/tool_search_skills.py`, `scripts/tool_search_lines.py`), ses étoiles, ses tailles et
   sa mention tierce partie, et ses textes du catalogue dans les 15 langues.
7. **Le tester.** Ajoutez des tests hors ligne pour lui, et lancez-le en vrai
   (`scripts/live_entry.py`) quand il utilise un modèle, en notant dans son manifeste les requêtes
   qu'il a faites.

[Fonctionnalité complète](../../guides/entries.md#full-functionality)
et [Comment une entrée est construite](../../guides/entries.md#how-an-entry-is-built)
détaillent chaque partie.

## Écrire le changement

- Ajoutez ou mettez à jour des tests pour ce que vous changez.
- Si votre changement laisse du code que plus rien n'utilise, supprimez-le. « Inutilisé » veut
  dire que rien de ce qu'une personne peut atteindre aujourd'hui (l'application, la ligne de
  commande, un workflow intégré, une commande lancée par un agent) ne finit par l'appeler.
- Haskap n'a pas encore eu de version stable, donc il n'y a pas de code de migration ou de
  compatibilité pour des données qui n'ont existé que pendant le développement. Changez les formats
  directement.
- Chaque fichier commence par un court commentaire d'en-tête (son chemin, à quoi il sert et ce qui
  l'utilise), et chaque fonction a un commentaire au-dessus d'elle. Reprenez le style des fichiers
  voisins.
- Une partie du backend de Haskap est une bibliothèque Rust, `harness/platform/shared/native/`. Elle n'a pas de
  copie en Python : le reste de Haskap et chaque adaptateur importent le module Python placé devant
  elle (par exemple `harness/entries/kinds.py`). Les adaptateurs s'écrivent en Python.
- Les programmes Rust de `harness/platform/` reproduisent du code Python qui reste en place comme solution de
  repli. Si vous modifiez l'un, modifiez l'autre. Les tests de comparaison
  (`tests/entries/test_exec_guard_rust.py` et `tests/entries/test_native_helpers.py`) vérifient
  qu'ils se comportent toujours de la même façon.
- Dans l'interface, écrivez pour la personne qui l'utilise, avec des mots simples. La barre
  latérale peut se trouver d'un côté ou de l'autre, donc tout ce qui flotte dans un coin doit aller
  du côté opposé. L'arabe et l'hébreu inversent la mise en page, alors vérifiez aussi votre
  changement dans l'une de ces langues.
- Ne commitez jamais d'identifiants ni de données personnelles.

## Envoyer une pull request

Limitez chaque pull request à un seul changement. Dans la description, dites ce qui change pour
quelqu'un qui utilise Haskap et comment vous l'avez testé, y compris ce que vous n'avez pas pu
tester, comme un autre système d'exploitation ou un compte que vous n'avez pas. Le modèle de pull
request contient une courte checklist tirée de cette page.

Dans ce dépôt, les messages de commit tiennent en une phrase simple qui décrit ce que Haskap fait
désormais. Jetez un œil à `git log` pour des exemples.

Si vous trouvez un problème de sécurité, merci de ne pas le publier dans une issue publique.
Signalez-le plutôt en privé via les security advisories de GitHub pour ce dépôt.

En contribuant, vous acceptez que votre travail soit sous licence Apache-2.0, comme le reste de
Haskap ([LICENSE](../../../LICENSE)).
