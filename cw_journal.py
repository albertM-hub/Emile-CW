"""Fichier pays cty.dat et journal ADIF, repris d'Emile-RTTY.

Copyright (C) 2026 Albert Müller, ON5AM, licence GNU GPL version 3.
"""
import re
import socket
from pathlib import Path

# Suffixes qui ne changent pas le pays (portable, mobile, QRP, phare...)
SUFFIXES_NEUTRES = {"P", "M", "A", "QRP", "QRPP", "LH", "B", "R", "AM", "J", "E"}


class CTY:
    """
    Lecture du cty.dat : une entité par bloc terminé par « ; »

        Madeira Islands:  33:  36:  AF:  32.75:  16.95:  0.0:  CT3:
            CQ3,CQ9,CR3,CR9,CS3,CS9,CT3,CT9,=CR3DX;

    8 champs (pays, zone CQ, zone ITU, continent, lat, lon, décalage UTC, préfixe
    principal ; « * » devant = entité WAE seulement, comptée en CQ WW), puis les alias.
    Alias : « = » devant = indicatif exact ; (n) zone CQ, [n] zone ITU, {XX} continent
    propres à cet alias.
    """

    RE_ALIAS = re.compile(r"(=?)([A-Z0-9/]+)(.*)")

    def __init__(self, chemin):
        self.chemin = Path(chemin)
        self.exacts, self.prefixes = {}, {}
        self.version = ""
        texte = self.chemin.read_text(encoding="latin-1")
        for bloc in texte.split(";"):
            morceaux = bloc.split(":", 8)
            if len(morceaux) < 9:
                continue
            pays, cq, _itu, cont, _la, _lo, _utc, principal, alias = (m.strip() for m in morceaux)
            base = {"pays": pays, "cq": int(cq), "cont": cont.upper(), "pfx": principal}
            for a in alias.replace("\n", " ").split(","):
                m = self.RE_ALIAS.match(a.strip().upper())
                if not m:
                    continue
                exact, code, options = m.groups()
                info = dict(base)
                if z := re.search(r"\((\d+)\)", options):
                    info["cq"] = int(z.group(1))
                if c := re.search(r"\{(\w+)\}", options):
                    info["cont"] = c.group(1)
                if exact and code.startswith("VER") and code[3:].isdigit():
                    self.version = code[3:]         # « =VER20260915 » : date du fichier
                (self.exacts if exact else self.prefixes)[code] = info
        if not self.prefixes:
            raise ValueError("aucune entité trouvée : ce n'est pas un cty.dat")

    @staticmethod
    def _pour_prefixe(call):
        """
        Partie de l'indicatif qui détermine le pays :
          EA8/ON5AM -> EA8   ON5AM/EA8 -> EA8   ON5AM/P -> ON5AM   W1AW/4 -> W4
        Retourne None pour un maritime mobile (/MM : pas de pays).
        """
        parties = [p for p in call.split("/") if p]
        if not parties:
            return call
        if "MM" in parties[1:]:
            return None
        # En tête, « M » ou « R » est un préfixe de pays : M/ON5AM est en Angleterre
        parties = parties[:1] + [p for p in parties[1:] if p not in SUFFIXES_NEUTRES]
        if len(parties) == 1:
            return parties[0]
        a, b = parties[0], parties[-1]
        if b.isdigit() and len(b) == 1:
            # W1AW/4 : même préfixe, autre région d'appel
            m = re.match(r"([A-Z0-9]*?[A-Z])(\d)", a)
            return (m.group(1) + b) if m else a
        return a if len(a) <= len(b) else b

    def chercher(self, call):
        """dict {pays, cq, cont, pfx} ou None si inconnu."""
        call = call.upper().strip()
        if call in self.exacts:
            return self.exacts[call]
        base = self._pour_prefixe(call)
        if base is None:
            return None
        if base in self.exacts:
            return self.exacts[base]
        for n in range(len(base), 0, -1):       # préfixe le plus long d'abord
            if base[:n] in self.prefixes:
                return self.prefixes[base[:n]]
        return None


# ---------------------------------------------------------------------------
# Journal ADIF
# ---------------------------------------------------------------------------

def enregistrement(champs):
    """Un QSO en ADIF ; les valeurs vides sont omises."""
    return " ".join(f"<{k}:{len(str(v))}>{v}" for k, v in champs.items() if v) + " <EOR>"


def adresse_udp(texte):
    """« 127.0.0.1:2333 » -> ("127.0.0.1", 2333) ; ValueError si c'est mal écrit."""
    hote, _, port = texte.strip().rpartition(":")
    if not hote or not port.isdecimal() or not 0 < int(port) < 65536:
        raise ValueError("adresse attendue sous la forme 127.0.0.1:2333")
    return hote, int(port)


def envoyer_logbook(adresse, champs):
    """
    Envoie le QSO en ADIF par UDP, comme Decodium vers Station Master (port 2333).

    UDP n'a pas d'accusé de réception. Mais sur le même PC, si aucun programme n'écoute,
    le système répond tout de suite : ConnectionRefusedError.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(0.1)
        s.connect(adresse_udp(adresse))
        s.send(enregistrement(champs).encode("utf-8"))
        try:
            s.recv(1)                   # ne sert qu'à recueillir ce refus éventuel
        except TimeoutError:
            pass


class Journal:
    """
    Journal minimal au format ADIF (ajout en fin de fichier, relu au démarrage).
    Importable tel quel dans N1MM, Log4OM, CQRLOG, StationMaster, etc.
    Sert aussi à signaler les doublons : même indicatif, même bande, en CW.
    """

    BANDES = [(1.8, 2.0, "160M"), (3.5, 4.0, "80M"), (5.3, 5.45, "60M"), (7.0, 7.3, "40M"),
              (10.1, 10.15, "30M"), (14.0, 14.35, "20M"), (18.068, 18.168, "17M"),
              (21.0, 21.45, "15M"), (24.89, 24.99, "12M"), (28.0, 29.7, "10M"), (50.0, 54.0, "6M"),
              (70.0, 71.0, "4M"), (144.0, 148.0, "2M"), (420.0, 450.0, "70CM"),
              (1240.0, 1300.0, "23CM")]

    def __init__(self, chemin):
        self.chemin = Path(chemin).expanduser()
        self.contacts = set()           # (indicatif, bande) déjà dans le journal
        self._relire()

    @classmethod
    def bande(cls, f_hz):
        mhz = f_hz / 1e6
        return next((nom for bas, haut, nom in cls.BANDES if bas <= mhz <= haut), "")

    @staticmethod
    def _champ(enreg, nom):
        # Champ ADIF : <NOM:longueur>valeur (un type optionnel peut suivre la longueur)
        m = re.search(rf"<{nom}:(\d+)(?::[^>]*)?>", enreg, re.I)
        return enreg[m.end():m.end() + int(m.group(1))] if m else ""

    CHAMPS = ("CALL", "QSO_DATE", "TIME_ON", "BAND", "FREQ", "MODE", "RST_SENT", "RST_RCVD",
              "NAME")

    def lire(self):
        """Tous les QSO du fichier, sous forme de dict (champs utiles seulement)."""
        try:
            texte = self.chemin.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return []
        except OSError as e:
            print(f"Journal illisible ({self.chemin}) : {e}")
            return []
        texte = re.split(r"<eoh>", texte, flags=re.I)[-1]    # on saute l'en-tête
        qsos = []
        for enreg in re.split(r"<eor>", texte, flags=re.I):
            q = {c: self._champ(enreg, c).strip().upper() for c in self.CHAMPS}
            if q["CALL"]:
                qsos.append(q)
        return qsos

    def _relire(self):
        for q in self.lire():
            if q["MODE"] == "CW":
                self.contacts.add((q["CALL"], q["BAND"]))

    def doublon(self, call, f_hz):
        return (call.upper(), self.bande(f_hz)) in self.contacts

    def ajouter(self, champs):
        """champs : dict nom ADIF -> valeur (les valeurs vides sont omises)."""
        self.chemin.parent.mkdir(parents=True, exist_ok=True)
        neuf = not self.chemin.exists()
        with open(self.chemin, "a", encoding="utf-8") as f:
            if neuf:
                f.write("Journal Emile-CW\n<ADIF_VER:5>3.1.4 <PROGRAMID:8>Emile-CW <EOH>\n")
            f.write(enregistrement(champs) + "\n")
        self.contacts.add((champs["CALL"].upper(), champs.get("BAND", "").upper()))
