"""
evaluer.py - compare un positions.csv de Padel Radar a la verite terrain annotee.

Usage :
    python tests/evaluer.py DOSSIER_RESULTATS [--vt tests/verite_terrain_aiball.json] [--json sortie.json]

DOSSIER_RESULTATS contient positions.csv (analyse complete ou rejeu).

Mesures :
  - couverture      : part des joueurs annotes pour lesquels un J1..J4 est present a leur place (< 1 m)
  - identite        : part des joueurs annotes suivis par LE BON J (correspondance J -> personne
                      choisie une fois pour tout le match, au mieux)
  - equipe          : part des joueurs annotes suivis par un J de la bonne equipe
  - erreur position : distance entre la position annotee et celle du J attribue a la personne
                      (mediane, p90 ; une absence compte a part)
  - zones           : bon cote du filet / bonne moitie gauche-droite pour le J de la personne
  - melanges        : nombre de fois ou une personne change de J entre deux instants annotes
"""
import argparse
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

ICI = Path(__file__).resolve().parent
NET_Y, MID_X = 10.0, 5.0


def charger_positions(path):
    par_t = defaultdict(dict)
    with open(path, encoding="utf-8") as f:
        for r in csv.DictReader(f, delimiter=";"):
            par_t[round(float(r["t"]), 2)][int(r["slot"])] = (float(r["x_m"]), float(r["y_m"]))
    ts = np.array(sorted(par_t))
    return par_t, ts


def evaluer(dossier, vt_path=None, serie=None):
    vt = json.loads(Path(vt_path or ICI / "verite_terrain_aiball.json").read_text(encoding="utf-8"))
    if serie:
        vt["instants"] = [i for i in vt["instants"] if i.get("serie") == serie]
    par_t, ts = charger_positions(Path(dossier) / "positions.csv")
    personnes = sorted(vt["joueurs"])
    equipe = {p: e for e, ps in vt["equipes"].items() for p in ps}
    obs = []                                    # (t, personne, x, y, slot observe, preds)
    for inst in vt["instants"]:
        t = inst["t_s"]
        k = int(np.argmin(np.abs(ts - t))) if len(ts) else -1
        preds = par_t[ts[k]] if k >= 0 and abs(ts[k] - t) < 0.05 else {}
        for j in inst["joueurs"]:
            best, bd = None, 1.0
            for s, (x, y) in preds.items():
                d = float(np.hypot(x - j["x_m"], y - j["y_m"]))
                if d < bd:
                    best, bd = s, d
            obs.append((t, j["joueur"], j["x_m"], j["y_m"], best, preds))
    # correspondance J -> personne, au mieux sur tout le match
    cnt = np.zeros((4, len(personnes)))
    for _, p, _, _, s, _ in obs:
        if s is not None:
            cnt[s, personnes.index(p)] += 1
    r, c = linear_sum_assignment(-cnt)
    slot_de = {personnes[ci]: int(ri) for ri, ci in zip(r, c)}
    equipe_slot = {s: equipe[p] for p, s in slot_de.items()}
    n = len(obs)
    couv = sum(o[4] is not None for o in obs)
    ident = sum(o[4] is not None and o[4] == slot_de[o[1]] for o in obs)
    team = sum(o[4] is not None and equipe_slot.get(o[4]) == equipe[o[1]] for o in obs)
    errs, absents, cote, moitie = [], 0, 0, 0
    for t, p, x, y, s, preds in obs:
        q = preds.get(slot_de[p])
        if q is None:
            absents += 1
            continue
        errs.append(float(np.hypot(q[0] - x, q[1] - y)))
        cote += (q[1] < NET_Y) == (y < NET_Y)
        moitie += (q[0] < MID_X) == (x < MID_X)
    # melanges : changement de J d'une personne entre deux instants annotes consecutifs
    der = {}
    melanges = 0
    for t, p, x, y, s, _ in sorted(obs, key=lambda o: o[0]):
        if s is None:
            continue
        if p in der and der[p] != s:
            melanges += 1
        der[p] = s
    e = np.array(errs) if errs else np.array([np.nan])
    res = {
        "instants": len(vt["instants"]), "joueurs_annotes": n,
        "correspondance": {f"J{s+1}": p for p, s in sorted(slot_de.items(), key=lambda kv: kv[1])},
        "couverture_pct": round(100 * couv / n, 1),
        "identite_pct": round(100 * ident / n, 1),
        "equipe_pct": round(100 * team / n, 1),
        "erreur_position_m": {"mediane": round(float(np.nanmedian(e)), 2),
                              "p90": round(float(np.nanpercentile(e, 90)), 2),
                              "bonne_place_pct": round(100 * float(np.mean(e < 1.0)), 1) if errs else 0.0},
        "absent_pct": round(100 * absents / n, 1),
        "bon_cote_pct": round(100 * cote / max(1, n - absents), 1),
        "bonne_moitie_pct": round(100 * moitie / max(1, n - absents), 1),
        "melanges": melanges,
    }
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dossier")
    ap.add_argument("--vt", default=None)
    ap.add_argument("--json", default=None)
    a = ap.parse_args()
    res = evaluer(a.dossier, a.vt)
    vt = json.loads(Path(a.vt or ICI / "verite_terrain_aiball.json").read_text(encoding="utf-8"))
    series = sorted({i.get("serie") for i in vt["instants"] if i.get("serie")})
    if len(series) > 1:
        res["par_serie"] = {}
        for se in series:
            r = evaluer(a.dossier, a.vt, se)
            res["par_serie"][se] = {k: r[k] for k in ("joueurs_annotes", "couverture_pct",
                                                      "identite_pct", "equipe_pct", "melanges")}
    txt = json.dumps(res, indent=1, ensure_ascii=False)
    print(txt)
    if a.json:
        Path(a.json).write_text(txt, encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
