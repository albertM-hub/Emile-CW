#!/usr/bin/env python3
"""
Emile-CW : terminal CW pour Linux, branché sur le serveur TCI du SDR (AetherSDR...).
Réception, et émission par macros : le texte est manipulé par le poste lui-même.

    python3 emile_cw.py                       # 127.0.0.1:50001
    python3 emile_cw.py --host 192.168.1.10

  - clic dans la cascade : choisit le signal à décoder ; Auto : prend le plus fort
  - Filtre : largeur gardée autour du signal ; « Large » décode toute la bande audio
  - texte gris : provisoire ; clair : confirmé
  - clic sur un indicatif (texte ou liste) : il passe dans « QSO en cours »
  - Ctrl+L : enregistre le QSO dans le journal ADIF et l'envoie au logbook (UDP)
  - ARMER : autorise l'émission ; F1 à F12 : macros (clic droit pour modifier)
  - STOP ou Échap : arrête l'émission

Moteur de décodage DeepCW (c) 2026 e04, licence MIT.
Copyright (C) 2026 Albert Müller, ON5AM, https://hamanalyst.org
Logiciel libre sous licence GNU GPL version 3, fourni SANS AUCUNE GARANTIE.
"""
import argparse
import asyncio
import copy
import datetime
import json
import os
import queue
import shutil
import struct
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import unicodedata
import urllib.parse
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import numpy as np
import websockets

import cw_emission as emission
import cw_moteur as moteur
from cw_journal import CTY, Journal, adresse_udp, envoyer_logbook
from cw_qrz import ErreurQRZ, ServiceQRZ, lignes, lire_identifiants
from cw_texte import Recolleur, Registre, est_indicatif, separer_mot

SR = moteur.SR_TCI
F_MIN, F_MAX = 400.0, 1200.0    # plage lue par DeepCW
H_CASCADE = 120
MARITIME = "maritime mobile, sans pays"
TAILLE, TAILLE_MIN = (1320, 940), (1130, 915)    # fenêtre, en pixels
# Le filtre du poste agit avant : ces largeurs ne servent que si elles sont plus étroites
LARGEURS = {"Large": 0, "250": 250, "150": 150, "100": 100}

# Charte graphique d'Emile-RTTY : fond nuit, accent ambre, touche de cyan
C_FOND, C_PANNEAU, C_FOND_TEXTE = "#0A0D12", "#11151C", "#06080B"
C_BORD, C_TEXTE, C_GRIS = "#2A2418", "#E6E1D6", "#7D8590"
C_AMBRE, C_AMBRE_SOMBRE, C_CYAN = "#FFAA00", "#3A2A08", "#66FCF1"
C_BOUTON, C_SURVOL = "#232B38", "#33405A"     # touches F1 à F12
C_ROUGE, C_ROUGE_SOMBRE, C_ROUGE_CLAIR = "#C62828", "#3A1414", "#F09595"

DOSSIER_CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
CONFIG = DOSSIER_CONFIG / "emile-cw" / "config.json"
CONFIG_RTTY = DOSSIER_CONFIG / "emile-rtty" / "config.json"
CONFIG_DEFAUT = {"indicatif": "", "journal": "~/emile-cw.adi", "cty": "",
                 "logbook": "127.0.0.1:2333",    # écoute ADIF de Station Master ; vide = pas d'envoi
                 "qrz": "",               # .ini où lire QRZ_User et QRZ_Pass ; vide = pas de fiche
                 "squelch": 6.0, "filtre": "150",
                 "tonalite": 600,         # note CW (pitch) réglée sur le poste
                 "nom": "", "qth": "", "echange": "5NN", "jeu": "contest",
                 "macros": emission.MACROS_DEFAUT}
CTY_CANDIDATS = [CONFIG.parent / "cty.dat", CONFIG_RTTY.parent / "cty.dat",
                 Path.home() / ".local/share/WSJT-X/cty.dat",
                 Path("/usr/share/wsjtx/cty.dat"), Path.home() / ".fldigi/cty.dat"]


def lire_json(chemin):
    try:
        lu = json.loads(chemin.read_text(encoding="utf-8"))
        return lu if isinstance(lu, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        print(f"Configuration illisible ({chemin}) : {e}")
        if chemin == CONFIG:            # elle sera réécrite en quittant : on garde l'original
            try:
                shutil.copy2(chemin, chemin.with_name(chemin.name + ".illisible"))
            except OSError as err:
                print(f"Copie impossible : {err}")
        return {}


def macros_valides(m):
    try:
        return all(isinstance(x[c], str) for jeu in ("contest", "qso") for x in m[jeu]
                   for c in ("groupe", "nom", "texte")) and bool(m["contest"] and m["qso"])
    except (KeyError, TypeError):
        return False


def charger_config():
    """Réglages d'Emile-CW ; au premier lancement, reprend l'indicatif d'Emile-RTTY."""
    lu = lire_json(CONFIG)
    cfg = {**copy.deepcopy(CONFIG_DEFAUT), **lu}
    if not macros_valides(cfg["macros"]):
        print("Macros illisibles dans la configuration : macros par défaut utilisées")
        cfg["macros"] = copy.deepcopy(emission.MACROS_DEFAUT)
    if cfg["jeu"] not in cfg["macros"]:
        cfg["jeu"] = "contest"
    if not lu:
        rtty = lire_json(CONFIG_RTTY)
        if rtty.get("indicatif") not in (None, "", "N0CALL"):
            cfg["indicatif"] = rtty["indicatif"]
        cfg["cty"] = rtty.get("cty", "")
        cfg["nom"], cfg["qth"] = rtty.get("nom", ""), rtty.get("qth", "")
    if cfg["filtre"] not in LARGEURS:
        cfg["filtre"] = "150"
    try:                                # hors de la plage du modèle, le décodeur s'arrêterait
        cfg["tonalite"] = min(F_MAX, max(F_MIN, float(cfg["tonalite"])))
    except (TypeError, ValueError):
        cfg["tonalite"] = CONFIG_DEFAUT["tonalite"]
    return cfg


def sauver_config(cfg):
    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as e:
        print(f"Impossible d'écrire {CONFIG} : {e}")


def charger_cty(choisi):
    for c in ([Path(choisi).expanduser()] if choisi else []) + CTY_CANDIDATS:
        if c.is_file():
            try:
                return CTY(c)
            except (OSError, ValueError) as e:
                print(f"cty.dat illisible ({c}) : {e}")
    return None


def ascii_seul(texte):
    return unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode()


# ---------------------------------------------------------------------------
# Threads : réseau et décodage
# ---------------------------------------------------------------------------

class ClientTCI(threading.Thread):
    """Reçoit l'audio et l'état du récepteur ; transmet les commandes de la fenêtre."""

    def __init__(self, host, port, rx, file):
        super().__init__(daemon=True)
        self.uri, self.rx, self.q = f"ws://{host}:{port}", rx, file
        self.stop = threading.Event()
        self.boucle = self.ordres = None

    def envoyer(self, commande):
        """Appelé par la fenêtre. Départ immédiat, dans l'ordre des appels."""
        if self.boucle:
            try:
                self.boucle.call_soon_threadsafe(self.ordres.put_nowait, commande)
            except RuntimeError:                # boucle réseau déjà fermée
                pass

    async def _expedier(self, ws):
        while True:
            await ws.send(await self.ordres.get())

    def run(self):
        try:
            asyncio.run(self._boucle())
        except Exception as e:                  # tout échec est affiché dans la fenêtre
            self.q.put(("etat", f"Erreur : {e}"))
        self.q.put(("deconnecte", None))

    async def _boucle(self):
        self.q.put(("etat", f"Connexion à {self.uri}..."))
        async with websockets.connect(self.uri, max_size=None) as ws:
            for c in ("audio_samplerate:48000;", "audio_stream_sample_type:float32;",
                      "audio_stream_channels:1;", "audio_stream_samples:512;",
                      f"audio_start:{self.rx};"):
                await ws.send(c)
            self.ordres, self.boucle = asyncio.Queue(), asyncio.get_running_loop()
            await ws.send("cw_macros_speed;")       # vitesse actuelle du poste
            self.q.put(("etat", "Connecté"))
            expediteur = asyncio.create_task(self._expedier(ws))
            try:
                await self._recevoir(ws)
            except websockets.ConnectionClosed:
                self.q.put(("etat", "Connexion fermée par le serveur TCI"))
                return
            finally:
                expediteur.cancel()
            # Un STOP demandé juste avant la fermeture doit partir quand même
            await asyncio.sleep(0)
            while not self.ordres.empty():
                await ws.send(self.ordres.get_nowait())
            await ws.send(f"audio_stop:{self.rx};")

    async def _recevoir(self, ws):
        while not self.stop.is_set():
            try:
                m = await asyncio.wait_for(ws.recv(), 0.1)
            except asyncio.TimeoutError:
                continue
            if isinstance(m, str):
                self._texte(m)
            elif len(m) > 64:
                rx, sr, fmt, _, _, _, typ, canaux = struct.unpack("<8I", m[:32])
                if typ != 1 or rx != self.rx:       # 1 = audio de réception
                    continue
                if fmt != 3 or sr != SR:
                    raise ValueError(f"format audio inattendu (format {fmt}, {sr} Hz)")
                x = np.frombuffer(m[64:], "<f4")
                self.q.put(("audio", x[::2] if canaux == 2 else x))

    def _texte(self, msg):
        for cmd in msg.split(";"):
            nom, _, val = cmd.strip().partition(":")
            nom, p = nom.lower(), val.split(",")
            if nom in ("cw_macros_speed", "cw_keyer_speed") and p[-1].isdigit():
                self.q.put(("vitesse", int(p[-1])))
            elif nom == "tx_frequency" and p[-1].isdigit():
                self.q.put(("freq_tx", int(p[-1])))
            elif nom == "trx" and len(p) >= 2 and p[0].isdigit():   # toutes les tranches
                self.q.put(("tx", (int(p[0]), p[1].lower() == "true")))
            if p[0] != str(self.rx) or len(p) < 2:
                continue
            if nom == "vfo" and len(p) >= 3 and p[1] == "0" and p[2].isdigit():
                self.q.put(("vfo", int(p[2])))
            elif nom == "modulation":
                self.q.put(("mode", p[1].lower()))


class Decodage(threading.Thread):
    """Décodage DeepCW hors de l'interface. Ordres et audio arrivent par une seule file,
    ce qui garantit que le texte et les changements de fréquence restent dans l'ordre."""

    def __init__(self, sortie, squelch, centre, largeur):
        super().__init__(daemon=True)
        self.q, self.sortie = queue.Queue(), sortie
        self.squelch, self.centre, self.largeur = squelch, centre, largeur

    def run(self):
        try:
            self.dec = moteur.DecodeurDirect(self.squelch)
            self._raz()
            while True:
                ordre, v = self.q.get()
                if ordre == "fin":
                    return
                if ordre == "audio":
                    self._audio(v)
                elif ordre == "squelch":
                    self.dec.squelch = v
                elif ordre == "signal":             # clic : autre signal ou autre filtre
                    self._clore()
                    self.centre, self.largeur = v
                    self._raz()
                    self.sortie.put(("raz", None))
                elif ordre == "oubli":              # bouton Effacer
                    self._raz()
                elif ordre == "raz":                # changement de fréquence, émission
                    self._clore()
                    self._raz()
                    self.sortie.put(("raz", v))
        except Exception as e:
            self.sortie.put(("panne", f"Décodeur arrêté : {type(e).__name__} : {e}"))

    def _raz(self):
        self.dec.raz()
        self.deci = moteur.Decimateur()
        self.filtre = (moteur.FiltreBande(self.centre, self.largeur) if self.largeur else None)
        self.brut = np.zeros(0, np.float32)         # audio pas encore mesuré
        self.recent = np.zeros(0, np.float32)       # 8 dernières secondes, pour la vitesse
        self.reliefs, self.vitesses, self.raie = [], [], self.centre

    def _clore(self):
        for sur, _ in self.dec.terminer():
            self.sortie.put(("texte", (sur, "", None, 0.0)))

    def _audio(self, x):
        y = self.deci.traiter(x)
        self.brut = np.concatenate([self.brut, y])
        while len(self.brut) >= moteur.SR:
            self._mesurer(self.brut[:moteur.SR])
            self.brut = self.brut[moteur.SR:]
        for sur, attente in self.dec.alimenter(self.filtre.traiter(y) if self.filtre else y,
                                               self.reliefs):
            v = float(np.median(self.vitesses)) if self.vitesses else None
            self.sortie.put(("texte", (sur, attente, v, self.reliefs[-1] if self.reliefs else 0)))

    def _mesurer(self, s):
        """Une fois par seconde : relief du signal, puis vitesse s'il y en a un."""
        d = self.largeur / 2
        bornes = (max(F_MIN, self.centre - d), min(F_MAX, self.centre + d)) if d else (F_MIN, F_MAX)
        db, f = moteur.relief(s, *bornes)
        self.reliefs.append(db)
        self.recent = np.concatenate([self.recent, s])[-8 * moteur.SR:]
        if db >= max(self.dec.squelch, 6):
            self.raie = f
            v = moteur.estimer_wpm(self.recent, self.raie)
            if v:
                self.vitesses = (self.vitesses + [v])[-5:]


# ---------------------------------------------------------------------------
# Fenêtre
# ---------------------------------------------------------------------------

def palette_cascade():
    v = np.linspace(0, 1, 256)
    return np.stack([10 + 245 * v, 13 + 170 * v ** 2, 18 + 60 * v ** 3], 1).astype(np.uint8)


class Application:
    def __init__(self, racine, args):
        self.r, self.args = racine, args
        self.cfg = charger_config()
        self.q, self.client = queue.Queue(), None
        self.centre = float(self.cfg["tonalite"])
        self.audio = np.zeros(8192, np.float32)     # pour la cascade et Auto
        self.neuf = False
        self.largeur = 600
        self.cascade = np.zeros((H_CASCADE, self.largeur, 3), np.uint8)
        self.lut, self.plancher, self.photo = palette_cascade(), None, None
        self.vfo = 0                                # fréquence affichée
        self.vfo_registre = 0                       # fréquence où la liste a commencé
        self.qsy = None                             # instant du dernier mouvement du VFO
        self.mode, self.en_tx, self.etat = "", False, "Déconnecté"
        self.suivi = emission.SuiviTX(self._envoyer_tci, self._evenement_tx, args.rx)
        self.wpm_tx = 0                             # vitesse d'émission, lue sur le poste
        self.alerte, self.log_au_depart = "", False
        self.log_douteux = ""                       # indicatif invalide attendant confirmation
        self.fen_macros = None
        self.qrz = ServiceQRZ(self.q)
        self.qrz.start()
        self.fiche, self.nom_auto = None, ""        # fiche QRZ affichée, prénom qu'elle a rempli
        self.qrz_call, self.qrz_prevue = "", None
        self.registre, self.recolleur = Registre(), Recolleur()
        self.mot = ""                               # mot en cours d'arrivée
        self.muet = 0                               # secondes sans texte nouveau
        self.journal = Journal(self.cfg["journal"])
        self.cty = charger_cty(self.cfg["cty"])
        self.brut = None                            # copie du texte brut (--journal-texte)
        if args.journal_texte:
            self.brut = open(args.journal_texte, "a", encoding="utf-8")

        self._construire()
        self.decodage = Decodage(self.q, self.cfg["squelch"], self.centre,
                                 LARGEURS[self.cfg["filtre"]])
        self.decodage.start()
        self._maj_journal()
        self._maj_filtre(envoyer=False)
        racine.protocol("WM_DELETE_WINDOW", self._quitter)
        racine.after(50, self._scruter)
        racine.after(150, self._rafraichir)
        if self.cfg["indicatif"]:
            racine.after(300, self._connecter)
        else:
            racine.after(300, self._station)

    # --- construction ---------------------------------------------------------------
    def _bouton(self, parent, texte, cmd, fond=C_PANNEAU, fg=C_TEXTE):
        return tk.Button(parent, text=texte, command=cmd, bg=fond, fg=fg, font=self.f_sans,
                         activebackground=C_AMBRE_SOMBRE, activeforeground=C_AMBRE,
                         relief="flat", bd=0, highlightthickness=1, padx=8, pady=3,
                         highlightbackground=C_BORD, highlightcolor=C_AMBRE, cursor="hand2")

    def _saisie(self, parent, var, largeur, police=None):
        return tk.Entry(parent, textvariable=var, width=largeur, bg=C_PANNEAU, fg=C_TEXTE,
                        insertbackground=C_AMBRE, relief="flat", highlightthickness=1,
                        highlightbackground=C_BORD, highlightcolor=C_AMBRE,
                        selectbackground=C_AMBRE_SOMBRE, selectforeground=C_AMBRE,
                        font=police or self.f_mono)

    def _etiq(self, parent, texte="", fg=C_GRIS, police=None, fond=C_FOND, **kw):
        return tk.Label(parent, text=texte, fg=fg, bg=fond, font=police or self.f_sans, **kw)

    def _carte(self, parent, **kw):
        c = tk.Frame(parent, bg=C_PANNEAU, highlightthickness=1, highlightbackground=C_BORD)
        c.pack(**{"fill": "x", **kw})
        d = tk.Frame(c, bg=C_PANNEAU)
        d.pack(fill="both", expand=True, padx=10, pady=8)
        return d

    def _construire(self):
        mono = tkfont.nametofont("TkFixedFont").actual("family")
        sans = tkfont.nametofont("TkDefaultFont").actual("family")
        self.f_mono, self.f_mono_p, self.f_freq = (mono, 12), (mono, 10), (mono, 20)
        self.f_indic, self.f_texte = (mono, 22), (mono, 13)
        self.f_gras, self.f_badge = (sans, 9, "bold"), (sans, 11, "bold")
        self.f_sans, self.f_sans_p, self.f_titre = (sans, 10), (sans, 10), (sans, 18, "bold")
        self.f_touche = (sans, 13)
        self.f_section, self.f_lib, self.f_info = (sans, 12, "bold"), (sans, 12), (mono, 11)
        self.r.configure(bg=C_FOND)
        self.r.title("Emile-CW")
        st = ttk.Style(self.r)
        st.theme_use("clam")

        haut = tk.Frame(self.r, bg=C_FOND)
        haut.pack(fill="x", padx=10, pady=(8, 0))
        self._etiq(haut, "EMILE", C_AMBRE, self.f_titre).pack(side="left")
        self._etiq(haut, "·CW", C_TEXTE, self.f_titre).pack(side="left")
        self.l_moi = self._etiq(haut, self.cfg["indicatif"], C_GRIS, self.f_mono)
        self.l_moi.pack(side="left", padx=14)
        self.l_tx = tk.Label(haut, text="RX", font=self.f_badge, width=8)
        self.l_tx.pack(side="right")
        self.l_bande = self._etiq(haut, "MHz", C_GRIS, self.f_mono)
        self.l_bande.pack(side="right", padx=12)
        self.l_freq_fin = self._etiq(haut, "", C_AMBRE, self.f_freq)
        self.l_freq_fin.pack(side="right")
        self.l_freq = self._etiq(haut, "—", C_TEXTE, self.f_freq)
        self.l_freq.pack(side="right")
        tk.Frame(self.r, bg=C_BORD, height=1).pack(fill="x", padx=10, pady=6)

        # Barre d'état, placée avant le corps pour ne jamais être écrasée
        bas = tk.Frame(self.r, bg=C_FOND)
        bas.pack(fill="x", side="bottom", padx=10, pady=(6, 6))
        self.b_connexion = self._bouton(bas, "Connecter", self._basculer)
        self.b_connexion.pack(side="right")
        self.v_port, self.v_host = tk.StringVar(value=str(self.args.port)), tk.StringVar(
            value=self.args.host)
        self._saisie(bas, self.v_port, 6, self.f_mono_p).pack(side="right", padx=4)
        self._saisie(bas, self.v_host, 14, self.f_mono_p).pack(side="right")
        self._etiq(bas, "TCI", police=self.f_mono_p).pack(side="right", padx=4)
        self.b_quitter = self._bouton(bas, "Quitter", self._quitter)
        self.b_quitter.pack(side="right", padx=(6, 8))
        self.l_etat = self._etiq(bas, "", police=self.f_mono_p, anchor="w")
        self.l_etat.pack(side="left", fill="x", expand=True)

        self._construire_emission()
        corps = tk.Frame(self.r, bg=C_FOND)
        corps.pack(fill="both", expand=True, padx=10)
        droite = tk.Frame(corps, bg=C_FOND, width=320)
        droite.pack(side="right", fill="y", padx=(10, 0))
        droite.pack_propagate(False)
        gauche = tk.Frame(corps, bg=C_FOND)
        gauche.pack(side="left", fill="both", expand=True)
        self._construire_gauche(gauche)
        self._construire_droite(droite)
        self._changer_jeu(self.cfg["jeu"])
        for touche in ("l", "L"):                   # « L » : Verr. Maj active
            self.r.bind(f"<Control-{touche}>", lambda ev: self._loguer())

    def _construire_emission(self):
        """En bas, de haut en bas : armement et vitesse, tuiles de macros, texte libre."""
        ligne = tk.Frame(self.r, bg=C_FOND)
        ligne.pack(fill="x", side="bottom", padx=10, pady=(6, 0))
        self.b_stop = tk.Button(ligne, text="STOP · Échap", command=self._stop_tx, bg=C_ROUGE,
                                fg="white", activebackground=C_ROUGE_CLAIR, relief="flat", bd=0,
                                font=self.f_badge, padx=14, pady=3, cursor="hand2")
        self.b_stop.pack(side="right")
        self.b_envoyer = self._bouton(ligne, "Envoyer", self._envoyer_libre)
        self.b_envoyer.pack(side="right", padx=6)
        self.v_libre = tk.StringVar()
        e = self._saisie(ligne, self.v_libre, 20)
        e.pack(side="left", fill="x", expand=True, ipady=3)
        e.bind("<Return>", lambda ev: self._envoyer_libre())

        self.cadre_macros = tk.Frame(self.r, bg=C_FOND)
        self.cadre_macros.pack(fill="x", side="bottom", padx=10, pady=(6, 0))
        haut = tk.Frame(self.r, bg=C_FOND)
        haut.pack(fill="x", side="bottom", padx=10, pady=(8, 0))
        self.b_armer = self._bouton(haut, "", self._armer)
        self.b_armer.config(width=16)
        self.b_armer.pack(side="left")
        self._etiq(haut, "vitesse", police=self.f_mono_p).pack(side="left", padx=(14, 2))
        self.b_moins = self._bouton(haut, "−", lambda: self._changer_vitesse(-1))
        self.b_plus = self._bouton(haut, "+", lambda: self._changer_vitesse(1))
        self.l_vitesse = self._etiq(haut, "— WPM", C_TEXTE, self.f_mono, width=7)
        for w in (self.b_moins, self.l_vitesse, self.b_plus):
            w.pack(side="left", padx=1)
        # Deux lignes au besoin : une alerte longue reste entière
        self.l_alerte = self._etiq(haut, "", C_ROUGE_CLAIR, self.f_gras, anchor="w",
                                   justify="left")
        self.l_alerte.pack(side="left", fill="x", expand=True, padx=(14, 0))
        self.l_alerte.bind("<Configure>", lambda ev: self.l_alerte.config(
            wraplength=max(200, ev.width - 4)))

        # Info-bulle : simple étiquette posée sur la fenêtre, donc bien placée sous Wayland aussi
        self.bulle = tk.Label(self.r, bg=C_AMBRE_SOMBRE, fg=C_TEXTE, font=self.f_mono, padx=8,
                              pady=5, justify="left", highlightthickness=1,
                              highlightbackground=C_AMBRE)
        self.bulle_prevue = None

        # « break » empêche Tk d'ouvrir un menu avec F10
        for n in range(1, 13):
            self.r.bind(f"<F{n}>", lambda ev, n=n: self._touche(n))
        self.r.bind_all("<Escape>", lambda ev: self._stop_tx())     # boîtes de dialogue comprises

    def _construire_gauche(self, parent):
        self.canvas = tk.Canvas(parent, height=H_CASCADE, bg=C_FOND_TEXTE, highlightthickness=1,
                                highlightbackground=C_BORD, cursor="crosshair")
        self.canvas.pack(fill="x")
        self.img = self.canvas.create_image(1, 1, anchor="nw")
        self.zone = self.canvas.create_rectangle(0, 0, 0, 0, outline=C_AMBRE, dash=(2, 4))
        self.trait = self.canvas.create_line(0, 0, 0, 0, fill=C_AMBRE)
        self.canvas.bind("<Button-1>", lambda ev: self._choisir(self._x2f(ev.x)))
        self.canvas.bind("<Configure>", self._redim)

        ligne = tk.Frame(parent, bg=C_FOND)
        ligne.pack(fill="x", pady=(6, 0))
        self._bouton(ligne, "Auto", self._auto).pack(side="left", padx=(0, 10))
        self._etiq(ligne, "filtre", police=self.f_mono_p).pack(side="left", padx=(0, 2))
        self.puces = {}
        for nom in LARGEURS:
            p = tk.Label(ligne, text=nom, font=self.f_mono_p, padx=7, pady=1, cursor="hand2",
                         bg=C_FOND, highlightthickness=1)
            p.pack(side="left", padx=2)
            p.bind("<Button-1>", lambda ev, n=nom: self._changer_filtre(n))
            self.puces[nom] = p
        self._etiq(ligne, "squelch", police=self.f_mono_p).pack(side="left", padx=(12, 2))
        self.v_sql = tk.DoubleVar(value=self.cfg["squelch"])
        tk.Scale(ligne, from_=0, to=15, resolution=0.5, orient="horizontal", variable=self.v_sql,
                 showvalue=0, length=80, width=8, sliderlength=12, bg=C_AMBRE,
                 troughcolor=C_PANNEAU, activebackground=C_AMBRE, bd=0, highlightthickness=0,
                 sliderrelief="flat", command=self._changer_squelch).pack(side="left")
        self.l_sql = self._etiq(ligne, "", C_TEXTE, self.f_mono_p, width=6)
        self.l_sql.pack(side="left")
        self.l_wpm = self._etiq(ligne, "— WPM", C_AMBRE, self.f_mono)
        self.l_wpm.pack(side="right")
        self.l_relief = self._etiq(ligne, "", C_GRIS, self.f_mono_p)
        self.l_relief.pack(side="right", padx=10)
        self._changer_squelch(self.cfg["squelch"], envoyer=False)

        lecture = tk.Frame(parent, bg=C_FOND)
        lecture.pack(fill="both", expand=True, pady=(8, 0))
        self._construire_liste(lecture)
        t = self.texte = tk.Text(lecture, wrap="word", bg=C_FOND_TEXTE, fg=C_TEXTE,
                                 font=self.f_texte, relief="flat", highlightthickness=1,
                                 highlightbackground=C_BORD, highlightcolor=C_BORD, padx=10,
                                 pady=8, selectbackground=C_AMBRE_SOMBRE,
                                 selectforeground=C_AMBRE, height=10, width=40)
        t.pack(side="left", fill="both", expand=True)
        t.tag_configure("indicatif", foreground=C_AMBRE)
        t.tag_configure("attente", foreground="#565D66")
        t.tag_configure("titre", foreground=C_GRIS, font=self.f_mono_p, spacing1=6, spacing3=2)
        t.tag_configure("tx", foreground="#FF6B6B")
        t.tag_configure("log", foreground=C_CYAN, font=self.f_mono_p)
        t.tag_bind("indicatif", "<Button-1>", self._clic_texte)
        t.tag_bind("indicatif", "<Enter>", lambda ev: t.config(cursor="hand2"))
        t.tag_bind("indicatif", "<Leave>", lambda ev: t.config(cursor="xterm"))
        # Lecture seule, tout en laissant la sélection et Ctrl+C
        t.bind("<Key>", lambda ev: None if ev.state & 4 and ev.keysym.lower() in "cal" else "break")
        t.bind("<<Paste>>", lambda ev: "break")
        t.bind("<<Cut>>", lambda ev: "break")
        t.bind("<<PasteSelection>>", lambda ev: "break")

    def _construire_droite(self, parent):
        self.v_dx = tk.StringVar()
        self.v_env, self.v_recu = tk.StringVar(value="599"), tk.StringVar(value="599")
        self.v_nom = tk.StringVar()
        c = self._carte(parent)
        self._etiq(c, "QSO en cours", police=self.f_section, fond=C_PANNEAU).pack(anchor="w")
        self._etiq(c, "son indicatif", C_AMBRE, self.f_section, fond=C_PANNEAU).pack(anchor="w", pady=(4, 0))
        self.e_dx = self._saisie(c, self.v_dx, 11, self.f_indic)
        self.e_dx.config(bg=C_FOND_TEXTE)
        self.e_dx.pack(fill="x", pady=(2, 4))
        self.b_croix = self._etiq(self.e_dx, "✕", C_GRIS, self.f_section, C_FOND_TEXTE,
                                  cursor="hand2", padx=6)
        self.b_croix.place(relx=1.0, rely=0.5, anchor="e")
        self.b_croix.bind("<Button-1>", lambda ev: self._vider_dx())
        self.l_pays = self._etiq(c, "", C_CYAN, self.f_lib, C_PANNEAU, anchor="w", justify="left",
                                 wraplength=285)
        self.l_pays.pack(fill="x")
        self.l_info = self._etiq(c, "", fond=C_PANNEAU, police=self.f_info, anchor="w")
        self.l_info.pack(fill="x")
        # Hauteur fixe : les commandes du dessous ne bougent pas quand la fiche arrive
        self.l_qrz = self._etiq(c, "", C_TEXTE, self.f_info, C_PANNEAU, anchor="nw",
                                justify="left", wraplength=290, height=5)
        self.l_qrz.pack(fill="x", pady=(4, 0))
        self.v_dx.trace_add("write", lambda *_: (self._maj_dx(), self._prevoir_fiche()))
        self.e_dx.bind("<Button-3>", lambda ev: self._page_qrz())

        g = self._carte(parent, pady=(8, 0))
        saisies = []
        for i, (lib, var) in enumerate((("reçu", self.v_recu), ("envoyé", self.v_env),
                                        ("son prénom", self.v_nom))):
            self._etiq(g, lib, police=self.f_lib, fond=C_PANNEAU).grid(row=i, column=0, sticky="w", padx=(0, 8))
            saisies.append(self._saisie(g, var, 12))
            saisies[-1].grid(row=i, column=1, sticky="we", pady=2)
        self.e_recu, self.e_envoye, _ = saisies
        self._etiq(g, "journal", police=self.f_lib, fond=C_PANNEAU).grid(row=3, column=0,
                                                                         sticky="w")
        self.l_journal = self._etiq(g, "", C_AMBRE, self.f_info, C_PANNEAU, anchor="w", width=1)
        self.l_journal.grid(row=3, column=1, sticky="we")
        self._etiq(g, "QSO", police=self.f_lib, fond=C_PANNEAU).grid(row=4, column=0, sticky="w")
        self.l_nb_qso = self._etiq(g, "0", C_TEXTE, self.f_mono, C_PANNEAU, anchor="w")
        self.l_nb_qso.grid(row=4, column=1, sticky="we")
        g.columnconfigure(1, weight=1)
        self.b_log = self._bouton(g, "Log  (Ctrl+L)", self._loguer, C_AMBRE_SOMBRE, C_AMBRE)
        self.b_log.grid(row=5, column=0, columnspan=2, sticky="we", pady=(6, 0))

        jeux = tk.Frame(parent, bg=C_FOND)
        jeux.pack(fill="x", pady=(8, 0))
        self.jeux = {}
        for jeu, nom in (("contest", "Contest"), ("qso", "QSO")):
            p = tk.Label(jeux, text=nom, font=self.f_sans, pady=3, cursor="hand2",
                         highlightthickness=1)
            p.pack(side="left", fill="x", expand=True, padx=(0 if jeu == "contest" else 4, 0))
            p.bind("<Button-1>", lambda ev, j=jeu: self._changer_jeu(j))
            self.jeux[jeu] = p

        cadre = tk.Frame(parent, bg=C_FOND)
        cadre.pack(fill="x", pady=(8, 0))
        self.outils = {}
        for i, (t, cmd) in enumerate((("Journal…", self._choisir_journal),
                                      ("Macros…", self._regler_macros),
                                      ("CTY…", self._choisir_cty), ("Station…", self._station),
                                      ("Effacer", self._effacer))):
            b = self.outils[t] = self._bouton(cadre, t, cmd)
            b.grid(row=i // 2, column=i % 2, sticky="we", columnspan=2 if i == 4 else 1, pady=2,
                   padx=(0 if i % 2 == 0 else 4, 0))
        cadre.columnconfigure((0, 1), weight=1, uniform="o")

    def _construire_liste(self, parent):
        """Indicatifs lus : propre à la CW, à droite du texte décodé."""
        cote = tk.Frame(parent, bg=C_FOND, width=240)
        cote.pack(side="right", fill="y", padx=(8, 0))
        cote.pack_propagate(False)
        c = self._carte(cote, fill="both", expand=True)
        self._etiq(c, "Indicatifs lus ici", police=self.f_section, fond=C_PANNEAU).pack(
            anchor="w")
        self.liste = tk.Text(c, bg=C_PANNEAU, fg=C_TEXTE, font=self.f_mono, relief="flat", bd=0,
                             highlightthickness=0, width=10, height=8, wrap="none",
                             cursor="arrow", state="disabled")
        self.liste.pack(fill="both", expand=True, pady=(4, 0))
        self.liste.tag_configure("sûr", foreground=C_AMBRE)
        self.liste.tag_configure("probable", foreground=C_TEXTE)
        self.liste.tag_configure("douteux", foreground=C_GRIS)
        self.liste.tag_configure("detail", foreground=C_GRIS, font=self.f_mono_p)
        self.liste.bind("<Button-1>", self._clic_liste)

    # --- émission ---------------------------------------------------------------------
    def _envoyer_tci(self, commande):
        if self.client:
            self.client.envoyer(commande)

    def _evenement_tx(self, genre, valeur):
        if genre == "texte":                        # écho en rouge du texte envoyé
            self._finir_mot()
            self._fin_de_ligne()
            self._inserer(valeur + "\n", "tx")
            self.etat = "Connecté"
        elif genre == "parti":
            if self.log_au_depart:
                self._loguer()
        elif genre == "alerte":
            self.alerte = valeur[:1].upper() + valeur[1:]
        else:
            self.etat = valeur[:1].upper() + valeur[1:]
        if genre != "texte":
            self.log_au_depart = False

    def _maj_en_tx(self):
        """Décodage suspendu du début à la fin du message, silences entre mots compris."""
        if self.suivi.en_emission != self.en_tx:
            self.en_tx = self.suivi.en_emission
            self.decodage.q.put(("raz", None))

    def _maj_emission(self):
        arme, occupe = self.suivi.arme, self.suivi.actif or self.en_tx
        self.b_armer.config(text="ÉMISSION ARMÉE" if arme else "ARMER l'émission",
                            bg=C_ROUGE_SOMBRE if arme else C_PANNEAU,
                            fg=C_ROUGE_CLAIR if arme else C_TEXTE,
                            state="normal" if self.client else "disabled")
        reste = self.suivi.reste
        self.l_tx.config(text=(f"TX  {reste:.0f} s" if reste else "TX") if self.en_tx else "RX",
                         bg=C_ROUGE if self.en_tx else C_AMBRE,
                         fg="white" if self.en_tx else C_FOND)
        self.l_alerte.config(text=self.alerte)
        self.l_vitesse.config(text=f"{self.wpm_tx or '—'} WPM")
        for b in (self.b_moins, self.b_plus):
            b.config(state="normal" if self.wpm_tx and not occupe else "disabled")
        possible = arme and not occupe
        self.b_envoyer.config(state="normal" if possible else "disabled")
        for i, n in enumerate(self.noms_macros):    # grisée aussi s'il manque une variable
            texte = self._macros()[i]["texte"]
            pret = texte.strip() == "{LOG}" or possible and not self._manque(texte)
            n.config(fg=C_TEXTE if pret else C_GRIS)

    def _armer(self):
        if self.suivi.arme:
            self.suivi.arme = False
            if self.suivi.actif:
                self.suivi.stop()
        elif not self.client:
            self.alerte = "Pas connecté"
        elif not est_indicatif(self.cfg["indicatif"]):
            self.alerte = "Règle d'abord ton indicatif (Station…)"
        else:
            self.suivi.arme, self.alerte = True, ""
        self._maj_emission()

    def _stop_tx(self):
        self.log_au_depart = False
        if self.suivi.etat != "arret":              # garde affiché « STOP SANS EFFET »
            self.alerte = ""
        self.suivi.stop()
        self._maj_en_tx()

    def _changer_vitesse(self, pas):
        if not self.wpm_tx or self.suivi.actif or self.en_tx:
            return
        self.wpm_tx = min(emission.WPM_MAX, max(emission.WPM_MIN, self.wpm_tx + pas))
        self._envoyer_tci(f"cw_macros_speed:{self.wpm_tx};")
        self._maj_emission()

    def _emettre(self, texte, loguer=False):
        """Demande l'émission ; en cas de refus, la raison s'affiche en rouge."""
        self.alerte = ""
        try:
            if not self.client:
                raise emission.TexteRefuse("pas connecté")
            self.suivi.demander(texte, self.wpm_tx, self.vfo, self.mode)
        except emission.TexteRefuse as e:
            self.alerte = f"Non émis : {e}"
            return False
        self.log_au_depart = loguer
        return True

    def _envoyer_libre(self):
        if self.v_libre.get().strip() and self._emettre(self.v_libre.get()):
            self.v_libre.set("")

    # --- macros -----------------------------------------------------------------------
    def _macros(self):
        return self.cfg["macros"][self.cfg["jeu"]]

    def _changer_jeu(self, jeu):
        self.cfg["jeu"] = jeu
        for j, p in self.jeux.items():
            on = j == jeu
            p.config(bg=C_AMBRE if on else C_FOND, fg=C_FOND if on else C_GRIS,
                     highlightbackground=C_AMBRE if on else C_BORD)
        self._dessiner_macros()

    @staticmethod
    def _aspect(tuile, relief="raised", fond=C_BOUTON):
        """Tuile de macro au repos, survolée ou enfoncée."""
        tuile.config(relief=relief, bg=fond)
        for w in tuile.winfo_children():
            w.config(bg=fond)

    def _dessiner_macros(self):
        """Une ligne de tuiles par groupe (RUN, S&P) ; Fn suit l'ordre de la liste."""
        self._cacher_bulle()
        for w in self.cadre_macros.winfo_children():
            w.destroy()
        self.noms_macros, groupes = [], {}
        for i, m in enumerate(self._macros()[:12]):
            groupes.setdefault(m["groupe"], []).append(i)
        nb_col = max(len(g) for g in groupes.values())
        for ligne, (groupe, indices) in enumerate(groupes.items()):
            self._etiq(self.cadre_macros, groupe, police=self.f_mono_p, width=4,
                       anchor="w").grid(row=ligne, column=0, sticky="w")
            for col, i in enumerate(indices):
                tuile = tk.Frame(self.cadre_macros, bg=C_BOUTON, bd=2, relief="raised",
                                 cursor="hand2")
                tuile.grid(row=ligne, column=col + 1, sticky="we", padx=2, pady=2)
                t = self._etiq(tuile, f"F{i + 1}", C_AMBRE, self.f_mono, C_BOUTON)
                t.pack(side="left", padx=(6, 4), pady=4)
                n = self._etiq(tuile, self._macros()[i]["nom"], C_TEXTE, self.f_touche, C_BOUTON,
                               anchor="w")
                n.pack(side="left", fill="x", expand=True)
                for w in (tuile, t, n):
                    w.bind("<Button-1>", lambda ev, t=tuile, i=i: (
                        self._aspect(t, "sunken", C_SURVOL), self._executer(i)))
                    w.bind("<ButtonRelease-1>", lambda ev, t=tuile: self._aspect(t))
                    w.bind("<Button-3>", lambda ev, i=i: self._editer_macro(i))
                tuile.bind("<Enter>", lambda ev, t=tuile, i=i: self._prevoir_bulle(t, i))
                tuile.bind("<Leave>", lambda ev, t=tuile: self._quitter_tuile(ev, t))
                self.noms_macros.append(n)
        for col in range(1, 13):
            self.cadre_macros.columnconfigure(col, weight=1 if col <= nb_col else 0,
                                              uniform="tuiles" if col <= nb_col else "")

    def _prevoir_bulle(self, tuile, i):
        self._cacher_bulle()
        self._aspect(tuile, fond=C_SURVOL)
        self.bulle_prevue = self.r.after(400, self._montrer_bulle, tuile, i)

    def _quitter_tuile(self, ev, tuile):
        # Passer de la tuile à son texte n'est pas en sortir
        dessous = self.r.winfo_containing(ev.x_root, ev.y_root)
        if dessous is None or not f"{dessous}.".startswith(f"{tuile}."):
            self._cacher_bulle()
            self._aspect(tuile)

    def _cacher_bulle(self):
        if self.bulle_prevue:
            self.r.after_cancel(self.bulle_prevue)
            self.bulle_prevue = None
        self.bulle.place_forget()

    def _apercu(self, i):
        """Texte tel qu'il partira ; une variable vide reste visible sous la forme {DX}."""
        modele = self._macros()[i]["texte"]
        loguer, modele = "{LOG}" in modele, modele.replace("{LOG}", " ")
        valeurs = {c: v if v.strip() else f"{{{c}}}" for c, v in self._valeurs().items()}
        lignes = []
        if modele.strip():
            for cle, val in valeurs.items():
                modele = modele.replace(f"{{{cle}}}", val.upper())
            lignes.append(" ".join(modele.split()))
            manque = self._manque(self._macros()[i]["texte"])
            if manque:
                lignes.append(f"→ {manque}")
            elif self.wpm_tx:
                try:
                    d = emission.duree(emission.nettoyer(modele), self.wpm_tx)
                    lignes.append(f"→ {d:.0f} s à {self.wpm_tx} WPM")
                except emission.TexteRefuse as e:
                    lignes.append(f"→ {e}")
        if loguer:
            lignes.append("→ enregistre le QSO dans le journal" +
                          (" et l'envoie au logbook" if self.cfg["logbook"] else ""))
        return "\n".join(lignes) or "macro vide"

    def _montrer_bulle(self, tuile, i):
        self.bulle_prevue = None
        largeur = self.r.winfo_width()
        self.bulle.config(text=self._apercu(i), wraplength=min(640, largeur - 60))
        self.bulle.update_idletasks()
        x = tuile.winfo_rootx() - self.r.winfo_rootx()
        # Au-dessus de la ligne ARMER : ni STOP ni les messages rouges ne sont cachés
        y = self.b_armer.winfo_rooty() - self.r.winfo_rooty() - self.bulle.winfo_reqheight() - 6
        x = max(10, min(x, largeur - self.bulle.winfo_reqwidth() - 10))
        self.bulle.place(x=x, y=max(0, y))
        self.bulle.lift()

    def _touche(self, n):
        if n <= len(self._macros()):
            self._executer(n - 1)
        return "break"

    def _valeurs(self):
        return {"MOI": self.cfg["indicatif"], "DX": self.v_dx.get(), "ECH": self.cfg["echange"],
                "NOM": self.cfg["nom"], "QTH": self.cfg["qth"],
                "RST": (self.v_env.get().strip() or "599").replace("9", "N")}

    def _manque(self, modele):
        """Ce qui empêche d'émettre la macro, en clair ; vide si elle est prête."""
        try:
            emission.substituer(modele.replace("{LOG}", " "), self._valeurs())
        except emission.TexteRefuse as e:
            return str(e)
        return ""

    def _executer(self, i):
        modele = self._macros()[i]["texte"]
        loguer = "{LOG}" in modele
        modele = modele.replace("{LOG}", " ")
        if not modele.strip():
            if loguer:
                self._loguer()
            return
        manque = self._manque(modele)
        if manque:
            self.alerte = f"F{i + 1} non émise : {manque}"
            if "correspondant" in manque:
                self.e_dx.focus_set()
            return
        texte = emission.substituer(modele, self._valeurs())
        self._emettre(texte, loguer)                # {LOG} : enregistré quand le poste émet

    def _editer_macro(self, i):
        m = self._macros()[i]
        f = tk.Toplevel(self.r)
        f.title(f"Macro F{i + 1}")
        f.transient(self.r)
        f.configure(bg=C_FOND, padx=12, pady=10)
        v_nom, v_texte = tk.StringVar(value=m["nom"]), tk.StringVar(value=m["texte"])
        for ligne, (lib, var, larg) in enumerate((("Nom", v_nom, 20), ("Texte", v_texte, 70))):
            self._etiq(f, lib).grid(row=ligne, column=0, sticky="w", padx=(0, 8), pady=3)
            self._saisie(f, var, larg).grid(row=ligne, column=1, sticky="w", pady=3)
        self._etiq(f, "{MOI} {DX} {ECH} {RST} {NOM} {QTH}   {LOG} enregistre le QSO   "
                      "= BT   + AR   ( KN", police=self.f_mono_p).grid(
            row=2, column=1, sticky="w")
        err = self._etiq(f, "", C_ROUGE_CLAIR, self.f_sans_p)
        err.grid(row=3, column=1, sticky="w")

        def valider(_ev=None):
            texte = v_texte.get().strip()
            try:
                emission.verifier_macro(texte)
            except emission.TexteRefuse as e:
                err.config(text=f"Refusé : {e}")
                return
            m["nom"], m["texte"] = v_nom.get().strip() or m["nom"], texte
            sauver_config(self.cfg)
            self._dessiner_macros()
            f.destroy()
        self._bouton(f, "Enregistrer", valider, C_AMBRE_SOMBRE, C_AMBRE).grid(
            row=4, column=1, sticky="e", pady=(6, 0))
        f.bind("<Return>", valider)

    def _regler_macros(self):
        """Fenêtre de réglage : les noms et les textes des deux jeux."""
        if self.fen_macros and self.fen_macros.winfo_exists():
            self.fen_macros.lift()
            return
        f = self.fen_macros = tk.Toplevel(self.r)
        f.title("Macros")
        f.transient(self.r)
        f.configure(bg=C_FOND, padx=12, pady=10)
        self.saisies_macros = {}
        for jeu, titre in (("contest", "Contest"), ("qso", "QSO")):
            self._etiq(f, titre, C_AMBRE, self.f_section).pack(anchor="w", pady=(4, 2))
            cadre = tk.Frame(f, bg=C_FOND)
            cadre.pack(fill="x")
            cadre.columnconfigure(3, weight=1)
            self.saisies_macros[jeu] = []
            for i, m in enumerate(self.cfg["macros"][jeu][:12]):
                v_nom, v_texte = tk.StringVar(value=m["nom"]), tk.StringVar(value=m["texte"])
                self._etiq(cadre, f"F{i + 1}", C_AMBRE, self.f_mono_p).grid(row=i, column=0,
                                                                            sticky="w")
                self._etiq(cadre, m["groupe"], police=self.f_mono_p).grid(row=i, column=1, padx=6)
                self._saisie(cadre, v_nom, 10).grid(row=i, column=2, padx=(0, 6), pady=1)
                self._saisie(cadre, v_texte, 75).grid(row=i, column=3, sticky="we", pady=1)
                self.saisies_macros[jeu].append((v_nom, v_texte))
        self._etiq(f, "{MOI} {DX} {ECH} {RST} {NOM} {QTH}   {LOG} enregistre le QSO   "
                      "= BT   + AR   ( KN", police=self.f_mono_p).pack(anchor="w", pady=(6, 0))
        self.err_macros = self._etiq(f, "", C_ROUGE_CLAIR, self.f_sans_p)
        self.err_macros.pack(anchor="w")
        bas = tk.Frame(f, bg=C_FOND)
        bas.pack(fill="x", pady=(4, 0))
        self._bouton(bas, "Textes d'origine", self._macros_origine).pack(side="left")
        self._bouton(bas, "Enregistrer", self._enregistrer_macros, C_AMBRE_SOMBRE,
                     C_AMBRE).pack(side="right")
        self._bouton(bas, "Annuler", f.destroy).pack(side="right", padx=6)
        f.bind("<Return>", lambda ev: self._enregistrer_macros())

    def _macros_origine(self):
        """Remet les textes d'origine dans les champs ; rien n'est changé avant Enregistrer."""
        for jeu, saisies in self.saisies_macros.items():
            for (v_nom, v_texte), m in zip(saisies, emission.MACROS_DEFAUT[jeu]):
                v_nom.set(m["nom"])
                v_texte.set(m["texte"])

    def _enregistrer_macros(self):
        """Tout ou rien : une seule macro refusée et aucune n'est changée."""
        for jeu, saisies in self.saisies_macros.items():
            for i, (_, v_texte) in enumerate(saisies):
                try:
                    emission.verifier_macro(v_texte.get())
                except emission.TexteRefuse as e:
                    titre = "Contest" if jeu == "contest" else "QSO"
                    self.err_macros.config(text=f"{titre} F{i + 1} refusée : {e}")
                    return
        for jeu, saisies in self.saisies_macros.items():
            for m, (v_nom, v_texte) in zip(self.cfg["macros"][jeu], saisies):
                m["nom"], m["texte"] = v_nom.get().strip() or m["nom"], v_texte.get().strip()
        sauver_config(self.cfg)
        self._dessiner_macros()
        self.fen_macros.destroy()

    # --- cascade et choix du signal ---------------------------------------------------
    def _f2x(self, f):
        return 1 + (f - F_MIN) / (F_MAX - F_MIN) * self.largeur

    def _x2f(self, x):
        return F_MIN + (x - 1) / self.largeur * (F_MAX - F_MIN)

    def _redim(self, ev):
        w = max(100, ev.width - 2)
        if w == self.largeur and self.photo:
            return
        self.largeur = w
        self.cascade = np.zeros((H_CASCADE, w, 3), np.uint8)
        self.canvas.delete("grad")
        for f in range(int(F_MIN) + 100, int(F_MAX), 100):
            x = self._f2x(f)
            self.canvas.create_line(x, H_CASCADE - 6, x, H_CASCADE + 2, fill=C_GRIS, tags="grad")
            self.canvas.create_text(x + 3, H_CASCADE, anchor="sw", text=str(f), fill=C_GRIS,
                                    font=self.f_mono_p, tags="grad")
        self._dessiner()
        self._maj_marques()

    def _dessiner(self):
        h, w = self.cascade.shape[:2]
        self.photo = tk.PhotoImage(data=f"P6 {w} {h} 255 ".encode() + self.cascade.tobytes(),
                                   format="PPM")
        self.canvas.itemconfig(self.img, image=self.photo)
        self.canvas.tag_lower(self.img)

    def _maj_marques(self):
        d, h = LARGEURS[self.cfg["filtre"]] / 2, H_CASCADE
        if d:
            g, dr = max(F_MIN, self.centre - d), min(F_MAX, self.centre + d)
            self.canvas.coords(self.zone, self._f2x(g), 2, self._f2x(dr), h - 12)
            x = self._f2x(self.centre)
            self.canvas.coords(self.trait, x, 0, x, h - 12)
        else:
            self.canvas.coords(self.zone, 0, 0, 0, 0)
            self.canvas.coords(self.trait, 0, 0, 0, 0)

    def _choisir(self, f):
        """Nouveau signal : le décodeur repart à zéro, centré dessus."""
        f = float(np.clip(f, F_MIN + 20, F_MAX - 20))
        # Un clic vise à quelques Hz près : on se cale sur la raie la plus proche
        raie = self._raie(f - 40, f + 40)
        ancien, self.centre = self.centre, raie or f
        if self.cfg["filtre"] == "Large":
            self.cfg["filtre"] = "150"
        self._maj_filtre()
        if abs(self.centre - ancien) > 50:
            self._vider_registre()

    def _raie(self, bas, haut):
        """Fréquence de la raie la plus forte entre bas et haut, si elle sort du bruit."""
        x = self.audio
        if not np.any(x):
            return None
        p = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
        f = np.fft.rfftfreq(len(x), 1 / SR)
        z = (f >= max(F_MIN, bas)) & (f <= min(F_MAX, haut))
        large = (f >= F_MIN) & (f <= F_MAX)
        if not z.any() or p[z].max() < 8 * np.median(p[large]):
            return None
        return float(f[z][np.argmax(p[z])])

    def _auto(self):
        f = self._raie(F_MIN, F_MAX)
        if f:
            self._choisir(f)
        else:
            self.etat = "Auto : aucun signal net pour l'instant"

    def _changer_filtre(self, nom):
        if nom != self.cfg["filtre"]:
            self.cfg["filtre"] = nom
            self._maj_filtre()

    def _maj_filtre(self, envoyer=True):
        for nom, p in self.puces.items():
            on = nom == self.cfg["filtre"]
            p.config(fg=C_AMBRE if on else C_GRIS, highlightbackground=C_AMBRE if on else C_BORD)
        self._maj_marques()
        if envoyer:
            self.decodage.q.put(("signal", (self.centre, LARGEURS[self.cfg["filtre"]])))

    def _changer_squelch(self, v, envoyer=True):
        v = self.cfg["squelch"] = float(v)
        self.l_sql.config(text=f"{v:g} dB" if v else "coupé")
        if envoyer:
            self.decodage.q.put(("squelch", v))

    # --- connexion --------------------------------------------------------------------
    def _basculer(self):
        if self.client:
            if self.suivi.en_emission:
                self.suivi.stop()
            self.suivi.arme = False
            self.client.stop.set()
            self.b_connexion.config(state="disabled")
        else:
            self._connecter()

    def _connecter(self):
        if self.client:
            return
        try:
            port = int(self.v_port.get())
            if not 0 < port < 65536:
                raise ValueError
        except ValueError:
            self.etat = "Port TCI invalide"
            return
        self.client = ClientTCI(self.v_host.get().strip(), port, self.args.rx, self.q)
        self.alerte = ""
        self.client.start()
        self.b_connexion.config(text="Déconnecter")

    # --- boucle -------------------------------------------------------------------------
    def _scruter(self):
        try:
            self._scruter_etape()
        finally:                                    # une erreur n'arrête pas la réception
            self.r.after(50, self._scruter)

    def _scruter_etape(self):
        self.suivi.tic()                            # d'abord : les sécurités d'émission
        for _ in range(400):
            try:
                genre, v = self.q.get_nowait()
            except queue.Empty:
                break
            if genre == "audio":
                if self.en_tx:                      # on ne décode pas sa propre émission
                    continue
                self.audio = np.concatenate([self.audio, v])[-8192:]
                self.neuf = True
                self.decodage.q.put(("audio", v))
            elif genre == "texte":
                self._recevoir(*v)
            elif genre == "vfo":
                if v != self.vfo:
                    if self.vfo:
                        self.decodage.q.put(("raz", None))
                    self.vfo, self.qsy = v, time.monotonic()
                    self._maj_freq()
            elif genre == "raz":
                self._finir_mot()
                self._fin_de_ligne()
            elif genre == "mode":
                self.mode = v.upper()
                self._maj_freq()
            elif genre == "tx":
                self.suivi.recu_trx(*v)
                self._maj_en_tx()
            elif genre == "qrz":
                self._recevoir_fiche(*v)
            elif genre == "freq_tx":
                self.suivi.recu_freq_tx(v)
            elif genre == "vitesse":
                self.wpm_tx = v
            elif genre in ("etat", "panne"):
                self.etat = v
            elif genre == "deconnecte":
                self.client = None
                self.suivi.liaison_perdue()
                self.wpm_tx = 0
                self.decodage.q.put(("raz", None))
                if not self.etat.startswith(("Erreur", "Connexion fermée")):
                    self.etat = "Déconnecté"
                self.b_connexion.config(text="Connecter", state="normal")
        self._maj_en_tx()
        # VFO stable depuis 0,8 s : on annonce la fréquence
        if self.qsy and time.monotonic() - self.qsy > 0.8:
            self.qsy = None
            if abs(self.vfo - self.vfo_registre) > 100:
                self._vider_registre()
                self.vfo_registre = self.vfo
                # L'écart choisi à la souris n'a plus de sens : retour à la note CW du poste
                if self.centre != self.cfg["tonalite"]:
                    self.centre = float(self.cfg["tonalite"])
                    self._maj_filtre()
                h = datetime.datetime.now(datetime.timezone.utc)
                self._finir_mot()
                self._fin_de_ligne()
                self._inserer(f"{self.vfo / 1000:.2f} kHz · {h:%H:%M} UTC\n", "titre")
                if self.brut:
                    self.brut.write(f"\n-- {self.vfo / 1000:.2f} kHz {h:%Y-%m-%d %H:%M} UTC --\n")
            self._maj_dx()

    def _rafraichir(self):
        try:
            if self.neuf:
                self.neuf = False
                self._ligne_cascade()
            morceaux = [self.etat]
            if self.mode and not self.mode.startswith("CW"):
                morceaux.append(f"récepteur en {self.mode}, passe en CW")
            if self.en_tx:
                morceaux.append("émission : décodage en pause")
            self.l_etat.config(text="  ·  ".join(morceaux))
            self._maj_emission()
        finally:
            self.r.after(150, self._rafraichir)

    def _ligne_cascade(self):
        x = self.audio
        s = 20 * np.log10(np.abs(np.fft.rfft(x * np.hanning(len(x)))) + 1e-9)
        f = np.fft.rfftfreq(len(x), 1 / SR)
        ligne = np.interp(self._x2f(np.arange(self.largeur) + 1), f, s)
        # Le bruit DANS le filtre du poste sert de référence, sinon tout sature
        bas = np.percentile(ligne, 30)
        dedans = ligne[ligne > bas + 15]
        if len(dedans) > 0.15 * len(ligne):
            bas = np.median(dedans)
        self.plancher = bas if self.plancher is None else 0.9 * self.plancher + 0.1 * bas
        v = np.clip((ligne - self.plancher - 3) / 35, 0, 1)
        self.cascade[1:] = self.cascade[:-1].copy()
        self.cascade[0] = self.lut[(v * 255).astype(np.uint8)]
        self._dessiner()

    # --- texte ----------------------------------------------------------------------------
    def _inserer(self, texte, *tags):
        en_bas = self.texte.yview()[1] > 0.999      # ne pas voler la vue si on relit plus haut
        self.texte.insert("end-1c", texte, tags)
        if en_bas:
            self.texte.see("end")

    def _fin_de_ligne(self):
        if self.texte.get("end-2c", "end-1c") not in ("\n", ""):
            self._inserer("\n")

    def _effacer_attente(self):
        r = self.texte.tag_ranges("attente")
        for a, b in reversed(list(zip(r[::2], r[1::2]))):
            self.texte.delete(a, b)

    def _recevoir(self, sur, attente, wpm, relief):
        """Texte confirmé (mot par mot) puis texte provisoire en gris."""
        self._effacer_attente()
        if self.brut and sur:
            self.brut.write(sur)
            self.brut.flush()
        self.l_wpm.config(text=f"{wpm:.0f} WPM" if wpm else "— WPM")
        self.l_relief.config(text=f"relief {relief:.0f} dB")
        if sur.strip():
            if self.muet >= 6:                      # reprise après un silence
                self._fin_de_ligne()
            self.muet = 0
            for c in sur:
                if c == " ":
                    self._finir_mot()
                else:
                    self.mot += c
        else:
            self.muet += 1
            if self.muet == 3 and not attente.strip():
                self._finir_mot()
                if self._noter_recolles(self.recolleur.finir()):
                    self._maj_liste()
        reste = self.mot + attente
        if reste.strip():
            self._inserer(reste, "attente")

    def _finir_mot(self):
        """Le mot est complet : séparation des mots collés, indicatifs, affichage."""
        self._effacer_attente()
        mot, self.mot = self.mot, ""
        if not mot:
            return
        change = self._noter_recolles(self.recolleur.ajouter(mot))
        for m in separer_mot(mot):
            nu = m.strip("?.,/")
            connu = est_indicatif(nu) and self._prefixe_connu(nu)
            if connu and nu != self.cfg["indicatif"]:
                self.registre.ajouter(nu)
                change = True
            self._inserer(m, *(("indicatif",) if connu else ()))
            self._inserer(" ")
        if change:
            self._maj_liste()

    def _prefixe_connu(self, call):
        """Un maritime mobile (/MM) n'a pas de pays, mais reste un indicatif valable."""
        return not self.cty or bool(self.cty.chercher(call.removesuffix("/MM")))

    def _noter_recolles(self, calls):
        """Indicatifs hachés reconstitués : comptés à part, le texte affiché ne change pas."""
        calls = [c for c in calls if c != self.cfg["indicatif"]
                 and self._prefixe_connu(c)]
        for c in calls:
            self.registre.ajouter_recolle(c)
        return bool(calls)

    def _mot_sous(self, widget, ev):
        i = widget.index(f"@{ev.x},{ev.y}")
        ligne, col = map(int, i.split("."))
        txt = widget.get(f"{ligne}.0", f"{ligne}.end")
        a = b = min(col, len(txt))
        ok = lambda c: c.isalnum() or c == "/"
        while a > 0 and ok(txt[a - 1]):
            a -= 1
        while b < len(txt) and ok(txt[b]):
            b += 1
        return txt[a:b].strip("/")

    def _clic_texte(self, ev):
        self._prendre(self._mot_sous(self.texte, ev))

    def _prendre(self, call):
        if est_indicatif(call):
            if call != self.v_dx.get().strip().upper():
                self.v_nom.set("")
                self.v_env.set("599")
                self.v_recu.set("599")
            self.v_dx.set(call)

    # --- indicatifs --------------------------------------------------------------------------
    def _vider_registre(self):
        self.registre.vider()
        self.recolleur = Recolleur()
        self._maj_liste()

    def _maj_liste(self):
        li = self.liste
        li.config(state="normal")
        li.delete("1.0", "end")
        self.lignes_liste = []
        for call, etat, n, variantes in self.registre.liste()[:12]:
            info = self.cty.chercher(call) if self.cty else None
            li.insert("end", f"{call:<10}", etat)
            li.insert("end", f" {etat}" + (f" ×{n}" if n > 1 else "") + "\n", "detail")
            details = [info["pays"] if info else MARITIME if call.endswith("/MM") else ""]
            details += [f"lu aussi {v}" for v in variantes[:3]]
            for d in details:
                li.insert("end", f"  {d}\n", "detail")
            self.lignes_liste += [call] * (1 + len(details))
        li.config(state="disabled")

    def _clic_liste(self, ev):
        n = int(self.liste.index(f"@{ev.x},{ev.y}").split(".")[0]) - 1
        if n < len(getattr(self, "lignes_liste", [])):
            self._prendre(self.lignes_liste[n])
        return "break"

    # --- QSO et journal ------------------------------------------------------------------------
    def _maj_freq(self):
        f = f"{self.vfo / 1e6:.6f}"
        self.l_freq.config(text=f[:-3])
        self.l_freq_fin.config(text="." + f[-3:])
        self.l_bande.config(text=" · ".join(
            ["MHz"] + [m for m in (self.mode, Journal.bande(self.vfo)) if m]))

    def _maj_dx(self):
        call = self.v_dx.get().strip().upper()
        info = self.cty.chercher(call) if self.cty and len(call) >= 2 else None
        self.l_pays.config(text=f"{info['pays']} ({info['pfx'].lstrip('*')})" if info else
                           MARITIME if call.endswith("/MM") else "" if self.cty or not call else "pas de cty.dat : bouton CTY…")
        zone = f"zone CQ {info['cq']} · {info['cont']}" if info else ""
        deja = bool(call) and self.journal.doublon(call, self.vfo)
        self.l_info.config(text=" · ".join(x for x in (zone, "déjà fait" if deja else "") if x),
                           fg=C_ROUGE_CLAIR if deja else C_GRIS)

    # --- fiche QRZ
    def _prevoir_fiche(self):
        """L'indicatif a changé : oublie la fiche, en demande une quand la frappe s'arrête."""
        call = self.v_dx.get().strip().upper()
        if call == self.qrz_call:
            return
        self.qrz_call, self.fiche = call, None
        self.l_qrz.config(text="")
        if self.nom_auto and self.v_nom.get() == self.nom_auto:
            self.v_nom.set("")                      # prénom de la station précédente
        self.nom_auto = ""
        if self.qrz_prevue:
            self.r.after_cancel(self.qrz_prevue)
            self.qrz_prevue = None
        if self.cfg["qrz"] and est_indicatif(call):
            self.qrz_prevue = self.r.after(800, self._demander_fiche, call)

    def _demander_fiche(self, call):
        self.qrz_prevue = None
        self.qrz.demander(call, self.cfg["indicatif"], self.cfg["qrz"])

    def _recevoir_fiche(self, call, fiche, erreur):
        if call != self.qrz_call:                   # l'opérateur est déjà passé à une autre
            return
        self.fiche = fiche
        self.l_qrz.config(text=lignes(fiche) if fiche else f"QRZ : {erreur or 'pas de fiche'}",
                          fg=C_TEXTE if fiche else C_GRIS)
        if fiche and not self.v_nom.get().strip():
            self.nom_auto = fiche["prenom"]
            self.v_nom.set(self.nom_auto)

    def _page_qrz(self):
        call = self.v_dx.get().strip().upper()
        if call:
            webbrowser.open("https://www.qrz.com/db/" + urllib.parse.quote(call))

    def _loguer(self):
        call = self.v_dx.get().strip().upper()
        if not call:
            self.etat = "Pas d'indicatif à enregistrer"
            return
        if not self.vfo:
            self.etat = "QSO non enregistré : fréquence inconnue, connecte-toi au TCI"
            return
        if not est_indicatif(call) and call != self.log_douteux:
            self.log_douteux = call                 # un indicatif très spécial reste possible
            self.alerte = (f"QSO non enregistré : « {call} » ne ressemble pas à un indicatif. "
                           "Log à nouveau pour l'enregistrer quand même")
            return
        if self.log_douteux:
            self.log_douteux = self.alerte = ""
        t = datetime.datetime.now(datetime.timezone.utc)
        info = self.cty.chercher(call) if self.cty else None
        champs = {"CALL": call, "QSO_DATE": f"{t:%Y%m%d}", "TIME_ON": f"{t:%H%M%S}",
                  "BAND": Journal.bande(self.vfo), "FREQ": f"{self.vfo / 1e6:.6f}", "MODE": "CW",
                  "RST_SENT": self.v_env.get().strip().upper() or "599",
                  "RST_RCVD": self.v_recu.get().strip().upper() or "599",
                  "NAME": ascii_seul(self.v_nom.get().strip()),
                  "STATION_CALLSIGN": self.cfg["indicatif"]}
        if info:
            champs.update(COUNTRY=ascii_seul(info["pays"]), CONT=info["cont"], CQZ=str(info["cq"]))
        if self.fiche and not self.fiche["ailleurs"]:
            champs.update(QTH=ascii_seul(self.fiche["ville"]), GRIDSQUARE=self.fiche["locator"])
        try:
            self.journal.ajouter(champs)
        except OSError as e:
            self.etat = f"Journal : écriture impossible ({e})"
            return
        suite = ""
        if self.cfg["logbook"]:
            try:
                envoyer_logbook(self.cfg["logbook"], champs)
                suite = "envoyé au logbook"         # UDP : aucun accusé de réception
            except (OSError, ValueError) as e:
                print(f"Logbook {self.cfg['logbook']} : {e}")
                suite = "PAS envoyé au logbook (" + (
                    "il n'écoute pas" if isinstance(e, ConnectionRefusedError) else str(e)) + ")"
        self._effacer_attente()
        self._fin_de_ligne()
        self._inserer(f"[LOG {t:%H:%M}z] {call} {champs['BAND']} env {champs['RST_SENT']} "
                      f"reçu {champs['RST_RCVD']}{' · ' + suite if suite else ''}\n", "log")
        self.etat = f"{call} enregistré dans {self.journal.chemin.name}"
        if suite:
            self.etat += ", " + suite
        self._vider_dx()
        self._maj_journal()

    def _vider_dx(self):
        """Après un Log, ou par la croix : prêt pour la station suivante."""
        self.v_dx.set("")
        self.v_nom.set("")
        self.v_env.set("599")
        self.v_recu.set("599")
        self.e_dx.focus_set()

    def _maj_journal(self):
        self.l_journal.config(text=self.journal.chemin.name)
        self.l_nb_qso.config(text=str(len(self.journal.lire())))

    def _choisir_journal(self):
        a = self.journal.chemin
        c = filedialog.asksaveasfilename(
            parent=self.r, title="Journal ADIF (existant : les QSO s'ajoutent à la suite)",
            initialdir=str(a.parent if a.parent.exists() else Path.home()), initialfile=a.name,
            defaultextension=".adi", confirmoverwrite=False,
            filetypes=[("ADIF", "*.adi *.adif"), ("Tous les fichiers", "*")])
        if c:
            self.journal = Journal(c)
            self.cfg["journal"] = c
            sauver_config(self.cfg)
            self._maj_journal()
            self._maj_dx()

    def _choisir_cty(self):
        c = filedialog.askopenfilename(
            parent=self.r, title="Fichier pays cty.dat (AD1C)",
            initialdir=str(self.cty.chemin.parent if self.cty else Path.home()),
            filetypes=[("Fichier pays", "*.dat *.DAT"), ("Tous les fichiers", "*")])
        if not c:
            return
        try:
            self.cty = CTY(c)
        except (OSError, ValueError) as e:
            messagebox.showerror("cty.dat", f"Fichier refusé : {e}", parent=self.r)
            return
        self.cfg["cty"] = c
        sauver_config(self.cfg)
        self._maj_liste()
        self._maj_dx()

    def _station(self):
        f = tk.Toplevel(self.r)
        f.title("Station")
        f.transient(self.r)
        f.configure(bg=C_FOND, padx=12, pady=10)
        champs = (("indicatif", "Mon indicatif"), ("nom", "Prénom {NOM}"), ("qth", "QTH {QTH}"),
                  ("echange", "Échange contest {ECH}"), ("logbook", "Logbook UDP (vide = non)"),
                  ("qrz", "Fiches QRZ : fichier .ini (vide = non)"))
        v, saisies = {}, []
        for ligne, (cle, lib) in enumerate(champs):
            v[cle] = tk.StringVar(value=self.cfg[cle])
            self._etiq(f, lib).grid(row=ligne, column=0, sticky="w", padx=(0, 8), pady=2)
            saisies.append(self._saisie(f, v[cle], 32))
            saisies[-1].grid(row=ligne, column=1, pady=2)
        err = self._etiq(f, "", C_ROUGE_CLAIR, self.f_sans_p)
        err.grid(row=len(champs), column=0, columnspan=2, sticky="w")

        def valider(_ev=None):
            call = v["indicatif"].get().strip().upper()
            if not est_indicatif(call):
                err.config(text="Indique un indicatif valide.")
                return
            try:
                autres = {c: emission.nettoyer(v[c].get()) if v[c].get().strip() else ""
                          for c in ("nom", "qth", "echange")}
            except emission.TexteRefuse as e:
                err.config(text=f"Refusé : {e}")
                return
            logbook = v["logbook"].get().strip()
            try:
                if logbook:
                    adresse_udp(logbook)
            except ValueError as e:
                err.config(text=f"Logbook : {e}")
                return
            qrz = v["qrz"].get().strip()
            try:
                if qrz:
                    lire_identifiants(qrz)
            except ErreurQRZ as e:
                err.config(text=f"Fiches QRZ : {e}")
                return
            self.cfg.update(indicatif=call, logbook=logbook, qrz=qrz, **autres)
            sauver_config(self.cfg)
            self.l_moi.config(text=call)
            f.destroy()
            self._connecter()
        self._bouton(f, "Enregistrer", valider, C_AMBRE_SOMBRE, C_AMBRE).grid(
            row=len(champs) + 1, column=1, sticky="e", pady=(6, 0))
        f.bind("<Return>", valider)
        saisies[0].focus_set()

    def _effacer(self):
        self.mot = ""
        self.decodage.q.put(("oubli", None))
        self.texte.delete("1.0", "end")
        self._vider_registre()

    def _quitter(self):
        self._cacher_bulle()
        sauver_config(self.cfg)
        if self.client:
            if self.suivi.en_emission:              # STOP part avant la déconnexion
                self.suivi.stop()
            self.client.stop.set()
            self.client.join(1.0)
        self.decodage.q.put(("fin", None))
        self.decodage.join(3.0)                     # ne pas couper le moteur en plein calcul
        if self.brut:
            self.brut.close()
        self.r.destroy()


def main():
    p = argparse.ArgumentParser(description="Emile-CW : terminal CW pour Linux via TCI")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=50001)
    p.add_argument("--rx", type=int, default=0, help="récepteur TCI (0 = RX1)")
    p.add_argument("--journal-texte", help="copie du texte brut décodé dans ce fichier")
    args = p.parse_args()
    racine = tk.Tk(className="Emile-CW")
    icone = Path(__file__).resolve().parent / "docs" / "emile-cw-icone.png"
    if icone.is_file():
        racine.iconphoto(True, tk.PhotoImage(file=str(icone)))
    racine.geometry(f"{TAILLE[0]}x{TAILLE[1]}")
    racine.minsize(*TAILLE_MIN)
    Application(racine, args)
    racine.mainloop()


if __name__ == "__main__":
    main()
