"""
identites.py - remet le bon nom (J1..J4) sur chaque morceau de suivi, par l'apparence.

Le suivi image par image (tracking.py) sait suivre un joueur tant qu'il bouge normalement,
mais il se trompe apres une coupure de montage (videos AIBall), un changement de cote ou
un joueur perdu puis repris : il garde des places (pres/loin, gauche/droite) plutot que
des personnes.

Ici on reprend tout le match apres coup :
  1. le suivi est decoupe en morceaux continus (coupure, trou > 1 s ou saut > 2,5 m) ;
  2. chaque morceau recoit une apparence moyenne (vecteurs OSNet, reid.py) ;
  3. 4 apparences de reference sont construites a partir du debut du match puis affinees ;
  4. chaque morceau prend le nom de la personne la plus ressemblante, sans que deux morceaux
     presents en meme temps puissent porter le meme nom.
J1/J2 restent l'equipe qui commence du cote de la camera.
Sans vecteurs d'apparence (ancien cache, ReID indisponible), rien n'est change.
"""
import bisect
import math

import numpy as np

GAP_S = 1.0          # trou dans le suivi qui coupe un morceau
JUMP_M = 2.5         # saut de position qui coupe un morceau
MIN_EMB_INIT = 3     # vecteurs minimum par morceau pour construire les references
ITERATIONS = 6
N_STARTS = 8         # departs essayes ; on garde la solution la plus coherente
TEAM_PENALTY = 0.15  # par joueur present en meme temps dont l'equipe ne colle pas


def _tracklets(records, cut_times):
    cut_times = sorted(cut_times)
    by_slot = {}
    for i, r in enumerate(records):
        by_slot.setdefault(r["slot"], []).append(i)
    out = []
    for s, idx in by_slot.items():
        idx.sort(key=lambda i: records[i]["t"])
        cur, prev = None, None
        for i in idx:
            r = records[i]
            seg = bisect.bisect_right(cut_times, r["t"])
            new = cur is None
            if not new:
                p = records[prev]
                dt = r["t"] - p["t"]
                new = (seg != cur["seg"] or dt > GAP_S or
                       math.hypot(r["x_m"] - p["x_m"], r["y_m"] - p["y_m"]) > JUMP_M)
            if new:
                cur = {"slot": s, "seg": seg, "ids": [], "embs": []}
                out.append(cur)
            cur["ids"].append(i)
            e = r.get("emb")
            if e is not None:
                cur["embs"].append(np.asarray(e, np.float32))
            prev = i
    for k, tr in enumerate(out):
        tr["k"] = k
        tr["t0"] = records[tr["ids"][0]]["t"]
        tr["t1"] = records[tr["ids"][-1]]["t"]
        tr["w"] = len(tr["embs"])
        if tr["embs"]:
            m = np.mean(tr["embs"], axis=0)
            tr["emb"] = m / max(float(np.linalg.norm(m)), 1e-6)
        else:
            tr["emb"] = None
        tr["near"] = float(np.median([records[i]["y_m"] for i in tr["ids"]])) < 10.0
        tr["x"] = float(np.median([records[i]["x_m"] for i in tr["ids"]]))
    # morceaux presents en meme temps (balayage dans le temps, une seule fois)
    srt = sorted(out, key=lambda t: t["t0"])
    for tr in out:
        tr["ov"] = []
    for i, a in enumerate(srt):
        for b in srt[i + 1:]:
            if b["t0"] > a["t1"]:
                break
            a["ov"].append(b)
            b["ov"].append(a)
    return out


def _overlap(a, b):
    return a["t0"] <= b["t1"] and b["t0"] <= a["t1"]


def _groups(trs, n, min_w):
    """Moments ou les n places sont tenues en meme temps par des morceaux d'au moins min_w vecteurs."""
    good = sorted([t for t in trs if t["w"] >= min_w], key=lambda t: t["t0"])
    ok = {t["k"] for t in good}
    out = []
    for a in good:
        group = {a["slot"]: a}
        for b in a["ov"]:
            if b["k"] in ok and b["slot"] not in group:
                if all(_overlap(b, g) for g in group.values()):
                    group[b["slot"]] = b
        if len(group) == n:
            out.append([group[s] for s in range(n)])
    return out


def _init_candidates(trs, n):
    """Plusieurs departs possibles : les groupes de 4 morceaux simultanes les plus fournis."""
    for min_w in (MIN_EMB_INIT * 4, MIN_EMB_INIT):
        gs = _groups(trs, n, min_w)
        if gs:
            break
    else:
        return []
    uniq, seen = [], set()
    for g in sorted(gs, key=lambda g: -min(t["w"] for t in g)):
        key = tuple(t["k"] for t in g)
        if key not in seen:
            seen.add(key)
            uniq.append(g)
    return uniq[:N_STARTS]


def _team(i):
    return i // 2          # J1/J2 = equipe 0, J3/J4 = equipe 1


def _assign(trs, protos, n):
    """Du morceau le plus long au plus court : la personne la plus ressemblante parmi celles
    libres a ce moment-la. Penalite si l'equipe ne colle pas avec les joueurs deja nommes
    presents en meme temps (meme cote du filet = partenaires, cote oppose = adversaires)."""
    lab = {}
    order = sorted([t for t in trs if t["emb"] is not None], key=lambda t: -t["w"])
    for t in order:
        costs = np.array([1.0 - float(np.dot(t["emb"], protos[i])) for i in range(n)])
        others = [o for o in t["ov"] if o["k"] in lab]
        taken = {lab[o["k"]] for o in others}
        for i in range(n):
            for o in others:
                same_side = o["near"] == t["near"]
                same_team = _team(lab[o["k"]]) == _team(i)
                if same_side != same_team:
                    costs[i] += TEAM_PENALTY
        for i in np.argsort(costs):
            if int(i) not in taken:
                lab[t["k"]] = int(i)
                break
    return lab


def _total_cost(trs, lab, protos):
    c = 0.0
    labeled = [t for t in trs if t["k"] in lab]
    for t in labeled:
        c += t["w"] * (1.0 - float(np.dot(t["emb"], protos[lab[t["k"]]])))
        for o in t["ov"]:
            if o["k"] < t["k"] and o["k"] in lab:
                same_side = o["near"] == t["near"]
                if same_side != (_team(lab[o["k"]]) == _team(lab[t["k"]])):
                    c += TEAM_PENALTY * min(t["w"], o["w"])
    return c


def _renumber(trs, lab, n):
    """J1/J2 = l'equipe du cote de la camera au premier moment ou les 4 joueurs sont nommes
    ensemble (J1 a gauche), J3/J4 = l'autre equipe (J3 a gauche), comme le suivi d'avant."""
    labeled = [t for t in trs if t["k"] in lab]
    for g in _groups(labeled, n, 1):
        near = sorted([t for t in g if t["near"]], key=lambda t: t["x"])
        far = sorted([t for t in g if not t["near"]], key=lambda t: t["x"])
        if len(near) != 2 or len(far) != 2:
            continue
        if _team(lab[near[0]["k"]]) != _team(lab[near[1]["k"]]):
            continue
        m = {lab[t["k"]]: j for j, t in enumerate(near + far)}
        if len(m) == n:
            return {k: m[v] for k, v in lab.items()}
    return lab


def relabel(records, cut_times=(), n=4):
    """Modifie records[i]["slot"] en place. Renvoie un petit compte rendu (dict)."""
    if not records:
        return {"identites": "aucun suivi"}
    trs = _tracklets(records, cut_times)
    if sum(t["w"] for t in trs) < 20:
        return {"identites": "pas d'apparence (ReID absent) : noms du suivi gardes"}
    starts = _init_candidates(trs, n)
    if not starts:
        return {"identites": "references introuvables : noms du suivi gardes"}
    best = None
    for g in starts:
        protos = [t["emb"].copy() for t in g]
        lab = {}
        for _ in range(ITERATIONS):
            lab = _assign(trs, protos, n)
            for i in range(n):
                es = [t["emb"] * t["w"] for t in trs if lab.get(t["k"]) == i]
                if es:
                    m = np.sum(es, axis=0)
                    protos[i] = m / max(float(np.linalg.norm(m)), 1e-6)
        cost = _total_cost(trs, lab, protos)
        if best is None or cost < best[0]:
            best = (cost, lab)
    lab = _renumber(trs, best[1], n)
    # morceaux sans apparence : meme nom que le morceau precedent de la meme place si possible
    by_slot = {}
    for t in sorted(trs, key=lambda t: t["t0"]):
        by_slot.setdefault(t["slot"], []).append(t)
    for s, lst in by_slot.items():
        last = None
        for t in lst:
            if t["k"] in lab:
                last = lab[t["k"]]
                continue
            taken = {lab[o["k"]] for o in t["ov"] if o["k"] in lab}
            cand = [c for c in ([last] if last is not None else []) + [s] + list(range(n))
                    if c is not None and c not in taken]
            lab[t["k"]] = cand[0] if cand else s
    changed = 0
    for t in trs:
        new = lab.get(t["k"], t["slot"])
        changed += len(t["ids"]) * (new != t["slot"])
        for i in t["ids"]:
            records[i]["slot"] = new
    # deux positions au meme instant pour le meme nom : on garde la plus sure
    seen = {}
    drop = set()
    for i, r in enumerate(records):
        key = (r["t"], r["slot"])
        if key in seen:
            j = seen[key]
            drop.add(i if r.get("conf", 0) <= records[j].get("conf", 0) else j)
            if j in drop:
                seen[key] = i
        else:
            seen[key] = i
    if drop:
        records[:] = [r for i, r in enumerate(records) if i not in drop]
    return {"identites": "par apparence", "morceaux": len(trs),
            "positions_renommees_pct": round(100.0 * changed / max(1, len(records)), 1),
            "doublons_retires": len(drop)}
