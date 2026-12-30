# Emile-CW

**Terminal CW pour Linux, branché sur le serveur TCI de votre SDR.**
Décodage par réseau de neurones, émission par macros, journal ADIF et envoi au logbook.

C'est le petit frère d'[Emile-RTTY](https://github.com/albertM-hub/Emile-RTTY).

> 🇬🇧 *English summary at the end of this page.*

![Emile-CW décode un enregistrement fait sur 40 m](docs/emile-cw-40m.png)

*Décodage d'un enregistrement fait sur 40 m, rejoué dans Emile-CW.*

> **État du projet.** La réception a été essayée sur l'air. L'émission a été essayée sur un FlexRadio 6500 (arrêt, signes, vitesse, macros), mais pas encore dans un QSO complet sur l'air. Pour vos premiers essais : charge fictive, puissance minimale, et le bouton STOP en premier.

## Fonctionnalités

**Réception**
- Moteur [DeepCW](https://github.com/e04/deepcw-engine) d'e04, exécuté sur le processeur, sans connexion Internet
- Cascade de 400 à 1200 Hz : un clic choisit le signal, **Auto** prend le plus fort
- Filtre de 250, 150 ou 100 Hz autour du signal, squelch, estimation de la vitesse
- Mots collés séparés (`TNXFERQSO`), indicatifs hachés recollés (`DE9 A1 CB MK`)
- Indicatifs classés « sûr », « probable » ou « douteux », avec le pays (cty.dat)

**Émission**
- Le texte est manipulé par le poste lui-même : le rythme ne dépend ni du PC ni du réseau
- Deux jeux de macros, *Contest* et *QSO*, sur les touches F1 à F12, et un texte libre
- Émission à armer à chaque lancement, arrêt par STOP ou Échap, coupure de sécurité

**Trafic**
- Journal ADIF, signalement des doublons par bande
- Envoi de chaque QSO au logbook par UDP ([Station Master](https://github.com/albertM-hub/StationMaster) par défaut)

## Installation

Testé sous Ubuntu avec AetherSDR et un FlexRadio 6500. L'émission demande AetherSDR 26.12.2 ou plus récent, et un poste qui a son propre manipulateur de texte.

Python 3.11 ou plus récent est nécessaire.

```bash
sudo apt install python3-tk python3-venv
git clone https://github.com/albertM-hub/Emile-CW.git
cd Emile-CW
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python emile_cw.py
```

Pour un serveur TCI distant : `.venv/bin/python emile_cw.py --host 192.168.1.10 --port 50001`

## Premier lancement

1. La fenêtre **Station** demande votre indicatif, votre prénom, votre QTH, votre échange de contest et l'adresse du logbook. Si Emile-RTTY est installé, son indicatif, son prénom et son QTH sont repris.
2. Emile-CW se connecte au serveur TCI. L'adresse et le port se changent en bas à droite.
3. Mettez le récepteur en CW et cliquez sur le signal dans la cascade.

Le modèle lit de 400 à 1200 Hz. Si la note CW de votre poste n'est pas proche de 600 Hz, changez `tonalite` dans `~/.config/emile-cw/config.json` (de 400 à 1200).

Pour les informations pays, téléchargez le cty.dat d'AD1C sur [country-files.com](https://www.country-files.com/) et déposez-le dans `~/.config/emile-cw/`. À défaut, Emile-CW utilise celui de WSJT-X s'il est installé. Le bouton **CTY…** permet d'en choisir un autre.

## Utilisation

| Commande | Action |
|---|---|
| Clic dans la cascade | Choisit le signal à décoder |
| Auto | Prend le signal le plus fort |
| Filtre | Largeur gardée autour du signal, en Hz ; s'ajoute au filtre du poste |
| Squelch | Relief minimal du signal, 6 dB conseillé |
| Clic sur un indicatif | Le place dans « QSO en cours » |
| Ctrl+L | Enregistre le QSO (ADIF) et l'envoie au logbook ; à refaire pour confirmer un indicatif inhabituel |
| ✕ dans « son indicatif » | Efface l'indicatif, sans rien enregistrer |
| Clic droit sur « son indicatif » | Ouvre sa page QRZ.com |
| Quitter | Arrête l'émission en cours, s'il y en a une, et ferme Emile-CW |

Un indicatif est « sûr » quand il a été lu deux fois à l'identique, « probable » quand plusieurs lectures se ressemblent, « douteux » quand il n'a été lu qu'une fois. Un indicatif haché après `DE` est recollé et affiché comme « probable » après deux recollages identiques ; s'il se termine vraiment par K, ce K peut manquer. « Sûr » ne dispense pas d'écouter.

## Émission

| Commande | Action |
|---|---|
| ARMER l'émission | Autorise l'émission ; à refaire à chaque lancement ou reconnexion |
| F1 à F12, ou clic | Émet la macro du jeu choisi, Contest ou QSO |
| Souris sur une macro | Montre le texte qui sera émis et sa durée |
| Clic droit sur une macro | Modifie son nom et son texte |
| Macros… | Modifie les noms et les textes des deux jeux dans une seule fenêtre |
| Texte libre + Entrée | Émet le texte |
| STOP ou Échap | Arrête l'émission ; Échap agit si la fenêtre d'Emile-CW est active |
| − / + | Vitesse, en WPM |

Variables : `{MOI}` `{DX}` `{ECH}` `{RST}` `{NOM}` `{QTH}` ; `{LOG}` enregistre le QSO quand le poste émet. Signes : `=` BT, `+` AR (entre deux espaces), `(` KN.

- **Vitesse.** Un FlexRadio a deux vitesses CW, manipulateur et CWX. Si le texte ne suit pas la vitesse choisie, activez « Sync » dans les réglages CWX de Radio Setup (AetherSDR).
- **STOP** vide tout le tampon CWX du poste, y compris un texte envoyé par un autre logiciel.
- **Split.** Il n'est pas géré : l'émission est refusée si la fréquence TX s'écarte de plus de 1 kHz de la fréquence écoutée.

## Logbook

Chaque QSO enregistré est écrit dans le fichier ADIF (`~/emile-cw.adi` par défaut, bouton **Journal…** pour en changer), puis envoyé en ADIF par UDP à `127.0.0.1:2333`, le port de Station Master. L'adresse se change dans **Station…** ; vide, rien n'est envoyé.

Si aucun programme n'écoute, la ligne `[LOG …]` le dit : le QSO reste dans le fichier ADIF, à importer ensuite. UDP n'a pas d'accusé de réception : « envoyé » ne prouve pas que le logbook l'a enregistré. Station Master ignore un QSO reçu à moins de 3 minutes d'un autre avec le même indicatif et la même bande.

## Fiches QRZ

Avec un abonnement QRZ.com, Emile-CW affiche le prénom, la ville, le locator, la distance, le cap et les QSL acceptées du correspondant. Le prénom remplit « son prénom » s'il est vide ; ville et locator vont dans l'ADIF, sauf pour une station en déplacement (`/P`, `/M`…). Un clic droit sur l'indicatif ouvre sa page QRZ.

Dans **Station…**, indiquez le fichier `.ini` où lire vos identifiants : le `config.ini` de Station Master, ou un fichier à vous, lisible par vous seul (`chmod 600`) :

```ini
[API]
QRZ_User = ON4XYZ
QRZ_Pass = votre mot de passe
```

Emile-CW ne recopie pas le mot de passe. Il l'envoie seulement à QRZ.com, en HTTPS. Champ vide : aucune demande n'est faite.

## Limites connues

- Deux stations sur la même note donnent un texte mélangé.
- Après un changement de fréquence, le filtre revient à la note CW du poste.

## Fichiers

| Fichier | Rôle |
|---|---|
| `emile_cw.py` | La fenêtre |
| `emile_cw_direct.py` | Version terminal, en réception seule ; lit aussi un WAV (`--wav`) |
| `cw_emission.py` | Macros, contrôle du texte, surveillance de l'émission |
| `cw_moteur.py` | Filtre, squelch, vitesse, décodage |
| `cw_texte.py` | Mots collés, indicatifs |
| `cw_journal.py` | cty.dat, journal ADIF et envoi au logbook |
| `cw_qrz.py` | Fiches QRZ.com |
| `deepcw_moteur.py`, `model.onnx`, `model.onnx.json` | Moteur DeepCW |
| `tests/` | Essais face à un faux serveur TCI, sans poste |
| `~/.config/emile-cw/config.json` | Réglages et macros (créé automatiquement) |

## Licence

Emile-CW est un logiciel libre distribué sous licence **GNU GPL version 3**. Voir le fichier [LICENSE](LICENSE).

Le moteur et le modèle DeepCW (`deepcw_moteur.py`, `model.onnx`, `model.onnx.json`) sont © 2026 e04, sous licence **MIT**. Voir [LICENCE-DeepCW.txt](LICENCE-DeepCW.txt).

© 2026 Albert Müller, ON5AM — [hamanalyst.org](https://hamanalyst.org)

---

## English summary

**Emile-CW** is a free CW terminal for Linux that connects to the **TCI server** of your SDR software (tested with AetherSDR and a FlexRadio 6500).

- **Receive**: [DeepCW](https://github.com/e04/deepcw-engine) neural decoder running locally on the CPU, 400–1200 Hz waterfall, 250/150/100 Hz filters, squelch, speed estimate, callsigns rated by confidence.
- **Transmit**: Contest and QSO macros (F1–F12) and free text, keyed by the radio itself through TCI `cw_macros`. Transmit must be armed at every start; STOP/Esc aborts. Needs AetherSDR 26.12.2 or later and a radio with its own text keyer. No split.
- **Logging**: ADIF file, plus ADIF over UDP to your logbook (`127.0.0.1:2333` by default).

Receive has been tried on the air. Transmit has been tried on the FlexRadio 6500, but not yet in a complete on-air QSO: start with a dummy load and minimum power.

```bash
sudo apt install python3-tk python3-venv
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python emile_cw.py
```

The user interface is in French; macros are fully editable (right-click). GPL-3.0; the DeepCW engine and model are MIT-licensed.

73 de ON5AM
