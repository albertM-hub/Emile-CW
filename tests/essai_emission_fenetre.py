"""Émission de bout en bout : vraie fenêtre et vrai client TCI face à un faux AetherSDR.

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
verifie("vitesse lue sur le poste", app.wpm_tx == 22)
app._touche(1)
verifie("refus si non armé", "non armée" in app.alerte and not macros_recues())
app.b_armer.invoke()
tourne(0.3)
capture("armee")
app._changer_vitesse(8)
tourne(0.3)
verifie("vitesse réglée", sdr.wpm == 30)
app._touche(2)
verifie("refus si correspondant vide", "correspondant" in app.alerte)

app._touche(1)
tourne(2, lambda: app.suivi.etat == "emission")
verifie("macro F1 envoyée", macros_recues() == ["cw_macros:0,CQ TEST ON5AM ON5AM TEST"])
coupures = []
t0 = time.monotonic()
capture("emission")
tourne(15, lambda: (coupures.append(app.en_tx), app.suivi.etat == "repos")[1])
verifie("décodage en pause entre les mots", all(coupures[:-1]))
verifie("fin détectée sans alerte", not app.alerte and app.etat == "Émission terminée")
verifie("texte entier émis", sdr.fini == ["CQ TEST ON5AM ON5AM TEST"])
verifie("texte affiché", "CQ TEST ON5AM ON5AM TEST" in app.texte.get("1.0", "end"))

app._changer_jeu("qso")
app.v_dx.set("DL1ABC")
app._touche(3)
tourne(2, lambda: app.suivi.etat == "emission")
verifie("report", "UR RST 5NN 5NN = NAME ALBERT ALBERT = QTH LIEGE LIEGE" in macros_recues()[-1])
tourne(0.5)
capture("report")
app._touche(1)
verifie("deuxième macro refusée", len(macros_recues()) == 2)
t0 = time.monotonic()
racine.focus_force()
racine.event_generate("<Escape>")
tourne(1, lambda: "cw_macros_stop" in sdr.recu)
verifie(f"Échap : STOP reçu en {1000 * (time.monotonic() - t0):.0f} ms",
        "cw_macros_stop" in sdr.recu)
tourne(2, lambda: app.suivi.etat == "repos")
verifie("retour en réception", not app.en_tx and not app.alerte and len(sdr.fini) == 1)

app.cfg["macros"]["qso"][0]["texte"] = "TU {DX} {LOG}"
app._touche(1)
verifie("QSO pas encore noté", not app.journal.lire())
tourne(2, lambda: app.journal.lire())
verifie("QSO noté quand le poste émet", len(app.journal.lire()) == 1)
tourne(15, lambda: app.suivi.etat == "repos")

sdr.freq_tx = 14030000
app.v_libre.set("test")
app._envoyer_libre()
tourne(0.5)
verifie("refus si la tranche TX est ailleurs", "14030.00" in app.alerte)
capture("refus")
sdr.freq_tx, sdr.trx_tx, n = 7020000, 1, sdr.recu.count("cw_macros_stop")
app._emettre("PARIS PARIS PARIS")
tourne(2, lambda: "récepteur 2" in app.alerte)
tourne(0.3)
verifie("arrêt si une autre tranche émet", sdr.recu.count("cw_macros_stop") > n)
sdr.trx_tx = 0
tourne(2)

sdr.muet = True
app._emettre("TEST")
tourne(4, lambda: "n'a pas émis" in app.alerte)
verifie("refus muet signalé", "n'a pas émis" in app.alerte)
sdr.muet = False
tourne(1.5)

sdr.sync, sdr.wpm_cwx = False, 90
app._emettre("PARIS PARIS PARIS PARIS PARIS PARIS")
tourne(15, lambda: "Sync CWX" in app.alerte)
verifie("vitesse CWX non liée signalée", "Sync CWX" in app.alerte)
sdr.wpm_cwx = 30

sdr.sourd = True
app._emettre("PARIS PARIS PARIS PARIS")
tourne(2, lambda: app.suivi.etat == "emission")
app._stop_tx()
tourne(4, lambda: "STOP SANS EFFET" in app.alerte)
verifie("STOP sans effet signalé, émission désarmée",
        "STOP SANS EFFET" in app.alerte and not app.suivi.arme)
capture("stop_sans_effet")
sdr.sourd = False
tourne(12, lambda: app.suivi.etat == "repos")

app.b_armer.invoke()
app._emettre("PARIS PARIS PARIS PARIS")
tourne(2, lambda: app.suivi.etat == "emission")
n = sdr.recu.count("cw_macros_stop")
app._quitter()
time.sleep(0.5)
verifie("fermeture pendant l'émission : STOP avant la déconnexion",
        sdr.recu.count("cw_macros_stop") == n + 1
        and sdr.recu.index("audio_stop:0") > len(sdr.recu) - 3)
print("échecs :", verifie.echecs)
sys.exit(bool(verifie.echecs))
