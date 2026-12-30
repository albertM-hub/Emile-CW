"""Réglages, fenêtre des macros, journal et pays, dans la vraie fenêtre, sans poste ni réseau.

    xvfb-run -a python tests/essai_reglages.py
"""
import argparse
import json
import os
import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
CONFIG = tempfile.mkdtemp()
os.environ["XDG_CONFIG_HOME"] = CONFIG
import cw_emission  # noqa: E402
import emile_cw as E  # noqa: E402
from cw_journal import CTY, Journal  # noqa: E402

CTY_ESSAI = """England: 14: 27: EU: 52.77: 1.47: 0.0: G:
    G,M;
Scotland: 14: 27: EU: 56.82: 4.18: 0.0: GM:
    GM,MM;
European Russia: 16: 29: EU: 53.65: -41.37: -4.0: UA:
    R,UA;
Belgium: 14: 27: EU: 50.70: -4.85: -1.0: ON:
    ON;
"""


def ecrire_config(**plus):
    E.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    E.CONFIG.write_text(json.dumps({"indicatif": "ON5AM", "logbook": "",
                                    "journal": CONFIG + "/essai.adi", **plus}))


class PaysEtBandes(unittest.TestCase):
    def setUp(self):
        chemin = Path(CONFIG, "cty_essai.dat")
        chemin.write_text(CTY_ESSAI)
        self.cty = CTY(chemin)

    def pays(self, call):
        info = self.cty.chercher(call)
        return info and info["pays"]

    def test_prefixe_devant_l_indicatif(self):
        self.assertEqual(self.pays("M/ON5AM"), "England")
        self.assertEqual(self.pays("M/ON5AM/P"), "England")
        self.assertEqual(self.pays("R/ON5AM"), "European Russia")
        self.assertEqual(self.pays("MM/ON5AM"), "Scotland")

    def test_suffixes_neutres(self):
        for call in ("ON5AM", "ON5AM/M", "ON5AM/P", "ON5AM/QRP"):
            self.assertEqual(self.pays(call), "Belgium")
        self.assertIsNone(self.pays("ON5AM/MM"))
        self.assertIsNone(self.pays("/"))

    def test_bandes_vhf_uhf(self):
        for hz, nom in ((70_100_000, "4M"), (144_050_000, "2M"), (432_050_000, "70CM"),
                        (1_296_050_000, "23CM"), (7_020_000, "40M"), (100_000_000, "")):
            self.assertEqual(Journal.bande(hz), nom)


class Configuration(unittest.TestCase):
    def test_tonalite_ramenee_dans_la_plage(self):
        for lue, voulue in ((300, 400), (1300, 1200), (650, 650), ("abc", 600), (None, 600)):
            ecrire_config(tonalite=lue)
            self.assertEqual(E.charger_config()["tonalite"], voulue)

    def test_echange_par_defaut(self):
        ecrire_config()
        self.assertEqual(E.charger_config()["echange"], "5NN")


class Fenetre(unittest.TestCase):
    def setUp(self):
        Path(CONFIG, "essai.adi").unlink(missing_ok=True)
        ecrire_config()
        self.r = tk.Tk()
        self.app = E.Application(self.r, argparse.Namespace(host="127.0.0.1", port=1, rx=0,
                                                            journal_texte=None))
        self.app.vfo = 7020000
        self.r.update()

    def tearDown(self):
        self.app._quitter()

    def appels(self):
        return [q["CALL"] for q in self.app.journal.lire()]

    def test_ctrl_l_avec_verr_maj(self):
        for touche, etat in (("l", 4), ("L", 4 | 2)):
            self.app.v_dx.set("DL1ABC")
            self.app.e_dx.focus_force()
            self.r.update()
            self.app.e_dx.event_generate(f"<KeyPress-{touche}>", state=etat)
            self.r.update()
        self.assertEqual(self.appels(), ["DL1ABC", "DL1ABC"])

    def test_indicatif_douteux_a_confirmer(self):
        self.app.v_dx.set("BONJOUR")
        self.app._loguer()
        self.assertEqual(self.appels(), [])
        self.assertIn("BONJOUR", self.app.alerte)
        self.app._loguer()
        self.assertEqual(self.appels(), ["BONJOUR"])
        self.assertEqual(self.app.alerte, "")

    def test_autre_indicatif_douteux_redemande(self):
        for call in ("BONJOUR", "BONSOIR"):
            self.app.v_dx.set(call)
            self.app._loguer()
        self.assertEqual(self.appels(), [])

    # --- fenêtre des macros
    def test_macros_repercutees(self):
        self.app._regler_macros()
        nom, texte = self.app.saisies_macros["contest"][0]
        nom.set("Appel")
        texte.set("CQ {MOI} TEST")
        self.app.saisies_macros["qso"][1][1].set("QRZ? {MOI}")
        self.app._enregistrer_macros()
        self.assertEqual(self.app.noms_macros[0].cget("text"), "Appel")
        self.assertIn("CQ ON5AM TEST", self.app._apercu(0))
        self.assertFalse(self.app.fen_macros.winfo_exists())
        relu = E.charger_config()["macros"]
        self.assertEqual(relu["contest"][0]["texte"], "CQ {MOI} TEST")
        self.assertEqual(relu["qso"][1]["texte"], "QRZ? {MOI}")

    def test_macro_fautive_rien_n_est_change(self):
        self.app._regler_macros()
        self.app.saisies_macros["contest"][0][1].set("CQ CQ")
        self.app.saisies_macros["qso"][2][1].set("UR {RTS}")
        self.app._enregistrer_macros()
        self.assertTrue(self.app.fen_macros.winfo_exists())
        self.assertIn("QSO F3", self.app.err_macros.cget("text"))
        self.assertEqual(self.app.cfg["macros"], cw_emission.MACROS_DEFAUT)

    def test_textes_d_origine(self):
        self.app.cfg["macros"]["contest"][0]["texte"] = "VVV"
        self.app._regler_macros()
        self.app._macros_origine()
        self.assertEqual(self.app.cfg["macros"]["contest"][0]["texte"], "VVV")
        self.app._enregistrer_macros()
        self.assertEqual(self.app.cfg["macros"], cw_emission.MACROS_DEFAUT)

    def test_une_seule_fenetre(self):
        self.app._regler_macros()
        f = self.app.fen_macros
        self.app._regler_macros()
        self.assertIs(self.app.fen_macros, f)


if __name__ == "__main__":
    unittest.main()
