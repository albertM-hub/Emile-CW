"""Fiche QRZ.com du correspondant, par le service XML (abonnement QRZ nécessaire).

L'utilisateur et le mot de passe sont lus dans un fichier .ini, celui de Station Master
par exemple ; ils n'en sont jamais recopiés.

Copyright (C) 2026 Albert Müller, ON5AM, licence GNU GPL version 3.
"""
import configparser
import math
import queue
import threading
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

URL = "https://xmldata.qrz.com/xml/current/"
ATTENTE = 8                 # s, réponse du serveur


class ErreurQRZ(Exception):
    """Le message de l'exception est affiché tel quel dans la fenêtre."""


def lire_identifiants(chemin):
    """(utilisateur, mot de passe) d'un fichier .ini : [API], QRZ_User et QRZ_Pass."""
    ini = configparser.ConfigParser(interpolation=None)
    try:
        with open(Path(chemin).expanduser(), encoding="utf-8") as f:
            ini.read_file(f)
    except (OSError, ValueError, configparser.Error):
        raise ErreurQRZ("fichier d'identifiants illisible") from None
    nom = ini.get("API", "QRZ_User", fallback="").strip()
    passe = ini.get("API", "QRZ_Pass", fallback="").strip()
    if not nom or not passe:
        raise ErreurQRZ("identifiants absents du fichier")
    return nom, passe


def distance_cap(a, b):
    """(km, degrés) de a vers b, positions (lat, lon), par le chemin le plus court."""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    d = lo2 - lo1
    h = (math.sin((la2 - la1) / 2) ** 2
         + math.cos(la1) * math.cos(la2) * math.sin(d / 2) ** 2)
    cap = math.atan2(math.sin(d) * math.cos(la2),
                     math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(d))
    return round(2 * 6371 * math.asin(min(1.0, math.sqrt(h)))), round(math.degrees(cap)) % 360


def lignes(fiche):
    """Texte court de la fiche, pour la fenêtre."""
    if fiche["ailleurs"]:       # portable, mobile... : la position du domicile tromperait
        position = f"fiche de {fiche['call']}, en déplacement"
    else:
        position = " · ".join(x for x in (
            fiche["locator"], "" if fiche["km"] is None else f"{fiche['km']} km · {fiche['cap']}°")
            if x)
    return "\n".join(x for x in (
        " · ".join(x for x in (fiche["prenom"], fiche["ville"]) if x), position,
        " · ".join(fiche["qsl"])) if x)


class ServiceQRZ(threading.Thread):
    """Recherches en arrière-plan. Dépose ("qrz", (indicatif, fiche ou None, erreur))."""

    def __init__(self, sortie):
        super().__init__(daemon=True)
        self.sortie, self.q = sortie, queue.Queue()
        self.cle, self.refuses = "", None       # session QRZ ; identifiants déjà refusés
        self.connues = {}                       # indicatif -> données QRZ, ou None

    def demander(self, call, moi, chemin):
        self.q.put((call, moi, chemin))

    def run(self):
        while True:
            demande = self.q.get()
            while not self.q.empty():           # seule la dernière demande compte
                demande = self.q.get()
            try:
                res = self.chercher(*demande), ""
            except ErreurQRZ as e:
                res = None, str(e)
            except Exception as e:              # le service doit survivre à une réponse imprévue
                res = None, f"réponse imprévue ({type(e).__name__})"
            self.sortie.put(("qrz", (demande[0], *res)))

    def chercher(self, call, moi, chemin):
        """Fiche de call (dict), ou None. moi : mon indicatif, pour la distance et le cap."""
        d = self._donnees(call, chemin)
        if d is None and "/" in call:           # M/ON5AM/P : fiche de ON5AM
            base = max(call.split("/"), key=len)
            d = self._donnees(base, chemin)
        if d is None:
            return None
        trouve = d.get("call", call).upper()
        ville = ", ".join(x for x in (d.get("addr2", ""), d.get("state", "")) if x)
        fiche = {"call": trouve, "ailleurs": "/" in call and trouve != call,
                 "prenom": d.get("fname") or d.get("name", ""), "ville": ville,
                 "locator": d.get("grid", "").upper(), "km": None, "cap": None,
                 "qsl": [nom for cle, nom in (("lotw", "LoTW"), ("eqsl", "eQSL"),
                                              ("mqsl", "QSL papier")) if d.get(cle) == "1"]}
        ici, la = self._position(self._ma_fiche(moi, chemin)), self._position(d)
        if ici and la:
            fiche["km"], fiche["cap"] = distance_cap(ici, la)
        return fiche

    def _ma_fiche(self, moi, chemin):
        try:
            return self._donnees(moi, chemin) if moi else None
        except ErreurQRZ:                       # sans elle, il ne manque que la distance
            return None

    @staticmethod
    def _position(d):
        """(lat, lon), ou None si QRZ ne connaît que le pays."""
        try:
            if d and d.get("geoloc") not in ("dxcc", "none"):
                return float(d["lat"]), float(d["lon"])
        except (KeyError, ValueError):
            pass
        return None

    def _donnees(self, call, chemin):
        if call in self.connues:
            return self.connues[call]
        neuve = not self.cle
        if neuve:
            self._ouvrir(chemin)
        fiche, session = self._appel(s=self.cle, callsign=call)
        erreur = session.get("Error", "")
        if not fiche and erreur and "not found" not in erreur.lower() and not neuve:
            self._ouvrir(chemin)                # session expirée : une seule nouvelle tentative
            fiche, session = self._appel(s=self.cle, callsign=call)
            erreur = session.get("Error", "")
        if not fiche and "not found" not in erreur.lower():
            self.cle = ""
            raise ErreurQRZ(erreur[:60] or "réponse vide")
        self.connues[call] = fiche or None
        return self.connues[call]

    def _ouvrir(self, chemin):
        self.cle = ""
        identifiants = lire_identifiants(chemin)
        if identifiants == self.refuses:        # ne pas insister : QRZ bloquerait le compte
            raise ErreurQRZ("identifiants refusés")
        _, session = self._appel(username=identifiants[0], password=identifiants[1],
                                 agent="Emile-CW")
        self.cle = session.get("Key", "")
        if not self.cle:
            erreur = session.get("Error", "")
            if "incorrect" in erreur.lower():
                self.refuses = identifiants
                raise ErreurQRZ("identifiants refusés")
            raise ErreurQRZ(erreur[:60] or "connexion impossible")

    @staticmethod
    def _appel(**champs):
        """(fiche, session) ; envoi par POST, le mot de passe n'est donc pas dans l'adresse."""
        try:
            with urllib.request.urlopen(URL, urllib.parse.urlencode(champs).encode(),
                                        timeout=ATTENTE) as r:
                racine = ET.fromstring(r.read(1_000_000))
        except (OSError, ET.ParseError):
            raise ErreurQRZ("service injoignable") from None
        res = {"Callsign": {}, "Session": {}}
        for partie in racine:
            nom = partie.tag.rpartition("}")[2]
            if nom in res:
                res[nom] = {e.tag.rpartition("}")[2]: (e.text or "").strip() for e in partie}
        return res["Callsign"], res["Session"]
