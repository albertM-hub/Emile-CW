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

    def test_croix_efface_l_indicatif(self):
        a = self.app
        a.v_dx.set("DL1ABC")
        a.v_nom.set("HANS")
        a.v_env.set("579")
        self.r.update()
        a.b_croix.event_generate("<Button-1>")
        self.r.update()
        self.assertEqual([v.get() for v in (a.v_dx, a.v_nom, a.v_env, a.v_recu)],
                         ["", "", "599", "599"])
        self.assertEqual(a.l_pays.cget("text"), "")
        self.assertEqual(self.r.focus_get(), a.e_dx)
        self.assertEqual(self.appels(), [])
        g, h, d, b = self.place(a.e_dx)                     # la croix est dans la case, à droite
        x0, y0, x1, y1 = self.place(a.b_croix)
        self.assertTrue((g + d) / 2 < x0 < x1 <= d and h <= y0 < y1 <= b)

    def test_touches_f_comme_des_boutons(self):
        nom = self.app.noms_macros[1]                       # F2, refusée : rien n'est émis
        tuile = nom.master
        aspect = lambda: (str(tuile.cget("relief")), str(tuile.cget("bg")), str(nom.cget("bg")))
        repos = aspect()
        self.assertEqual(repos[0], "raised")
        tuile.event_generate("<Enter>")
        self.assertNotEqual(aspect()[1], repos[1])          # éclairée au survol, texte compris
        self.assertEqual(aspect()[1], aspect()[2])
        nom.event_generate("<ButtonPress-1>")
        self.assertEqual(aspect()[0], "sunken")
        self.assertIn("F2 non émise", self.app.alerte)      # l'action part dès l'appui
        nom.event_generate("<ButtonRelease-1>")
        self.assertEqual(aspect()[0], "raised")
        tuile.event_generate("<Leave>", rootx=-50, rooty=-50)
        self.assertEqual(aspect(), repos)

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

    # --- disposition, la même que dans Emile-RTTY
    def place(self, w):
        """(gauche, haut, droite, bas) dans la fenêtre."""
        x, y = w.winfo_rootx() - self.r.winfo_rootx(), w.winfo_rooty() - self.r.winfo_rooty()
        return x, y, x + w.winfo_width(), y + w.winfo_height()

    def disposer(self, largeur, hauteur):
        self.r.geometry(f"{largeur}x{hauteur}")
        for _ in range(5):
            self.r.update()

    def test_disposition_d_emile_rtty(self):
        a, place = self.app, self.place
        self.disposer(*E.TAILLE)
        larg = self.r.winfo_width()
        self.assertGreater(place(a.l_tx)[2], larg - 15)                 # voyant en haut à droite
        self.assertLess(place(a.l_tx)[3], place(a.canvas)[1])
        colonne = [a.e_dx, a.e_recu, a.e_envoye, a.l_journal, a.l_nb_qso, a.b_log,
                   a.jeux["contest"], a.outils["Journal…"], a.outils["CTY…"],
                   a.outils["Effacer"]]
        for haut, bas in zip(colonne, colonne[1:]):
            self.assertLessEqual(place(haut)[3], place(bas)[1])
            self.assertGreater(place(bas)[0], place(a.canvas)[2])
        rangees = [a.texte, a.b_armer, a.cadre_macros, a.b_stop, a.b_connexion]
        for haut, bas in zip(rangees, rangees[1:]):
            self.assertLessEqual(place(haut)[3], place(bas)[1])
        self.assertGreater(place(a.b_connexion)[2], larg - 15)          # coin en bas à droite

    def test_mobile_portable_et_maritime(self):
        """/M mobile et /P portable gardent leur pays ; /MM maritime mobile n'en a pas."""
        chemin = Path(CONFIG, "cty_essai.dat")
        chemin.write_text(CTY_ESSAI)
        self.app.cty = CTY(chemin)
        self.app.cfg["indicatif"] = "ON4XYZ"
        for call, affiche in (("ON5AM/M", "Belgium"), ("ON5AM/P", "Belgium"),
                              ("ON5AM/MM", "maritime mobile")):
            self.app._vider_registre()
            self.app.mot = call
            self.app._finir_mot()
            self.assertEqual([x[0] for x in self.app.registre.liste()], [call])
            self.assertIn(affiche, self.app.liste.get("1.0", "end"))
            self.app.v_dx.set(call)
            self.assertIn(affiche, self.app.l_pays.cget("text"))
        self.app._vider_registre()
        self.app.mot = "QQ5AM/MM"                           # préfixe inconnu : toujours écarté
        self.app._finir_mot()
        self.assertEqual(self.app.registre.liste(), [])

    def test_variantes_sur_leur_ligne(self):
        for call in ("LZ26YOTA", "DZ26YOTA", "ON4XYZ"):
            self.app.registre.ajouter(call)
        self.app._maj_liste()
        lignes = self.app.liste.get("1.0", "end").splitlines()
        i = next(i for i, l in enumerate(lignes) if "lu aussi" in l)
        self.assertRegex(lignes[i], "^ *lu aussi [DL]Z26YOTA$")
        for n, call in enumerate(self.app.lignes_liste):    # un clic vise le bon indicatif
            if not lignes[n].startswith(" "):
                self.assertTrue(lignes[n].startswith(call))
        self.assertIn(self.app.lignes_liste[i], ("LZ26YOTA", "DZ26YOTA"))

    def test_tout_visible_a_la_taille_minimale(self):
        a = self.app
        self.disposer(*E.TAILLE_MIN)
        a._changer_jeu("contest")
        a._recevoir("", "", 26, 17)
        a.alerte = ("QSO non enregistré : « BONJOUR » ne ressemble pas à un indicatif. "
                    "Log à nouveau pour l'enregistrer quand même")
        a._maj_emission()
        self.disposer(*E.TAILLE_MIN)
        corps_bas = self.place(a.b_armer)[1]
        self.assertLessEqual(self.place(a.outils["Effacer"])[3], corps_bas)
        a._recevoir_fiche(a.qrz_call, dict(
            call="HA4ZS", ailleurs=True, prenom="Jean-Christophe", km=None, cap=None, locator="",
            ville="Saint-Germain-en-Laye", qsl=["LoTW", "eQSL", "QSL papier"]), "")
        self.disposer(*E.TAILLE_MIN)
        haut = tk.Label(self.r, text=a.l_qrz.cget("text"), font=a.l_qrz.cget("font"),
                        wraplength=a.l_qrz.cget("wraplength")).winfo_reqheight()
        self.assertGreaterEqual(a.l_qrz.winfo_height(), haut)
        for w in (*a.outils.values(), a.b_log, a.b_stop, a.b_connexion, a.b_quitter, a.l_alerte,
                  a.l_relief, a.l_wpm):
            x0, y0, x1, y1 = self.place(w)
            self.assertGreaterEqual(x1 - x0, w.winfo_reqwidth())
            self.assertGreaterEqual(y1 - y0, w.winfo_reqheight())
            self.assertLessEqual(x1, E.TAILLE_MIN[0])
            self.assertLessEqual(y1, E.TAILLE_MIN[1])
        self.assertGreater(a.texte.winfo_height(), 100)


if __name__ == "__main__":
    unittest.main()
