"""Traitement du signal d'Emile-CW : décimation, filtre, squelch, vitesse, décodage.

Moteur DeepCW (c) 2026 e04, licence MIT : deepcw_moteur.py, model.onnx.
Copyright (C) 2026 Albert Müller, ON5AM, licence GNU GPL version 3.
"""
import time
from pathlib import Path

import numpy as np

import deepcw_moteur as dc

ICI = Path(__file__).resolve().parent
SR_TCI = 48000
SR = 3200                      # fréquence attendue par le modèle
DECIM = SR_TCI // SR           # 15
PAS = SR                       # on décode toutes les secondes


class Decimateur:
    """48 kHz -> 3,2 kHz, avec passe-bas continu d'un bloc à l'autre."""

    def __init__(self, n=241, coupure=1400.0):
        t = np.arange(n) - (n - 1) / 2
        h = np.sinc(2 * coupure / SR_TCI * t) * np.blackman(n)
        self.h = h / h.sum()
        self.reste = np.zeros(n - 1)

    def traiter(self, x):
        n = len(self.h)
        x = np.concatenate([self.reste, x])
        nb = max(0, (len(x) - n) // DECIM + 1)
        if nb == 0:
            self.reste = x
            return np.zeros(0, np.float32)
        vues = np.lib.stride_tricks.sliding_window_view(x, n)[::DECIM][:nb]
        self.reste = x[nb * DECIM:]
        return (vues @ self.h).astype(np.float32)


def relief(x, bas_hz=400.0, haut_hz=1200.0):
    """(dB, Hz) : de combien la raie la plus forte dépasse ses voisines.

    La raie est cherchée entre bas_hz et haut_hz.

    Une raie CW sort nettement de son voisinage ; le bruit, même filtré par
    le poste, reste à peu près plat. Le niveau audio n'intervient pas.
    """
    if len(x) < 256 or not np.any(x):
        return 0.0, 0.0
    f = np.lib.stride_tricks.sliding_window_view(x, 256)[::48] * np.hanning(256)
    p = np.mean(np.abs(np.fft.rfft(f)) ** 2, axis=0) + 1e-15
    k0 = max(13, round(bas_hz * 256 / SR))
    k1 = min(len(p) - 13, round(haut_hz * 256 / SR))
    k = k0 + int(np.argmax(p[k0:k1 + 1]))
    # Bruit de chaque côté : 2e plus faible valeur, pour ignorer une station voisine
    # (pile-up). Le côté le plus fort est retenu, car l'autre peut être hors du filtre du poste.
    voisin = max(np.partition(c, 1)[1] for c in (p[k - 12:k - 5], p[k + 6:k + 13]))
    return float(10 * np.log10(p[k] / voisin)), k * SR / 256


class Assembleur(dc.PosteriorStitcher):
    """Assembleur DeepCW auquel on ajoute un squelch, seconde par seconde."""

    def __init__(self, meta, squelch):
        super().__init__(meta)
        self.squelch = squelch
        self.reliefs = []                              # une mesure par seconde

    def _read_scores(self, debut, fin):
        scores = super()._read_scores(debut, fin)
        if self.squelch > 0 and self.reliefs:
            sec = (np.arange(debut, fin) * self.hop_length // SR).clip(0, len(self.reliefs) - 1)
            r = np.array(self.reliefs[max(0, sec[0] - 1):sec[-1] + 2])
            # Une seconde ouverte ouvre aussi ses voisines (début et fin de mots)
            ouvert = np.convolve(r >= self.squelch, [1, 1, 1], "same") > 0
            ferme = ~ouvert[sec - max(0, sec[0] - 1)]
            scores[ferme] = dc.UNCOVERED_LOG_PROB
            scores[ferme, self.blank_index] = 0.0
        return scores


class FiltreBande:
    """Passe-bande étroit et continu, à 3,2 kHz, centré sur le signal choisi."""

    def __init__(self, centre, largeur, n=257):
        t = np.arange(n) - (n - 1) / 2
        h = np.sinc(largeur / SR * t) * np.blackman(n)
        self.h = 2 * h / h.sum() * np.cos(2 * np.pi * centre / SR * t)
        self.reste = np.zeros(n - 1)

    def traiter(self, x):
        if not len(x):
            return x
        x = np.concatenate([self.reste, x])
        self.reste = x[-(len(self.h) - 1):]
        return np.convolve(x, self.h, "valid").astype(np.float32)


def estimer_wpm(x, f0):
    """Vitesse (WPM) d'après la durée des points et des traits, ou None."""
    if len(x) < 2 * SR:
        return None
    n = np.arange(len(x))
    z = x * np.exp(-2j * np.pi * f0 * n / SR)
    h = np.hanning(49)                                 # environ 15 ms, soit 65 Hz
    env = np.abs(np.convolve(z, h / h.sum(), "same"))
    haut = np.percentile(env, 92)
    marques = env > max(haut / 2, 3 * np.percentile(env, 10))
    bords = np.flatnonzero(np.diff(np.r_[0, marques.astype(int), 0]))
    if len(bords) < 16:
        return None
    on = (bords[1::2] - bords[::2]) / SR
    # Première et dernière marques peut-être tronquées ; < 15 ms = parasite
    on = on[1:-1]
    on = on[(on > 0.015) & (on < 0.6)]
    if len(on) < 6:
        return None
    # Deux groupes (points, traits), séparés en échelle logarithmique
    c1, c2 = np.percentile(on, 15), np.percentile(on, 90)
    for _ in range(20):
        points = on < np.sqrt(c1 * c2)
        if points.all() or not points.any():
            return None
        c1, c2 = np.median(on[points]), np.median(on[~points])
    if not 2.0 < c2 / c1 < 4.5:                        # un trait vaut environ 3 points
        return None
    wpm = 1.2 / ((c1 + c2) / 4)
    return float(wpm) if 5 <= wpm <= 60 else None


class DecodeurDirect:
    """Décodage continu : ne garde en mémoire que l'audio encore utile."""

    def __init__(self, squelch):
        self.meta = dc.load_metadata(ICI / "model.onnx.json")
        opts = dc.ort.SessionOptions()
        opts.intra_op_num_threads = 2                  # laisse du CPU à AetherSDR
        self.session = dc.ort.InferenceSession(str(ICI / "model.onnx"), opts,
                                               providers=["CPUExecutionProvider"])
        self.squelch = squelch
        self.raz()

    def raz(self):
        """Oublie tout l'audio et le texte en cours (le modèle reste chargé)."""
        self.asm = Assembleur(self.meta, self.squelch)
        self.audio = np.zeros(0, np.float32)
        self.base = 0                                  # n° du premier échantillon gardé
        self.prochain = 2 * PAS
        self.duree_calcul = 0.0
        self.mesures = None

    def alimenter(self, x, reliefs=None):
        """Ajoute de l'audio ; produit (texte sûr, texte provisoire) par seconde.

        reliefs : mesures faites avant le filtre étroit, une par seconde. Sans
        elles, le relief est mesuré sur l'audio reçu ici.
        """
        self.asm.squelch = self.squelch
        self.mesures = reliefs
        self.audio = np.concatenate([self.audio, x])
        while self.base + len(self.audio) >= self.prochain:
            yield self._decoder(self.prochain, False)
            self.prochain += PAS

    def terminer(self):
        fin = self.base + len(self.audio)
        debut = self.asm.window_start_frame(fin) * self.asm.hop_length
        if fin - debut >= 256:
            yield self._decoder(fin, True)

    def _decoder(self, fin, final):
        t0 = time.perf_counter()
        a = self.asm
        while (len(a.reliefs) + 1) * SR <= fin:
            i = len(a.reliefs) * SR - self.base
            n = len(a.reliefs)
            if self.mesures is not None and n < len(self.mesures):
                a.reliefs.append(self.mesures[n])
            else:
                a.reliefs.append(relief(self.audio[i:i + SR])[0])
        trame = a.window_start_frame(fin)
        seg = self.audio[trame * a.hop_length - self.base:fin - self.base]
        entree = dc.audio_to_spectrogram(seg, self.meta)
        sortie = self.session.run([self.meta["onnx_output_name"]],
                                  {self.meta["onnx_input_name"]: entree})[0][0]
        a.add_window(trame, sortie, final)
        sur, attente = a.take(final)
        garde = a.context_start_frame * a.hop_length
        # une seconde de marge : la mesure du relief part d'une seconde entière
        garde = max(self.base, min(garde, len(a.reliefs) * SR))
        self.audio, self.base = self.audio[garde - self.base:], garde
        self.duree_calcul = time.perf_counter() - t0
        fmt = lambda t: (" " if t.prepend_space else "") + t.text if t and t.text else ""
        return fmt(sur), fmt(attente)
