"""Envoi du QSO au logbook : Ctrl+L dans la vraie fenêtre, reçu par le code de Station Master.

    xvfb-run -a python tests/essai_logbook.py /chemin/StationMaster/station_master.py

Seules les fonctions de réception de Station Master sont reprises, avec une base en mémoire
et un port libre : ni son vrai journal ni les services QSL ne sont touchés.
"""
import argparse
import ast
import json
import os
import re
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
CONFIG = tempfile.mkdtemp()
os.environ["XDG_CONFIG_HOME"] = CONFIG
import emile_cw as E  # noqa: E402

with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]

VOULUES = {"adif_listener", "_store_adif_record", "_store_wsjtx_qso", "freq_to_band"}
arbre = ast.parse(Path(sys.argv[1]).read_text(encoding="utf-8"))
fonctions = [n for n in ast.walk(arbre) if isinstance(n, ast.FunctionDef) and n.name in VOULUES]
assert {f.name for f in fonctions} == VOULUES
ESPACE = {"socket": socket, "re": re, "time": time, "datetime": datetime, "timezone": timezone}
exec(compile(ast.Module(fonctions, []), "station_master", "exec"), ESPACE)
COLONNES = ("qso_date time_on callsign band mode rst_sent rst_rcvd name qth qsl_sent qsl_rcvd "
            "distance grid freq qrz_stat eqsl_stat lotw_stat club_stat comment").split()


class FauxStationMaster:
    """Réception réelle ; fenêtre et QRZ.com factices ; tout envoi QSL serait noté."""
    adif_listener = ESPACE["adif_listener"]
    _store_adif_record = ESPACE["_store_adif_record"]
    _store_wsjtx_qso = ESPACE["_store_wsjtx_qso"]

    def __init__(self):
        self._udp_adif_port, self.envois = PORT, []
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.execute("CREATE TABLE qsos (id INTEGER PRIMARY KEY, " + ", ".join(COLONNES) + ")")
        self.root = self.qrz = self

    def after(self, *_):
        pass

    def get_info(self, _call):
        return {"name": "Nom QRZ", "city": "Ville QRZ", "grid": "IN80"}

    def process_uploads(self, *a):
        self.envois.append(a)

    def lignes(self):
        return [dict(zip(COLONNES, x)) for x in
                self.conn.execute("SELECT " + ", ".join(COLONNES) + " FROM qsos")]


os.makedirs(CONFIG + "/emile-cw")
Path(CONFIG, "emile-cw/config.json").write_text(json.dumps(
    {"indicatif": "ON5AM", "journal": CONFIG + "/essai.adi", "logbook": f"127.0.0.1:{PORT}"}))
racine = tk.Tk()
racine.geometry("1000x820")
app = E.Application(racine, argparse.Namespace(host="127.0.0.1", port=1, rx=0, journal_texte=None))
echecs, etat = 0, ""


def verifie(nom, ok):
    global echecs
    print("ok   " if ok else "ÉCHEC", nom, flush=True)
    if not ok:
        echecs += 1
        print("   ", etat, station.lignes())


def loguer(call, vfo=7020500):
    app.vfo = vfo
    app.v_dx.set(call)
    app.v_recu.set("579")
    racine.update()
    app._loguer()
    global etat                 # relevé tout de suite : l'erreur TCI (port 1) le remplacerait
    etat = app.etat
    racine.update()
    time.sleep(0.3)


station = FauxStationMaster()
loguer("EA4BG")
verifie("Station Master fermé : signalé, QSO gardé dans l'ADIF",
        "PAS envoyé" in etat and len(app.journal.lire()) == 1)
threading.Thread(target=station.adif_listener, daemon=True).start()
time.sleep(0.3)
loguer("dl1abc")
q = station.lignes()
verifie("QSO reçu une fois", len(q) == 1 and "envoyé au logbook" in etat
        and "PAS" not in etat)
verifie("contenu exact", q and (q[0]["callsign"], q[0]["band"], q[0]["mode"], q[0]["rst_sent"],
        q[0]["rst_rcvd"], q[0]["freq"]) == ("DL1ABC", "40M", "CW", "599", "579", "7.020500"))
adif = app.journal.lire()[-1]
verifie("même date et même heure que l'ADIF", q and
        q[0]["qso_date"].replace("-", "") == adif["QSO_DATE"]
        and q[0]["time_on"].replace(":", "") == adif["TIME_ON"][:4])
verifie("aucun envoi QSL déclenché", not station.envois and q[0]["lotw_stat"] == "No"
        and q[0]["eqsl_stat"] == "Wait")
loguer("DL1ABC")
verifie("doublon immédiat ignoré par Station Master", len(station.lignes()) == 1)
loguer("DL1ABC", 14020000)
verifie("autre bande acceptée", len(station.lignes()) == 2)
app.cfg["logbook"] = ""
loguer("F5XYZ")
verifie("adresse vide : rien d'envoyé", len(station.lignes()) == 2 and "logbook" not in etat)
app.cfg["logbook"] = "nimporte"
loguer("F6XYZ")
verifie("adresse fausse : pas de plantage", "PAS envoyé" in etat
        and len(app.journal.lire()) == 6)
app._station()
racine.update()
if len(sys.argv) > 2:
    racine.after(400, racine.quit)
    racine.mainloop()
    os.system(f"import -window root {sys.argv[2]}/logbook.png")
print("échecs :", echecs)
app._quitter()
sys.exit(bool(echecs))
