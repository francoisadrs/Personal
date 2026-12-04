# PluginSync

Gestionnaire de plug-ins audio (AU, VST3, VST, CLAP, AAX) pour **deux Mac (ou plus)** qui n'ont jamais les mêmes plug-ins.

- Voir d'un coup d'œil **ce qui diffère** : plug-in manquant, versions différentes, formats différents.
- **Désinstaller** un plug-in de ce Mac en un clic. Il part à la Corbeille, donc c'est réversible.
- **Demander une action pour l'autre Mac**, même éteint : « installer là-bas », « désinstaller là-bas ». Elle s'exécute la prochaine fois que tu ouvres PluginSync sur ce Mac.
- **Ignorer** les différences voulues (par exemple une grosse banque de sons gardée seulement sur le Mac fixe).
- Garder **l'URL de téléchargement** d'un plug-in, ou **partager son bundle** pour l'installer en un clic sur l'autre Mac (plug-ins gratuits ou sans activation).

Pas d'abonnement, pas de compte, pas de serveur. Un seul fichier Python sans dépendance, et le dossier iCloud Drive sert de point de synchro.

## Installation

**Sur le premier Mac**, dans le Terminal :

```bash
python3 pluginsync.py setup
```

> La première fois, macOS peut proposer d'installer les « outils de ligne de commande » pour `python3` : accepte.

Cela crée `iCloud Drive/PluginSync/` avec une copie du script et un fichier **`PluginSync.command`**.

**Sur le second Mac :** ouvre `iCloud Drive/PluginSync` dans le Finder et **double-clique sur `PluginSync.command`**. C'est tout. Ce Mac se déclare tout seul.

Ensuite, sur l'un ou l'autre Mac : double-clic sur `PluginSync.command`. L'interface s'ouvre dans le navigateur.

> Tu utilises Dropbox ou Google Drive plutôt qu'iCloud ? `python3 pluginsync.py setup --sync-dir ~/Dropbox/PluginSync`

## Utilisation

| Tu veux… | Dans l'interface |
|---|---|
| Voir les différences | Onglet **Différences** (par défaut) |
| Supprimer un plug-in de ce Mac | **Désinstaller** dans la colonne de ce Mac. PluginSync propose ensuite de le retirer aussi de l'autre Mac. |
| Supprimer un plug-in de l'autre Mac | **Désinstaller là-bas** : la demande s'exécute à la prochaine ouverture sur l'autre Mac (bouton **Appliquer**) |
| Avoir un plug-in sur l'autre Mac | **Installer là-bas**, puis **Source…** pour coller la page de téléchargement de l'éditeur, ou **Partager le bundle** s'il est gratuit ou sans activation |
| Garder volontairement une différence | **Ignorer** |
| Que Logic voie les changements | Relancer Logic. En cas de souci, cliquer **Vider le cache AU**. |

Une demande « installer » sans bundle partagé reste en attente : tu lances l'installeur de l'éditeur et elle disparaît toute seule au scan suivant.

En ligne de commande :

```bash
python3 pluginsync.py status          # différences entre tes Mac
python3 pluginsync.py uninstall "Pro-Q 3" --format VST3
python3 pluginsync.py apply           # exécute les demandes pour ce Mac
python3 pluginsync.py share Vital     # partage un bundle via le dossier synchronisé
```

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
- Le premier « Désinstaller » déclenche une demande macOS du type « Terminal souhaite contrôler Finder » : accepte-la, c'est ce qui permet d'utiliser la Corbeille.
- Les bundles partagés s'installent dans `~/Library/Audio/Plug-Ins` (sans mot de passe admin).

## Tests

```bash
python3 -m unittest discover -s tools/pluginsync/tests -v
```

Les tests simulent deux Mac qui partagent un dossier synchronisé : diff, demande à distance, partage de bundle, garde-fous, API locale.
