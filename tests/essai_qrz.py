"""Fiche QRZ : service face à un faux serveur QRZ local, puis dans la vraie fenêtre.

    xvfb-run -a python tests/essai_qrz.py
"""
import argparse
import json
import os
import queue
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
CONFIG = tempfile.mkdtemp()
os.environ["XDG_CONFIG_HOME"] = CONFIG
import cw_qrz as Q  # noqa: E402
import emile_cw as E  # noqa: E402

FICHES = {
    "ON5AM": dict(fname="Albert", addr2="Ans", grid="JO20SP", lat="50.65", lon="5.52"),
    "HA4ZS": dict(fname="Tibor", name="Nagy", addr2="Székesfehérvár", grid="JN97FE", lat="47.19",
                  lon="18.41", lotw="1", eqsl="1", mqsl="0"),
    "W1AW": dict(name="ARRL HQ", addr2="Newington", state="CT", lat="38.0", lon="-97.0",
                 geoloc="dxcc"),
}


class FauxQRZ(BaseHTTPRequestHandler):
    recues, cle, refuse, attente = [], "K1", False, 0.0

    def do_GET(self):
        FauxQRZ.recues.append({"GET": self.path})
        self.send_error(405)

    def do_POST(self):
        p = {k: v[0] for k, v in parse_qs(
            self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        FauxQRZ.recues.append(p)
        time.sleep(FauxQRZ.attente)
        fiche = ""
        if "username" in p:
            ok = not FauxQRZ.refuse and p["password"] == "a&b c"
            session = f"<Key>{self.cle}</Key>" if ok else "<Error>Username/password incorrect </Error>"
        elif p.get("s") != self.cle:
            session = "<Error>Session Timeout</Error>"
        elif p["callsign"] in FICHES:
            session = f"<Key>{self.cle}</Key>"
            fiche = "<Callsign><call>%s</call>%s</Callsign>" % (p["callsign"], "".join(
                f"<{k}>{v}</{k}>" for k, v in FICHES[p["callsign"]].items()))
        else:
            session = f"<Key>{self.cle}</Key><Error>Not found: {p['callsign']}</Error>"
        corps = ('<?xml version="1.0" encoding="utf-8" ?><QRZDatabase version="1.34" '
                 f'xmlns="http://xmldata.qrz.com">{fiche}<Session>{session}</Session>'
                 '</QRZDatabase>').encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(corps)

    def log_message(self, *_):
        pass


serveur = HTTPServer(("127.0.0.1", 0), FauxQRZ)
threading.Thread(target=serveur.serve_forever, daemon=True).start()
Q.URL = f"http://127.0.0.1:{serveur.server_port}/"
IDENT = Path(CONFIG, "config.ini")


def raz():
    FauxQRZ.recues, FauxQRZ.cle, FauxQRZ.refuse, FauxQRZ.attente = [], "K1", False, 0.0
    IDENT.write_text("[API]\nQRZ_User = ON5AM\nQRZ_Pass = a&b c\n")


def cherches():
    return [p["callsign"] for p in FauxQRZ.recues if "callsign" in p]


class Service(unittest.TestCase):
    def setUp(self):
        raz()
        self.s = Q.ServiceQRZ(queue.Queue())

    def fiche(self, call):
        return self.s.chercher(call, "ON5AM", str(IDENT))

    def test_fiche_complete(self):
        f = self.fiche("HA4ZS")
        self.assertEqual((f["prenom"], f["ville"], f["locator"]),
                         ("Tibor", "Székesfehérvár", "JN97FE"))
        self.assertAlmostEqual(f["km"], 1015, delta=25)
        self.assertAlmostEqual(f["cap"], 108, delta=4)
        self.assertEqual(Q.lignes(f), f"Tibor · Székesfehérvár\nJN97FE · {f['km']} km · "
                                      f"{f['cap']}°\nLoTW · eQSL")

    def test_mot_de_passe_jamais_dans_l_adresse(self):
        self.fiche("HA4ZS")
        self.assertFalse([p for p in FauxQRZ.recues if "GET" in p])

    def test_une_seule_demande_par_indicatif(self):
        self.fiche("HA4ZS")
        self.fiche("HA4ZS")
        self.fiche("ZZ9ZZZ")
        self.fiche("ZZ9ZZZ")
        self.assertEqual(sorted(cherches()), ["HA4ZS", "ON5AM", "ZZ9ZZZ"])

    def test_inconnu(self):
        self.assertIsNone(self.fiche("ZZ9ZZZ"))

    def test_session_expiree(self):
        self.fiche("HA4ZS")
        FauxQRZ.cle = "K2"
        self.assertEqual(self.fiche("W1AW")["ville"], "Newington, CT")

    def test_position_vague_ignoree(self):
        self.assertIsNone(self.fiche("W1AW")["km"])

    def test_station_en_deplacement(self):
        for call in ("HA4ZS/P", "M/HA4ZS", "M/HA4ZS/P", "HA4ZS/MM"):
            f = self.fiche(call)
            self.assertEqual((f["prenom"], f["ailleurs"]), ("Tibor", True))
            self.assertNotIn("km", Q.lignes(f))

    def test_identifiants_refuses_une_seule_fois(self):
        FauxQRZ.refuse = True
        for _ in range(3):
            with self.assertRaisesRegex(Q.ErreurQRZ, "refus"):
                self.fiche("HA4ZS")
        self.assertEqual(len(FauxQRZ.recues), 1)

    def test_fichier_absent_ou_vide(self):
        for texte in (None, "", "[API]\nQRZ_User =\n", "pas un ini"):
            IDENT.unlink(missing_ok=True)
            if texte is not None:
                IDENT.write_text(texte)
            with self.assertRaises(Q.ErreurQRZ):
                self.fiche("HA4ZS")
        self.assertEqual(FauxQRZ.recues, [])


class Fenetre(unittest.TestCase):
    def ouvrir(self, **plus):
        raz()
        Path(CONFIG, "essai.adi").unlink(missing_ok=True)
        E.CONFIG.parent.mkdir(parents=True, exist_ok=True)
        E.CONFIG.write_text(json.dumps({"indicatif": "ON5AM", "logbook": "", "qrz": str(IDENT),
                                        "journal": CONFIG + "/essai.adi", **plus}))
        self.r = tk.Tk()
        self.a = E.Application(self.r, argparse.Namespace(host="127.0.0.1", port=1, rx=0,
                                                          journal_texte=None))
        self.a.vfo = 7020000

    def tearDown(self):
        self.a._quitter()

    def tourne(self, s, jusqua=lambda: False):
        fin = time.monotonic() + s
        while time.monotonic() < fin and not jusqua():
            self.r.update()
            time.sleep(0.005)

    def test_fiche_affichee_et_enregistree(self):
        self.ouvrir()
        for n in range(1, 6):                           # frappe lettre par lettre
            self.a.v_dx.set("HA4ZS"[:n])
            self.tourne(0.05)
        self.tourne(4, lambda: self.a.fiche)
        self.assertEqual(self.a.v_nom.get(), "Tibor")
        self.assertIn("JN97FE", self.a.l_qrz.cget("text"))
        self.assertEqual(set(cherches()), {"HA4ZS", "ON5AM"})
        self.a._loguer()
        adif = Path(CONFIG, "essai.adi").read_text()
        for champ in ("<NAME:5>Tibor", "<GRIDSQUARE:6>JN97FE", "<QTH:14>Szekesfehervar"):
            self.assertIn(champ, adif)
        self.assertEqual(self.a.l_qrz.cget("text"), "")

    def test_prenom_tape_garde(self):
        self.ouvrir()
        self.a.v_dx.set("HA4ZS")
        self.a.v_nom.set("Tibi")
        self.tourne(4, lambda: self.a.fiche)
        self.assertEqual(self.a.v_nom.get(), "Tibi")

    def test_autre_indicatif_efface_la_fiche(self):
        self.ouvrir()
        self.a.v_dx.set("HA4ZS")
        self.tourne(4, lambda: self.a.fiche)
        self.a.v_dx.set("ZZ9ZZZ")
        self.assertEqual((self.a.v_nom.get(), self.a.l_qrz.cget("text")), ("", ""))
        self.tourne(4, lambda: self.a.l_qrz.cget("text"))
        self.assertIn("pas de fiche", self.a.l_qrz.cget("text"))

    def test_reponse_tardive_ignoree(self):
        self.ouvrir()
        FauxQRZ.attente = 0.3
        self.a.v_dx.set("HA4ZS")
        self.tourne(1.0)
        self.a.v_dx.set("")
        self.tourne(1.2)
        self.assertEqual((self.a.v_nom.get(), self.a.l_qrz.cget("text")), ("", ""))

    def test_en_deplacement_pas_de_locator_dans_l_adif(self):
        self.ouvrir()
        self.a.v_dx.set("HA4ZS/P")
        self.tourne(4, lambda: self.a.fiche)
        self.a._loguer()
        adif = Path(CONFIG, "essai.adi").read_text()
        self.assertIn("<NAME:5>Tibor", adif)
        self.assertNotIn("GRIDSQUARE", adif)
        self.assertNotIn("QTH", adif)

    def test_sans_reglage_aucune_demande(self):
        self.ouvrir(qrz="")
        self.a.v_dx.set("HA4ZS")
        self.tourne(1.3)
        self.assertEqual(FauxQRZ.recues, [])


if __name__ == "__main__":
    unittest.main()
