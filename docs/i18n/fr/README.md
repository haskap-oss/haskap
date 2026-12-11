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
  Des agents et des workflows d'IA open source populaires, exécutés sans modification sur votre propre ordinateur Linux ou Mac,
  chacun sous les mêmes contrôles : son propre bac à sable, votre plafond de dépenses, et rien n'est conservé
  tant que vous ne l'avez pas approuvé.
</p>

<p align="center">
  <img alt="Version 0.7.0-alpha.1" src="https://img.shields.io/badge/version-0.7.0--alpha.1-526B98">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-c9822b">
  <img alt="Platform: Linux and macOS" src="https://img.shields.io/badge/platform-Linux%20and%20macOS-5c6670">
  <img alt="Licence: Apache-2.0" src="https://img.shields.io/badge/licence-Apache--2.0-5c6670">
</p>

> **Alpha.** Haskap fonctionne sous Linux et macOS. Attendez-vous à des bugs et à des changements.

## Ce que fait Haskap

- **Un catalogue de projets open source.** Agents de code, outils de recherche, scanners de sécurité,
  packs de skills et plus encore, chacun épinglé à une version et exécuté exactement comme ses auteurs l'ont conçu
  ([Entrées du catalogue](../../guides/entries.md)).
- **Une seule conversation.** Décrivez ce que vous voulez. Haskap demande ce dont il a besoin, propose un plan
  qui s'appuie sur ce qui est installé, et l'exécute quand vous appuyez sur Start run (lancer l'exécution).
- **Les mêmes contrôles pour chaque entrée.** Chaque exécution est isolée dans un bac à sable, utilise vos connexions,
  reste dans votre plafond de dépenses, voit ses commandes risquées vérifiées, et ce qu'elle a produit
  est vérifié. Vous approuvez le résultat avant que quoi que ce soit ne soit conservé ([Sécurité](security.md)).
- **Vos propres agents et workflows.** Demandez à Haskap de créer un agent pour une tâche que vous faites souvent,
  puis @mentionnez-le dans n'importe quelle conversation ou utilisez-le comme étape d'un workflow
  ([Agents](../../guides/agents.md), [Workflows](../../guides/workflows.md)).
- **Vos modèles.** Connectez un abonnement Claude, ChatGPT, Kimi ou GLM, GitHub Copilot (expérimental),
  OpenRouter, une clé d'API, ou un serveur de modèles local comme Ollama ou llama.cpp dans Settings, Models
  ([Fournisseurs de modèles](../../models/providers.md)).
- **Où exécuter.** Exécutez une étape sur cet ordinateur, dans une VM Linux qu'il héberge, ou sur un autre
  ordinateur ou serveur que vous ajoutez dans Settings, Machines, avec les mêmes contrôles partout
  ([Machines](../../guides/machines.md)).
- **Équipes.** Partagez une conversation avec des personnes de confiance, chacune sur son propre Haskap ; le
  Haskap de l'hôte garde le plan et l'exécute ([Équipes](../../guides/crews.md)).
- **Depuis vos autres appareils.** Ouvrez Haskap depuis votre téléphone ou un autre ordinateur, chez vous ou
  via un VPN comme Tailscale ; le travail continue de s'exécuter sur cet ordinateur ([Accès à
  distance](../../install/remote.md)).
- **De l'aide sur chaque page.** Le bouton **?** répond aux questions sur Haskap à partir de sa propre
  documentation ([Assistant d'aide](../../guides/help-assistant.md)). Les pages de Haskap existent en 16
  langues.

## Installation

Sous Linux, il vous faut une machine x86-64 avec un noyau 6.12 ou plus récent. ARM64 fonctionne depuis les sources mais n'a pas
été vérifié de bout en bout. Pour l'application Mac, voir [macOS](../../install/macos.md). La prise en charge native de Windows
est expérimentale et doit être activée explicitement ; voir [Windows](../../install/windows.md).

### Application de bureau (.deb)

Téléchargez le `.deb` depuis les [Releases](https://github.com/haskap-oss/haskap/releases), puis :

```bash
sudo apt install ./Haskap-0.7.0-alpha.1-linux-amd64.deb
```

Ouvrez **Haskap OSS** depuis le menu des applications. Au premier démarrage, il examine cet ordinateur et
demande quelle taille installer (**Light**, **Medium** ou **Full**) ; rien n'est installé tant que vous n'avez pas
choisi. Il vous demande ensuite de configurer le propriétaire. Pour le désinstaller : `sudo apt remove haskap-desktop`.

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
`./setup.sh check` affiche ce qui est installé. Détails : [Premiers pas](../../install/getting-started.md).

## Premier démarrage

1. Devenez le propriétaire : votre adresse Gmail, un mot de passe Haskap, un mot de passe d'application Gmail, puis le
   code que Haskap vous envoie par e-mail ([Connexion](../../install/access.md)).
2. Connectez un modèle dans **Settings, Models** (Réglages, Modèles).
3. Décrivez ce que vous voulez dans une nouvelle conversation.

## Documentation

- [Premiers pas](../../install/getting-started.md)
- [Entrées du catalogue](../../guides/entries.md)
- [Agents](../../guides/agents.md) et [workflows](../../guides/workflows.md)
- [Machines](../../guides/machines.md) et [équipes](../../guides/crews.md)
- [Accès à distance](../../install/remote.md)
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
et [Conformité](../../../COMPLIANCE.md).

Licence : Apache-2.0 ([LICENSE](../../../LICENSE)). [Mentions des tiers](../../../THIRD_PARTY_NOTICES.md).
