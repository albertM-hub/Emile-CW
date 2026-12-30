"""Émission CW par le TCI : macros, contrôle du texte et surveillance de l'émission.

Aucun réseau ni fenêtre ici : SuiviTX reçoit une fonction d'envoi et une horloge,
ce qui permet d'essayer toutes les sécurités sans poste.

Copyright (C) 2026 Albert Müller, ON5AM, licence GNU GPL version 3.
"""
import re
import time
import unicodedata

DUREE_MAX = 120.0           # s, au-delà le texte est refusé
ECART_TX_MAX = 1000         # Hz entre la fréquence écoutée et la fréquence d'émission
WPM_MIN, WPM_MAX = 5, 100   # limites du serveur TCI d'AetherSDR pour un Flex

# Variables : {MOI} {DX} {ECH} {RST} {NOM} {QTH} ; {LOG} enregistre le QSO.
# Signes du manipulateur du Flex : « = » BT, « + » AR, « ( » KN.
MACROS_DEFAUT = {
    "contest": [
        {"groupe": "RUN", "nom": "CQ", "texte": "CQ TEST {MOI} {MOI} TEST"},
        {"groupe": "RUN", "nom": "Échange", "texte": "{DX} {ECH}"},
        {"groupe": "RUN", "nom": "TU", "texte": "TU {MOI} TEST"},
        {"groupe": "RUN", "nom": "Son call", "texte": "{DX}"},
        {"groupe": "RUN", "nom": "QRZ?", "texte": "QRZ? {MOI}"},
        {"groupe": "RUN", "nom": "AGN?", "texte": "AGN?"},
        {"groupe": "RUN", "nom": "Log", "texte": "{LOG}"},
        {"groupe": "S&P", "nom": "Mon call", "texte": "{MOI}"},
        {"groupe": "S&P", "nom": "Échange", "texte": "TU {ECH}"},
        {"groupe": "S&P", "nom": "AGN?", "texte": "AGN?"},
        {"groupe": "S&P", "nom": "Log", "texte": "{LOG}"},
    ],
    "qso": [
        {"groupe": "RUN", "nom": "CQ", "texte": "CQ CQ DE {MOI} {MOI} PSE K"},
        {"groupe": "RUN", "nom": "QRZ?", "texte": "QRZ? DE {MOI} K"},
        {"groupe": "RUN", "nom": "Report",
         "texte": "{DX} DE {MOI} = TNX FER CALL = UR RST {RST} {RST} = NAME {NOM} {NOM} "
                  "= QTH {QTH} {QTH} = HW? {DX} DE {MOI} ("},
        {"groupe": "RUN", "nom": "73",
         "texte": "{DX} DE {MOI} = FB OM = TNX FER QSO = 73 ES GOOD DX = {DX} DE {MOI} +"},
        {"groupe": "S&P", "nom": "Appel", "texte": "{MOI} {MOI}"},
        {"groupe": "S&P", "nom": "Report",
         "texte": "{DX} DE {MOI} = TNX INFO = UR RST {RST} {RST} = NAME {NOM} = QTH {QTH} "
                  "= BTU {DX} DE {MOI} ("},
        {"groupe": "S&P", "nom": "73",
         "texte": "{DX} DE {MOI} = TNX FER QSO = GOOD DX = 73 {DX} DE {MOI} +"},
    ],
}

MORSE = dict(zip(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789?/=+(",
    ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- "
    ".-- -..- -.-- --.. ----- .---- ..--- ...-- ....- ..... -.... --... ---.. ----. "
    "..--.. -..-. -...- .-.-. -.--.".split()))


class TexteRefuse(ValueError):
    """Le message de l'exception est affiché tel quel dans la fenêtre."""


def substituer(modele, valeurs):
    """Remplace les variables. Une variable vide ou inconnue fait refuser la macro."""
    def valeur(m):
        nom = m.group(1).strip().upper()
        if nom not in valeurs:
            raise TexteRefuse(f"variable {{{nom}}} inconnue")
        v = str(valeurs[nom]).strip()
        if not v:
            raise TexteRefuse("tape l'indicatif du correspondant dans « son indicatif », à droite"
                              if nom == "DX" else f"règle {{{nom}}} dans Station…")
        return v
    return re.sub(r"\{([^{}]*)\}", valeur, modele)


def nettoyer(texte):
    """Texte prêt à émettre : majuscules sans accents, espaces simples, signes sûrs."""
    t = unicodedata.normalize("NFKD", texte.upper())
    t = " ".join("".join(c for c in t if not unicodedata.combining(c)).split())
    if not t:
        raise TexteRefuse("texte vide")
    for c in t:
        if c != " " and c not in MORSE:
            raise TexteRefuse(f"signe « {c} » non prévu en CW")
    # AetherSDR prend « +MOT » pour un changement de vitesse au lieu d'émettre AR
    if re.search(r"(?:^| )\++[^ +]", t):
        raise TexteRefuse("« + » (AR) doit être entouré d'espaces")
    return t


def verifier_macro(modele):
    """Lève TexteRefuse si la macro ne pourrait pas partir, même toutes variables remplies."""
    reste = modele.replace("{LOG}", " ")
    if reste.strip() or not modele.strip():         # {LOG} seul est permis
        nettoyer(substituer(reste, dict(MOI="ON5AM", DX="ON5AM", ECH="5NN", RST="5NN",
                                        NOM="NOM", QTH="QTH")))


def duree(texte, wpm):
    """Durée en secondes, norme PARIS : un point dure 1,2 / WPM seconde."""
    points = 0
    for mot in texte.split():
        for c in mot:
            points += sum(1 if e == "." else 3 for e in MORSE[c]) + len(MORSE[c]) - 1 + 3
        points += 4                                 # 3 déjà comptés + 4 = 7 entre les mots
    return points * 1.2 / wpm


class SuiviTX:
    """Conduit une émission et la surveille. Tout s'exécute dans le fil de la fenêtre.

    envoyer(commande) transmet au serveur TCI. evenement(genre, valeur) prévient la fenêtre :
      "texte"  le texte vient d'être envoyé au poste
      "parti"  le poste confirme qu'il émet
      "info"   message ordinaire          "alerte"  message à montrer en rouge
    """
    ATTENTE_FREQ = 1.0      # réponse à tx_frequency
    ATTENTE_TX = 2.0        # passage en émission
    CALME = 1.5             # réception continue avant de déclarer la fin
    CALME_LONG = 4.0        # idem, si le texte finit bien plus tôt que prévu
    ATTENTE_STOP = 1.0      # retour en réception après STOP

    def __init__(self, envoyer, evenement, rx=0, horloge=time.monotonic):
        self.envoyer, self.evenement, self.rx, self.horloge = envoyer, evenement, rx, horloge
        self.etat = "repos"             # repos, verif, attente, emission, arret
        self.trx = False                # ce que dit le poste pour notre récepteur
        self.arme = False
        self.texte, self.duree, self.vfo = "", 0.0, 0
        self.limite = 0.0               # échéance de l'état en cours
        self.debut = self.dernier_vrai = self.depuis_faux = 0.0
        self.alerte_stop = False

    @property
    def actif(self):
        return self.etat != "repos"

    @property
    def en_emission(self):
        """Vrai du départ du texte jusqu'à la fin confirmée, silences entre mots compris."""
        return self.trx or self.etat in ("attente", "emission", "arret")

    @property
    def reste(self):
        """Secondes restantes, estimées ; 0 hors d'une macro."""
        if self.etat != "emission":
            return 0.0
        return max(0.0, self.debut + self.duree - self.horloge())

    def demander(self, texte, wpm, vfo, mode):
        """Lance l'émission de « texte ». Lève TexteRefuse si une condition manque."""
        if not self.arme:
            raise TexteRefuse("émission non armée")
        if self.actif or self.trx:
            raise TexteRefuse("le poste émet déjà")
        if not mode.upper().startswith("CW"):
            raise TexteRefuse("le récepteur n'est pas en CW")
        if not vfo:
            raise TexteRefuse("fréquence inconnue")
        if not wpm:
            raise TexteRefuse("vitesse inconnue")
        texte = nettoyer(texte)
        d = duree(texte, wpm)
        if d > DUREE_MAX:
            raise TexteRefuse(f"texte trop long ({d:.0f} s, maximum {DUREE_MAX:.0f} s)")
        self.texte, self.duree, self.vfo = texte, d, vfo
        self.etat, self.limite = "verif", self.horloge() + self.ATTENTE_FREQ
        # Le texte part sur la tranche TX d'AetherSDR, pas forcément celle qu'on écoute
        self.envoyer("tx_frequency;")

    def recu_freq_tx(self, hz):
        if self.etat != "verif":
            return
        if abs(hz - self.vfo) > ECART_TX_MAX:
            self._refus(f"l'émission partirait sur {hz / 1000:.2f} kHz")
        elif not self.arme or self.trx:
            self._refus("émission désarmée" if not self.arme else "le poste émet déjà")
        else:
            self.etat, self.limite = "attente", self.horloge() + self.ATTENTE_TX
            self.envoyer(f"cw_macros:{self.rx},{self.texte};")
            self.evenement("texte", self.texte)

    def recu_trx(self, rx, actif):
        t = self.horloge()
        if rx != self.rx:
            if actif and self.etat in ("attente", "emission"):
                self.stop()
                self.evenement("alerte", f"arrêt : le poste émet sur le récepteur {rx + 1}")
            return
        if self.trx and not actif:
            self.dernier_vrai = self.depuis_faux = t
        self.trx = actif
        if actif and self.etat == "attente":
            self.etat, self.debut = "emission", t
            self.limite = t + 1.5 * self.duree + 5
            self.evenement("parti", None)

    def stop(self):
        """STOP : part toujours, même si l'on se croit en réception."""
        self.envoyer("cw_macros_stop;")
        if self.etat == "arret":
            return
        if self.etat == "verif":
            self.etat = "repos"             # rien n'est encore parti
        elif self.actif or self.trx:
            self.etat, self.limite = "arret", self.horloge() + self.ATTENTE_STOP
            self.alerte_stop = False

    def liaison_perdue(self):
        en_cours = self.en_emission
        self.etat, self.trx, self.arme = "repos", False, False
        if en_cours:
            self.evenement("alerte", "liaison perdue pendant l'émission : vérifie le poste")

    def tic(self):
        """À appeler souvent : échéances et fin de message."""
        t = self.horloge()
        if self.etat == "verif" and t > self.limite:
            self._refus("AetherSDR ne donne pas la fréquence d'émission")
        elif self.etat == "attente" and t > self.limite:
            self.stop()
            self.evenement("alerte", "le poste n'a pas émis")
        elif self.etat == "emission":
            calme = 0.0 if self.trx else t - self.depuis_faux
            if t > self.limite:
                self.stop()
                self.arme = False
                self.evenement("alerte", "coupure de sécurité : émission plus longue que prévu, "
                                         "vérifie Sync CWX dans AetherSDR")
            elif calme >= self.CALME_LONG or (calme >= self.CALME
                                              and t >= self.debut + self.duree):
                self.etat = "repos"
                self._bilan()
        elif self.etat == "arret" and t > self.limite:
            if not self.trx:
                self.etat = "repos"
                self.evenement("info", "émission arrêtée")
            elif not self.alerte_stop:
                self.alerte_stop = True
                self.arme = False
                self.envoyer("cw_macros_stop;")
                self.evenement("alerte", "STOP SANS EFFET : coupe l'émission dans AetherSDR")

    def _refus(self, raison):
        self.etat = "repos"
        self.evenement("alerte", f"non émis : {raison}")

    def _bilan(self):
        """Une durée réelle très différente trahit une vitesse CWX non liée au réglage."""
        reel = self.dernier_vrai - self.debut
        if self.duree >= 5 and not 0.7 < reel / self.duree < 1.4:
            self.evenement("alerte", f"émis en {reel:.0f} s au lieu de {self.duree:.0f} s : "
                                     "vérifie Sync CWX dans AetherSDR")
        else:
            self.evenement("info", "émission terminée")
