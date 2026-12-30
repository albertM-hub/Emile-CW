#!/usr/bin/env python3
"""Emile-CW, essai en direct : audio TCI -> DeepCW -> texte dans le terminal.

Réception seule : ce programme n'envoie aucune commande d'émission.

  python3 emile_cw_direct.py                 # écoute le TCI (127.0.0.1:50001)
  python3 emile_cw_direct.py --wav f.wav     # rejoue un enregistrement
  python3 emile_cw_direct.py --squelch 0     # squelch coupé

Moteur DeepCW (c) 2026 e04, licence MIT : deepcw_moteur.py, model.onnx.
"""
import argparse
import asyncio
import datetime
import queue
import shutil
import struct
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

from cw_moteur import SR_TCI, Decimateur, DecodeurDirect

ENTETE = 64                    # en-tête TCI : 16 entiers de 32 bits


class Ecran:
    """Texte sûr en clair, lettres encore provisoires en gris."""

    def __init__(self, journal):
        self.ligne, self.tty = "", sys.stdout.isatty()
        self.journal = journal

    def afficher(self, sur, attente=""):
        larg = max(30, shutil.get_terminal_size().columns - 2)
        if self.journal and sur:
            self.journal.write(sur)
            self.journal.flush()
        self.ligne += sur
        while len(self.ligne) > larg - 15:
            coupe = self.ligne.rfind(" ", 1, larg - 15)
            coupe = coupe if coupe > 0 else larg - 15
            self._ecrire(self.ligne[:coupe] + "\n")
            self.ligne = self.ligne[coupe:].lstrip()
        if self.tty:
            self._ecrire(f"{self.ligne}\033[90m{attente[:14]}\033[0m")

    def info(self, texte):
        self._ecrire(texte + "\n")

    def _ecrire(self, s):
        sys.stdout.write(("\r\033[K" if self.tty else "") + s)
        sys.stdout.flush()

    def finir(self):
        self._ecrire(self.ligne + "\n")


class EcouteTCI(threading.Thread):
    """Reçoit l'audio TCI et le dépose dans une file. N'émet jamais."""

    def __init__(self, host, port, rx, file):
        super().__init__(daemon=True)
        self.uri, self.rx, self.file = f"ws://{host}:{port}", rx, file

    def run(self):
        try:
            asyncio.run(self._ecouter())
            self.file.put(("fin", "connexion fermée par AetherSDR"))
        except Exception as e:                         # affiché par le programme principal
            self.file.put(("fin", f"{type(e).__name__} : {e}"))

    async def _ecouter(self):
        import websockets
        async with websockets.connect(self.uri, max_size=None) as ws:
            try:
                async with asyncio.timeout(5):
                    while True:
                        m = await ws.recv()
                        if isinstance(m, str):
                            self.file.put(("texte", m))
                            if "ready" in m.lower():
                                break
            except TimeoutError:
                pass
            for c in ("audio_samplerate:48000;", "audio_stream_sample_type:float32;",
                      "audio_stream_channels:1;", "audio_stream_samples:512;",
                      f"audio_start:{self.rx};"):
                await ws.send(c)
            async for m in ws:
                if isinstance(m, str):
                    self.file.put(("texte", m))
                    continue
                if len(m) < ENTETE:
                    continue
                e = struct.unpack("<16I", m[:ENTETE])
                rx, sr, fmt, typ, canaux = e[0], e[1], e[2], e[6], e[7]
                if typ != 1 or rx != self.rx:          # 1 = audio de réception
                    continue
                if fmt != 3 or sr != SR_TCI:
                    raise ValueError(f"format audio inattendu (format {fmt}, {sr} Hz)")
                x = np.frombuffer(m[ENTETE:], "<f4")
                self.file.put(("audio", x[::2] if canaux == 2 else x))


def suivre_vfo(msg, rx, etat, ecran):
    """Annonce les changements de fréquence du VFO A."""
    for c in msg.split(";"):
        nom, _, args = c.strip().partition(":")
        p = args.split(",")
        if nom.lower() == "vfo" and len(p) >= 3 and p[0] == str(rx) and p[1] == "0":
            if p[2].isdigit() and int(p[2]) != etat.get("vfo"):
                etat["vfo"], etat["quand"] = int(p[2]), time.monotonic()


def lire_wav(chemin):
    with wave.open(str(chemin), "rb") as w:
        if w.getframerate() != SR_TCI or w.getsampwidth() != 2 or w.getnchannels() != 1:
            sys.exit("Le WAV doit être en 48 kHz, 16 bits, mono (format de tci_record.py).")
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768


def main():
    p = argparse.ArgumentParser(description="Emile-CW : essai de décodage CW en direct")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=50001)
    p.add_argument("--rx", type=int, default=0, help="récepteur TCI (0 = RX1)")
    p.add_argument("--squelch", type=float, default=SQUELCH, help="en dB, 0 = coupé (défaut %(default)s)")
    p.add_argument("--wav", type=Path, help="décoder un WAV au lieu du TCI")
    p.add_argument("--journal", type=Path, help="ajouter aussi le texte à ce fichier")
    a = p.parse_args()

    journal = a.journal.open("a", encoding="utf-8") if a.journal else None
    ecran, deci, dec = Ecran(journal), Decimateur(), DecodeurDirect(a.squelch)

    if a.wav:
        x = lire_wav(a.wav)
        for i in range(0, len(x), 512):
            for sur, _ in dec.alimenter(deci.traiter(x[i:i + 512])):
                ecran.afficher(sur)
        for sur, _ in dec.terminer():
            ecran.afficher(sur)
        ecran.finir()
        return

    file = queue.Queue()
    ecran.info(f"Emile-CW : connexion à ws://{a.host}:{a.port} (Ctrl+C pour arrêter)")
    EcouteTCI(a.host, a.port, a.rx, file).start()
    etat, recu, dernier = {}, False, time.monotonic()
    try:
        while True:
            try:
                genre, v = file.get(timeout=1)
            except queue.Empty:
                genre = None
                if time.monotonic() - dernier > 8:
                    ecran.info("[pas d'audio reçu : RX1 est-il actif dans AetherSDR ?]")
                    dernier = time.monotonic()
            if genre == "fin":
                ecran.finir()
                ecran.info(f"[arrêt : {v}]")
                sys.exit(1)
            if genre == "texte":
                suivre_vfo(v, a.rx, etat, ecran)
            if genre == "audio":
                dernier = time.monotonic()
                if not recu:
                    recu = True
                    ecran.info("[audio reçu, décodage en cours]")
                for sur, attente in dec.alimenter(deci.traiter(v)):
                    ecran.afficher(sur, attente)
                    if dec.duree_calcul > 1.0:
                        ecran.info(f"[calcul trop lent : {dec.duree_calcul:.1f} s par seconde]")
            # Nouvelle fréquence stable depuis 1 s : on passe à la ligne
            if "quand" in etat and time.monotonic() - etat["quand"] > 1:
                del etat["quand"]
                h = datetime.datetime.now(datetime.timezone.utc).strftime("%H:%M")
                ecran.finir()
                ecran.ligne = ""
                ecran.info(f"── {etat['vfo'] / 1000:.2f} kHz · {h} UTC ──")
    except KeyboardInterrupt:
        ecran.finir()
        print("Arrêté.")


SQUELCH = 6.0

if __name__ == "__main__":
    main()
