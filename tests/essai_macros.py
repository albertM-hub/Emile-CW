"""Toutes les macros des deux jeux : vraie fenêtre et vrai client TCI face à un faux AetherSDR.

Le faux serveur suit ce qu'on a lu dans le code d'AetherSDR : refus muets, texte à la
vitesse CWX, trx qui retombe entre les mots, texte coupé à la déconnexion. Aucun poste.
"""
import argparse
import asyncio
import os
import struct
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
CONFIG = tempfile.mkdtemp()
os.environ["XDG_CONFIG_HOME"] = CONFIG
import cw_emission  # noqa: E402
import emile_cw as E  # noqa: E402


class FauxSDR(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.recu, self.wpm, self.wpm_cwx, self.sync = [], 22, 22, True
        self.freq_tx, self.trx_tx, self.muet, self.sourd = 7020000, 0, False, False
        self.port, self.pret, self.tache, self.fini = 0, threading.Event(), None, []

    def run(self):
        asyncio.run(self._servir())

    async def _servir(self):
        async with websockets.serve(self._client, "127.0.0.1", 0) as s:
            self.port = s.sockets[0].getsockname()[1]
            self.pret.set()
            await asyncio.Future()

    async def _audio(self, ws):
        trame = struct.pack("<16I", 0, 48000, 3, 0, 0, 512, 1, 1, *[0] * 8) + bytes(2048)
        while True:
            await ws.send(trame)
            await asyncio.sleep(0.0107)

    async def _manipuler(self, ws, texte):
        try:
            for mot in texte.split():
                await ws.send(f"trx:{self.trx_tx},true;")
                await asyncio.sleep(cw_emission.duree(mot, self.wpm_cwx) * 0.9)
                await ws.send(f"trx:{self.trx_tx},false;")
                await asyncio.sleep(cw_emission.duree(mot, self.wpm_cwx) * 0.1)
            self.fini.append(texte)
        except websockets.ConnectionClosed:
            pass
        except asyncio.CancelledError:
            await ws.send(f"trx:{self.trx_tx},false;")

    async def _client(self, ws):
        await ws.send("protocol:ExpertSDR3,2.1;vfo:0,0,7020000;modulation:0,cw;trx:0,false;ready;")
        audio = asyncio.create_task(self._audio(ws))
        try:
            async for m in ws:
                for c in filter(None, m.split(";")):
                    self.recu.append(c)
                    if c == "tx_frequency":
                        await ws.send(f"tx_frequency:{self.freq_tx};")
                    elif c == "cw_macros_speed":
                        await ws.send(f"cw_macros_speed:{self.wpm};")
                    elif c.startswith("cw_macros_speed:"):
                        self.wpm = int(c.split(":")[1])
                        self.wpm_cwx = self.wpm if self.sync else self.wpm_cwx
                    elif c.startswith("cw_macros:") and not self.muet:
                        self.tache = asyncio.create_task(
                            self._manipuler(ws, c.split(":")[1].split(",", 1)[1]))
                    elif c == "cw_macros_stop" and self.tache and not self.sourd:
                        self.tache.cancel()
        finally:
            audio.cancel()
            if self.tache:
                self.tache.cancel()


sdr = FauxSDR()
sdr.start()
sdr.pret.wait()
os.makedirs(CONFIG + "/emile-cw")
Path(CONFIG, "emile-cw/config.json").write_text(
    '{"logbook": "", "indicatif": "ON5AM", "nom": "ALBERT", "qth": "LIEGE", "journal": "%s/essai.adi"}' % CONFIG)
racine = tk.Tk()
racine.geometry("1000x820")
app = E.Application(racine, argparse.Namespace(host="127.0.0.1", port=sdr.port, rx=0,
                                               journal_texte=None))


def tourne(s=0.0, jusqua=None):
    fin = time.monotonic() + s
    while time.monotonic() < fin:
        racine.update()
        if jusqua and jusqua():
            return True
        time.sleep(0.005)
    return jusqua is None


def verifie(nom, ok):
    print("ok   " if ok else "ÉCHEC", nom, flush=True)
    if not ok:
        print("   ", app.alerte, "|", app.etat, "|", sdr.recu[-5:])
        verifie.echecs += 1


verifie.echecs = 0


def capture(nom):
    if len(sys.argv) > 1:
        racine.update()
        os.system(f"import -window root {sys.argv[1]}/{nom}.png")


def macros_recues():
    return [c for c in sdr.recu if c.startswith("cw_macros:")]


tourne(3, lambda: app.wpm_tx and app.vfo and app.mode)
app.b_armer.invoke()
sdr.wpm_cwx = sdr.wpm = app.wpm_tx = 100
for dx in ("", "DL1ABC"):
    for jeu in ("qso", "contest"):
        app._changer_jeu(jeu)
        for i, m in enumerate(app._macros()):
            app.v_dx.set(dx)
            if m["texte"] == "{LOG}":
                continue
            n = len(macros_recues())
            racine.focus_force()
            racine.event_generate(f"<F{i + 1}>")
            tourne(0.3)
            parti = len(macros_recues()) > n
            verifie(f"{jeu} F{i + 1} {m['nom']}, correspondant {dx or 'vide'} : "
                    + ("émise" if parti else app.alerte), parti == (bool(dx) or "{DX}" not in m["texte"]))
            if i == 2 and not dx:
                capture("sans_dx_" + jeu)
            app._stop_tx()
            tourne(1.3, lambda: app.suivi.etat == "repos")
app._quitter()
print("échecs :", verifie.echecs)
sys.exit(bool(verifie.echecs))
