"""Mots collés et indicatifs : tout ce qui touche au texte décodé.

Copyright (C) 2026 Albert Müller, ON5AM, licence GNU GPL version 3.
"""
import re
from collections import Counter
from functools import lru_cache

# Indicatif plausible : EA7HCD, F5LLY, LZ26YOTA, 4S7NA, EA8/ON5AM, ON5AM/P
RE_INDICATIF = re.compile(
    r"(?:[A-Z0-9]{1,4}/)?"
    r"(?:[A-Z]{1,2}|[A-Z]\d|\d[A-Z]{1,2})\d{1,4}[A-Z]{1,4}"
    r"(?:/(?:\d|[A-Z]{1,4}))?")

# Abréviations courantes, seules admises pour découper un mot collé
MOTS = set("""
CQ DE DX TEST QRZ QRZ? TU TNX TKS TNK FER CALL UR RST RPT RPRT 5NN 599 579 559 589 569 549 539
NAME OP QTH WX RIG ANT PWR WATT DIPOLE VERT YAGI TEMP SUNNY RAIN CLOUDY QSO QSL QRM QRN QSB
QRP QRT QSY QRL QRL? QRU LOTW EQSL BURO VIA 73 88 72 GL HNY MERRY XMAS HPY GB GM GA GE GD GN
DR OM YL MNI INFO SOLID CPY COPY ES HW HW? BK AR KN SK PSE AGN AGN? CFM RR FB HPE CUAGN CU
BEST ALL IS MY HR HERE NICE VY GUD SRI NW NOW AND THE FOR UP TEST? EE
""".split())
FIN_SEULEMENT = {"K", "R"}


def est_indicatif(mot):
    return bool(RE_INDICATIF.fullmatch(mot)) and 3 <= len(mot) <= 14


def separer_mot(mot):
    """« TNXFERQSO » -> [TNX, FER, QSO] ; le mot reste entier au moindre doute."""
    if len(mot) < 4 or len(mot) > 60 or mot in MOTS or est_indicatif(mot):
        return [mot]

    moitie = mot[:len(mot) // 2]
    if mot == moitie * 2 and est_indicatif(moitie):    # HA4ZSHA4ZS
        return [moitie, moitie]

    @lru_cache(maxsize=None)
    def decouper(i):
        """(coût, nombre de solutions à ce coût, morceaux) à partir de la position i."""
        if i == len(mot):
            return 0, 1, ()
        mieux = (10 ** 6, 0, ())
        for j in range(i + 1, min(len(mot), i + 14) + 1):
            m = mot[i:j]
            if m in MOTS:
                prix = 2
            elif m in FIN_SEULEMENT and j == len(mot) and i > 0:
                prix = 2
            elif est_indicatif(m):
                prix = 5
            else:
                continue
            c, n, suite = decouper(j)
            if not n:
                continue
            if c + prix < mieux[0]:
                mieux = (c + prix, n, (m,) + suite)
            elif c + prix == mieux[0]:
                mieux = (mieux[0], mieux[1] + n, mieux[2])
        return mieux

    _, n, morceaux = decouper(0)
    # Des indicatifs accolés sans aucun mot connu : trop incertain, on n'y touche pas
    if n != 1 or not any(m in MOTS for m in morceaux):
        return [mot]
    return list(morceaux)


def proches(a, b):
    """Vrai si a et b diffèrent d'une seule lettre (changée, ajoutée ou perdue)."""
    if a == b:
        return True
    if len(a) > len(b):
        a, b = b, a
    if len(b) - len(a) > 1:
        return False
    i = next((k for k in range(len(a)) if a[k] != b[k]), len(a))
    return a[i:] == b[i + 1:] or (len(a) == len(b) and a[i + 1:] == b[i + 1:])


RE_DEBUT = re.compile(r"((?:[A-Z]{1,2}|[A-Z]\d|\d[A-Z]{1,2})\d{1,4})([A-Z]+)")
RE_FINALE = re.compile(r"(?:ARK?|KN|K)$")


class Recolleur:
    """Recolle un indicatif haché après DE : « DE9 A1 CB MK » -> 9A1CBM.

    Certains opérateurs laissent de grands blancs entre leurs lettres. Le K, KN ou AR K
    final est retiré ; un vrai K en fin d'indicatif haché est donc perdu, d'où la
    prudence du Registre avec ces lectures.
    """

    def __init__(self):
        self.morceaux = None                   # None : aucun DE en attente

    def ajouter(self, mot):
        """Reçoit un mot décodé ; rend la liste des indicatifs recollés à cet instant."""
        res = []
        if self.morceaux is not None and (
                mot in MOTS or mot in FIN_SEULEMENT or mot.startswith("CQ")):
            res += self.finir()
        i = mot.rfind("DE")
        if i >= 0:
            res += self.finir()
            mot, self.morceaux = mot[i + 2:], []
        if self.morceaux is None or not mot:
            return res
        self.morceaux.append(mot)
        if est_indicatif(mot):                 # arrivé entier : déjà compté ailleurs
            self.morceaux = None
        elif sum(map(len, self.morceaux)) >= 14 or len(self.morceaux) >= 7:
            res += self.finir()
        return res

    def finir(self):
        m, self.morceaux = self.morceaux, None
        t = RE_DEBUT.match("".join(m or []))
        if not t:
            return []
        call = t[1] + RE_FINALE.sub("", t[2])
        return [call] if est_indicatif(call) else []


class Registre:
    """Indicatifs lus sur la fréquence en cours, avec leur degré de confiance.

    sûr      : lu au moins deux fois à l'identique
    probable : plusieurs lectures proches, mais aucune confirmée
    douteux  : lu une seule fois

    Un indicatif recollé n'apparaît qu'après deux recollages identiques, et jamais
    mieux que « probable ».
    """

    def __init__(self):
        self.vider()

    def vider(self):
        self.lus, self.recolles, self.ordre = Counter(), Counter(), {}

    def ajouter(self, call):
        self.lus[call] += 1
        self.ordre[call] = max(self.ordre.values(), default=0) + 1

    def ajouter_recolle(self, call):
        self.recolles[call] += 1
        self.ordre[call] = max(self.ordre.values(), default=0) + 1

    def liste(self):
        """[(indicatif, état, lectures, variantes)], le plus récent d'abord."""
        # Les plus lus d'abord. À égalité, le plus long : une lettre perdue (le E de
        # EA8QP, un seul point) est plus courante qu'une lettre en trop. Puis le plus récent.
        tri = sorted(self.lus, key=lambda c: (-self.lus[c], -len(c), -self.ordre[c]))
        groupes = []
        for c in tri:
            chef = None
            if self.lus[c] < 2:        # deux lectures : une station à part entière
                chef = next((g for g in groupes if proches(g[0], c)), None)
            if chef:
                chef.append(c)
            else:
                groupes.append([c])
        res = []
        for g in groupes:
            etat = ("sûr" if self.lus[g[0]] >= 2 else "probable" if len(g) > 1 else "douteux")
            res.append((max(self.ordre[c] for c in g), (g[0], etat, self.lus[g[0]], g[1:])))
        vus = []
        for c, n in self.recolles.most_common():
            if n < 2 or any(proches(c, v) for v in vus):
                continue
            vus.append(c)
            i = next((i for i, (_, x) in enumerate(res) if x[0] == c or proches(x[0], c)), None)
            if i is None:
                res.append((self.ordre[c], (c, "probable", n, [])))
            elif res[i][1][1] != "sûr":        # l'emporte sur des lectures isolées
                autres = [v for v in [res[i][1][0]] + res[i][1][3] if v != c]
                res[i] = (max(res[i][0], self.ordre[c]), (c, "probable", n, autres))
        return [r for _, r in sorted(res, key=lambda x: -x[0])]
