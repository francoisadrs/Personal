# PluginSync

Gestionnaire de plug-ins audio (AU, VST3, VST, CLAP, AAX) pour **deux Mac (ou plus)** qui n'ont jamais les mêmes plug-ins.

- Voir d'un coup d'œil **ce qui diffère** : plug-in manquant, versions différentes, formats différents.
- **Désinstaller** un plug-in de ce Mac en un clic. Il part à la Corbeille, donc c'est réversible.
- **Demander une action pour l'autre Mac**, même éteint : « installer là-bas », « désinstaller là-bas ». Elle s'exécute la prochaine fois que tu ouvres PluginSync sur ce Mac.
- **Ignorer** les différences voulues (par exemple une grosse banque de sons gardée seulement sur le Mac fixe).
- Garder **l'URL de téléchargement** d'un plug-in, ou **partager son bundle** pour l'installer en un clic sur l'autre Mac (plug-ins gratuits ou sans activation).

Pas d'abonnement, pas de compte, pas de serveur. Un seul fichier Python sans dépendance, et le dossier iCloud Drive sert de point de synchro.

## Installation : l'app PluginSync

PluginSync est une app Mac : elle a sa propre fenêtre, une icône dans le Dock, et on la trouve avec Spotlight ou le Launchpad. Ses données sont dans `iCloud Drive/PluginSync/`. Il suffit d'installer l'app sur chacun de tes deux Mac.

**Option A : la construire sur ton Mac (recommandé, aucun avertissement de sécurité)**

```bash
git clone https://github.com/francoisadrs/Personal.git
```

```bash
Personal/tools/pluginsync/app/build-app.sh
```

Le script compile l'app (Apple Silicon et Intel), l'installe dans **Applications** et l'ouvre. S'il manque les « outils de ligne de commande » d'Apple (gratuits), il lance leur installation : relance-le ensuite.

**Option B : télécharger l'app compilée**

Sur GitHub : onglet **Actions** → **PluginSync app** → dernière exécution → artefact **PluginSync-app**. Dézippe-le, glisse **PluginSync** dans Applications, puis :

```bash
xattr -dr com.apple.quarantine /Applications/PluginSync.app
```

Cette commande est nécessaire parce que l'app n'est pas signée par un compte développeur Apple. Sans elle, va dans **Réglages Système → Confidentialité et sécurité → Ouvrir quand même**.

> L'app utilise le Python d'Apple, fourni avec les outils de ligne de commande. Si ces outils manquent, l'app le détecte et propose de les installer.

**Sans l'app (toujours possible) :** `python3 pluginsync.py setup` crée aussi un `PluginSync.command` à double-cliquer, et l'interface s'ouvre alors dans le navigateur. Les deux façons de faire partagent les mêmes données.

> Tu utilises Dropbox ou Google Drive plutôt qu'iCloud ? `python3 pluginsync.py setup --sync-dir ~/Dropbox/PluginSync`, une fois par Mac : l'app suivra ce réglage.

## Utilisation

| Tu veux… | Dans l'interface |
|---|---|
| Voir les différences | Onglet **Différences** (par défaut) |
| Voir les plug-ins d'un éditeur (FabFilter, Native Instruments…) | Menu **Tous les éditeurs** à côté de la recherche, ou clic sur le nom de l'éditeur dans une ligne (re-clic pour retirer le filtre). Les compteurs des onglets suivent le filtre. |
| Supprimer un plug-in de ce Mac | **Désinstaller** dans la colonne de ce Mac. PluginSync propose ensuite de le retirer aussi de l'autre Mac. |
| Supprimer un plug-in de l'autre Mac | **Désinstaller là-bas** : la demande s'exécute à la prochaine ouverture sur l'autre Mac (bouton **Appliquer**) |
| Avoir un plug-in sur l'autre Mac | **Installer là-bas**, puis **Source…** pour coller la page de téléchargement de l'éditeur, ou **Partager le bundle** s'il est gratuit ou sans activation |
| Garder volontairement une différence | **Ignorer** |
| Que Logic voie les changements | Relancer Logic. En cas de souci, cliquer **Vider le cache AU**. |
| Rescanner / rechercher | **⌘R** / **⌘F** dans l'app |

Une demande « installer » sans bundle partagé reste en attente : tu lances l'installeur de l'éditeur et elle disparaît toute seule au scan suivant.

En ligne de commande :

```bash
python3 pluginsync.py status          # différences entre tes Mac
python3 pluginsync.py status --all --vendor FabFilter
python3 pluginsync.py uninstall "Pro-Q 3" --format VST3
python3 pluginsync.py apply           # exécute les demandes pour ce Mac
python3 pluginsync.py share Vital     # partage un bundle via le dossier synchronisé
```

## Retirer des formats (VST2, AAX…)

Un même plug-in est souvent installé en plusieurs formats : AU pour Logic, VST3, VST2, AAX pour Pro Tools… La plupart sont inutiles si tu n'utilises que Logic.

- **Règle commune :** bouton **Formats…**, puis décoche les formats dont tu ne veux plus (par exemple VST2 et AAX). La règle vaut pour tous tes Mac : chacun affiche un bandeau **« Formats à retirer de ce Mac »**. Tu y coches ou décoches chaque plug-in, puis **Retirer** : les bundles vont à la Corbeille, en une seule fois.
- **Au cas par cas :** le petit **×** sur un badge de format retire ce format, tout de suite sur ce Mac ou par une demande pour l'autre Mac. **↺** annule une demande. Un format barré est un format à retirer.
- **Garde-fou :** le dernier format d'un plug-in n'est jamais retiré par ce biais. Un vieux plug-in qui n'existe qu'en VST2 est conservé, avec la mention « seul format disponible : gardé ». Pour le supprimer vraiment, utilise **Désinstaller**.
- Les formats retirés ne comptent plus dans les différences entre Mac.
- Ne décoche pas l'**AU** si tu utilises Logic, GarageBand ou MainStage : ils n'utilisent que ce format. L'app te le rappelle.

En ligne de commande : `pluginsync.py formats --unwanted VST AAX`, puis `pluginsync.py formats --apply` sur chaque Mac.

## Mode maître / esclave

Par défaut, les deux Mac sont égaux : PluginSync montre les différences et tu décides au cas par cas. Si l'un des deux doit servir de **référence**, rends-le **maître**. Clique sur **Définir comme maître** sous son nom, depuis n'importe lequel des deux Mac.

- **Le maître** fait foi. Tu installes et désinstalles normalement dessus.
- **L'autre Mac** affiche le bandeau **« Aligner ce Mac sur le maître »**, avec la liste des écarts :
  - **Installer** ce que le maître a et pas lui : en un clic si un bundle est partagé, sinon avec un lien vers l'installeur de l'éditeur ;
  - **Désinstaller** ce qu'il a en trop (vers la Corbeille) ;
  - **Mettre à jour** les plug-ins plus anciens que sur le maître : avec l'installeur de l'éditeur.
- **Rien n'est automatique.** Tu coches ou décoches chaque écart, puis tu cliques sur **Aligner**. Un plug-in **ignoré** n'est jamais touché : pratique pour en garder un seulement sur l'esclave.
- **Ce que tu fais sur le maître se reporte** : si tu désinstalles un plug-in sur le maître, l'esclave se verra proposer de le retirer à sa prochaine ouverture.
- **Ce qui n'est pas corrigé :** une différence de **formats seuls** (AU contre AU + VST3) est affichée mais n'est pas corrigée. Un esclave **plus à jour** que le maître n'est jamais rétrogradé.
- **Sécurité :** si l'inventaire publié du maître est vide (scan raté, Mac réinstallé…), l'alignement est refusé.
- Tu peux changer de maître ou **retirer le rôle** à tout moment. Le dernier choix l'emporte, quel que soit le Mac qui l'a fait.

En ligne de commande : `pluginsync.py master "Mac Studio"` (ou `master aucun`), puis `pluginsync.py align` sur l'autre Mac.

## Comment ça marche (et pourquoi c'est robuste)

```
iCloud Drive/PluginSync/
├── PluginSync.command        double-clic pour lancer
├── pluginsync.py
├── machines/<mac>-<id>.json  inventaire de chaque Mac (écrit par ce Mac seulement)
├── journal/<id>.jsonl        demandes émises par chaque Mac (ajout seulement)
└── bundles/<plug-in>/        bundles partagés (optionnel)
```

- **Aucun conflit iCloud.** Chaque Mac n'écrit que dans ses propres fichiers, et l'état commun est recalculé en relisant tout. Les deux Mac n'ont pas besoin d'être allumés en même temps.
- **Une demande se clôt toute seule** quand le Mac cible constate qu'elle est satisfaite. Si tu réinstalles plus tard un plug-in demandé « désinstaller », il n'est pas re-supprimé.
- **Garde-fous à la suppression :** seuls des bundles de plug-ins (`.component`, `.vst3`, `.vst`, `.clap`, `.aaxplugin`) situés dans les dossiers de plug-ins peuvent être supprimés. Ils passent par la Corbeille du Finder, qui demande le mot de passe pour `/Library`.
- **L'interface n'est accessible que depuis ce Mac** (127.0.0.1) et chaque action exige un jeton secret : un site web ne peut pas piloter PluginSync.
- Dossiers scannés : `/Library/Audio/Plug-Ins/{Components,VST3,VST,CLAP}`, leur équivalent dans `~/Library`, et `/Library/Application Support/Avid/Audio/Plug-Ins` (AAX).

## Limites connues

- Les plug-ins sous licence (iLok, Native Access, compte éditeur…) s'installent avec l'installeur de l'éditeur. PluginSync garde le lien, mais ne contourne pas l'activation.
- La désinstallation retire les **bundles**. Les banques de sons, presets et fichiers de licence installés ailleurs par l'éditeur restent en place : utilise l'éventuel désinstalleur de l'éditeur pour un nettoyage complet.
- La désinstallation utilise directement la Corbeille de macOS. Si un plug-in système résiste (droits), PluginSync passe par le Finder : macOS demande alors une fois l'autorisation de « contrôler Finder », puis ton mot de passe.
- Les bundles partagés s'installent dans `~/Library/Audio/Plug-Ins` (sans mot de passe admin).

## Architecture de l'app

```
tools/pluginsync/
├── pluginsync.py        moteur (scan, synchro iCloud, désinstallation, interface)
└── app/
    ├── main.swift       fenêtre Mac native (AppKit + WebKit) qui lance le moteur embarqué
    ├── Info.plist
    ├── icon.png         icône (générée par make_icon.py)
    └── build-app.sh     compile, assemble, signe (ad hoc) et installe PluginSync.app
```

L'app lance `pluginsync.py` en arrière-plan et affiche son interface dans sa fenêtre. Quand l'app quitte, ou si elle plante, le moteur s'arrête aussi. À chaque push, la CI GitHub (`.github/workflows/pluginsync-app.yml`) compile l'app sur un vrai Mac et vérifie trois choses : le moteur démarre, il s'arrête avec l'app, et la mise à la Corbeille fonctionne.

## Tests

```bash
python3 -m unittest discover -s tools/pluginsync/tests -v
```

Les tests simulent deux Mac qui partagent un dossier synchronisé : diff, demande à distance, partage de bundle, garde-fous, API locale.
