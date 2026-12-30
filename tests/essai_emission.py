"""Règles d'émission, sans poste, sans réseau et sans fenêtre."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cw_emission as E


class Texte(unittest.TestCase):
    def refuse(self, f, *a):
        with self.assertRaises(E.TexteRefuse):
            f(*a)

    def test_duree_paris(self):
        self.assertAlmostEqual(E.duree("PARIS", 20), 3.0)
        self.assertAlmostEqual(E.duree("PARIS " * 20, 20), 60.0)

    def test_nettoyer(self):
        self.assertEqual(E.nettoyer("  cq  de\non5am \n"), "CQ DE ON5AM")
        self.assertEqual(E.nettoyer("Liège"), "LIEGE")
        self.assertEqual(E.nettoyer("73 +"), "73 +")

    def test_signes_refuses(self):
        for t in ("A;B", "A:B", "A,B", "A-B", "{X}", "A|B", "A<B", "€", "", "  ", "+CQ", "TU +K"):
            self.refuse(E.nettoyer, t)

    def test_substituer(self):
        v = {"MOI": "ON5AM", "DX": "", "NOM": ""}
        self.assertEqual(E.substituer("DE {MOI}", v), "DE ON5AM")
        for t in ("{DX}", "{NOM}", "{INCONNU}"):
            self.refuse(E.substituer, t, v)

    def test_macros_par_defaut(self):
        v = dict(MOI="ON5AM", DX="DL1ABC", ECH="5NN 14", RST="5NN", NOM="ALBERT", QTH="LIEGE")
        for jeu in E.MACROS_DEFAUT.values():
            self.assertLessEqual(len(jeu), 12)
            for m in jeu:
                if m["texte"] != "{LOG}":
                    t = E.nettoyer(E.substituer(m["texte"], v))
                    self.assertLess(E.duree(t, 15), E.DUREE_MAX)


class Suivi(unittest.TestCase):
    def setUp(self):
        self.t, self.envois, self.evts = 100.0, [], []
        self.s = E.SuiviTX(self.envois.append, lambda g, v: self.evts.append((g, v)),
                           horloge=lambda: self.t)
        self.s.arme = True

    def avance(self, s):
        for _ in range(round(s / 0.05)):
            self.t += 0.05
            self.s.tic()

    def demande(self, texte="PARIS PARIS PARIS PARIS", wpm=20, vfo=7020000, mode="CW"):
        self.s.demander(texte, wpm, vfo, mode)

    def en_cours(self):
        self.demande()
        self.s.recu_freq_tx(7020000)
        self.s.recu_trx(0, True)

    def alertes(self):
        return [v for g, v in self.evts if g == "alerte"]

    def test_emission_normale_avec_trx_instable(self):
        self.demande()
        self.assertEqual(self.envois, ["tx_frequency;"])
        self.s.recu_freq_tx(7020000)
        self.assertEqual(self.envois[-1], "cw_macros:0,PARIS PARIS PARIS PARIS;")
        self.avance(0.2)
        for _ in range(4):                      # le poste retombe entre les mots
            self.s.recu_trx(0, True); self.avance(2.4)
            self.s.recu_trx(0, False); self.avance(0.6)
            self.assertTrue(self.s.en_emission)
        self.avance(1.6)
        self.assertEqual(self.s.etat, "repos")
        self.assertEqual(self.alertes(), [])
        self.assertNotIn("cw_macros_stop;", self.envois)

    def test_refus_avant_envoi(self):
        cas = [dict(mode="USB"), dict(vfo=0), dict(wpm=0), dict(texte="A;B"),
               dict(texte="PARIS " * 60)]
        for c in cas:
            with self.assertRaises(E.TexteRefuse):
                self.demande(**c)
        self.s.arme = False
        with self.assertRaises(E.TexteRefuse):
            self.demande()
        self.s.arme = True
        self.s.recu_trx(0, True)
        with self.assertRaises(E.TexteRefuse):
            self.demande()
        self.assertEqual(self.envois, [])

    def test_deuxieme_macro_refusee(self):
        self.en_cours()
        with self.assertRaises(E.TexteRefuse):
            self.demande()

    def test_mauvaise_frequence(self):
        self.demande()
        self.s.recu_freq_tx(14020000)
        self.assertEqual(self.envois, ["tx_frequency;"])
        self.assertEqual(self.s.etat, "repos")
        self.assertIn("14020.00", self.alertes()[0])

    def test_frequence_sans_reponse(self):
        self.demande(); self.avance(1.2)
        self.s.recu_freq_tx(7020000)            # réponse tardive : ignorée
        self.assertEqual(self.envois, ["tx_frequency;"])

    def test_desarme_pendant_la_verification(self):
        self.demande(); self.s.arme = False
        self.s.recu_freq_tx(7020000)
        self.assertEqual(self.envois, ["tx_frequency;"])

    def test_refus_muet_du_poste(self):
        self.demande(); self.s.recu_freq_tx(7020000); self.avance(3.2)
        self.assertEqual(self.envois[-1], "cw_macros_stop;")
        self.assertIn("le poste n'a pas émis", self.alertes())
        self.assertEqual(self.s.etat, "repos")

    def test_autre_tranche(self):
        self.demande(); self.s.recu_freq_tx(7020000)
        self.s.recu_trx(1, True)
        self.assertEqual(self.envois[-1], "cw_macros_stop;")

    def test_stop(self):
        self.en_cours(); self.avance(1); self.s.stop()
        self.assertEqual(self.envois[-1], "cw_macros_stop;")
        self.s.recu_trx(0, False); self.avance(1.1)
        self.assertEqual(self.s.etat, "repos")
        self.assertEqual(self.alertes(), [])

    def test_stop_part_toujours(self):
        self.s.stop()
        self.assertEqual(self.envois, ["cw_macros_stop;"])
        self.assertEqual(self.s.etat, "repos")

    def test_stop_pendant_la_verification(self):
        self.demande(); self.s.stop(); self.s.recu_freq_tx(7020000)
        self.assertNotIn("cw_macros:", "".join(self.envois))

    def test_stop_sans_effet(self):
        self.en_cours(); self.s.stop(); self.avance(1.2)
        self.assertEqual(self.envois.count("cw_macros_stop;"), 2)
        self.assertTrue(self.alertes()[0].startswith("STOP SANS EFFET"))
        self.assertFalse(self.s.arme)
        self.s.recu_trx(0, False); self.avance(0.1)
        self.assertEqual(self.s.etat, "repos")

    def test_coupure_de_securite(self):
        self.en_cours(); self.avance(1.5 * self.s.duree + 5.1)
        self.assertEqual(self.envois[-1], "cw_macros_stop;")
        self.assertFalse(self.s.arme)

    def test_vitesse_cwx_differente(self):
        self.en_cours(); self.avance(4); self.s.recu_trx(0, False); self.avance(4.1)
        self.assertEqual(self.s.etat, "repos")
        self.assertIn("Sync CWX", self.alertes()[0])

    def test_liaison_perdue(self):
        self.en_cours(); self.s.liaison_perdue()
        self.assertFalse(self.s.arme or self.s.en_emission)
        self.assertEqual(len(self.alertes()), 1)


if __name__ == "__main__":
    unittest.main()
