import sys; sys.path.insert(0,__import__('os').path.dirname(__import__('os').path.dirname(__import__('os').path.abspath(__file__))))
import warnings
import numpy as np, cw_moteur as m, difflib
from cw_texte import Registre
for seq in (['EA8QP','A8QP'],['A8QP','EA8QP'],['A8QP','A8QP','EA8QP']):
    r=Registre(); [r.ajouter(c) for c in seq]; print(seq,r.liste())
M=dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789','.- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- .-- -..- -.-- --.. ----- .---- ..--- ...-- ....- ..... -.... --... ---.. ----.'.split()))
T='CQ CQ DE HA8RC HA8RC K EA8QP DE HA8RC GE DR PEDRO TKS FER QSO UR RST IS 599 599 NAME IS TIBI TIBI HW EA8QP DE HA8RC K'
def cw(t,w,f):
    u=1.2/w; e=[np.zeros(4800)]
    for mot in t.split():
        for c in mot:
            for x in M[c]: e+=[np.ones(int(u*(3 if x=='-' else 1)*3200)),np.zeros(int(u*3200))]
            e.append(np.zeros(int(2*u*3200)))
        e.append(np.zeros(int(4*u*3200)))
    e=np.convolve(np.concatenate(e+[np.zeros(6400)]),np.hanning(17)/8,'same'); return e*np.sin(2*np.pi*f*np.arange(len(e))/3200)
rng=np.random.default_rng(5)
def dec(y,l):
    D=m.DecodeurDirect(6);F=m.FiltreBande(600,l) if l else None;rel=[];o=''
    for i in range(0,len(y)-3199,3200):
        b=y[i:i+3200].astype('f4'); rel.append(m.relief(b,600-l/2,600+l/2)[0] if l else m.relief(b)[0])
        for a,_ in D.alimenter(F.traiter(b) if F else b,rel): o+=a
    for a,_ in D.terminer(): o+=a
    return o
print('similitude % (sans les espaces) ; colonnes Large 250 150 100')
for w in (20,30,35,40):
    for br in (.1,1.0):
        y=cw(T,w,600); y=y+rng.normal(0,br,len(y))
        print(w,'WPM bruit',br,[round(100*difflib.SequenceMatcher(None,T.replace(' ',''),dec(y,l).replace(' ',''),autojunk=False).ratio()) for l in (0,250,150,100)])
    y=cw(T,w,600); z=cw(T[::-1].replace(' ',' '),w+3,720); n=min(len(y),len(z)); y=y[:n]+z[:n]+rng.normal(0,.1,n)
    print(w,'WPM + voisin a 120 Hz',[round(100*difflib.SequenceMatcher(None,T.replace(' ',''),dec(y,l).replace(' ',''),autojunk=False).ratio()) for l in (0,250,150,100)])
