#!/usr/bin/env python3
"""
deux_cameras.py - fusion de deux videos du meme match, un telephone derriere chaque fond.

Chaque video est d'abord analysee normalement (padel_tracker.py), avec sa propre calibration.
Ensuite, sans relire les images :
  1. calage dans le temps par le son : les deux telephones entendent les memes frappes. On
     cherche le decalage sur tout le match (le clap du debut aide mais n'est pas indispensable),
     puis on mesure la derive entre les deux horloges ;
  2. les positions de la 2e camera sont retournees (elle regarde le terrain depuis l'autre fond) ;
  3. un joueur vu par les deux cameras devient une seule position, moyenne ponderee par la
     precision de chaque vue (celle du telephone le plus proche compte le plus) ; un joueur vu
     par une seule camera est garde ;
  4. suivi, noms et statistiques habituels sur ces positions fusionnees.

La fusion est refusee si le son ne correspond pas ou si les deux vues ne placent pas les
joueurs aux memes endroits : les deux analyses separees restent alors telles quelles.

Utilisation manuelle (les deux dossiers contiennent detections.npz et calibration.json) :
    python deux_cameras.py DOSSIER_A DOSSIER_B --video-a A.mp4 --video-b B.mp4 --out DOSSIER
    ... --decalage 12.4     # imposer le decalage : instant A = instant B + 12,4 s
Le resultat garde le repere de la video A (y = 0 du cote du telephone A).
"""

import argparse
import csv
import json
import math
import subprocess
from pathlib import Path

import numpy as np

import court_calib as cc
import tracking as tk

# --- son ---
SR = 16000
ENV_HZ = 200                # finesse de l'enveloppe sonore : 5 ms
SOUND_FILE = "son.npz"      # enveloppe et instants des images, gardes dans les resultats
MIN_SCORE = 8.0             # pic de correlation / deuxieme meilleur pic, en ecarts-types
MIN_RATIO = 1.3
MIN_OVERLAP_S = 20.0
WIN_S = 60.0                # fenetres de mesure de la derive
MAX_DRIFT = 3e-4            # 0,3 ms par seconde (1 s par heure), large pour deux telephones

# --- positions ---
PIX_NOISE = 3.0             # px, incertitude des pieds dans l'image...
PIX_NOISE_H = 0.03          # ... plus 3 % de la taille du joueur
CALIB_SIGMA = 0.15          # m, incertitude minimale (calibration)
GATE_M = 3.0                # deux vues d'un meme joueur ne sont jamais plus eloignees
MAX_DT = 0.06               # s, ecart maximal entre les deux images associees
MAX_MEDIAN_ERR = 1.5        # m, desaccord median accepte entre les deux vues
MIN_PAIRS = 200


class FusionImpossible(Exception):
    """Les deux videos ne peuvent pas etre fusionnees (message lisible par David)."""


class SonDifferent(FusionImpossible):
    """Le son montre que ce ne sont pas deux videos du meme moment (cas normal, rien a signaler)."""


# --------------------------------------------------------------------------- #
# Son
# --------------------------------------------------------------------------- #
def onset_envelope(x, sr=SR):
    """Attaques sonores entre 1 et 6 kHz (frappes, clap), insensible au volume."""
    from scipy import signal
    sos = signal.butter(4, [1000, 6000], btype="band", fs=sr, output="sos")
    y = signal.sosfilt(sos, np.asarray(x, np.float32))
    hop = sr // ENV_HZ
    n = len(y) // hop
    if n < 2:
        return np.zeros(0, np.float32)
    env = np.log(np.sqrt(np.mean(y[:n * hop].reshape(n, hop) ** 2, axis=1)) + 1e-5)
    k = int(0.05 * ENV_HZ)                        # niveau des 50 ms precedentes
    cs = np.concatenate([[0.0], np.cumsum(env)])
    i = np.arange(n)
    lo = np.maximum(i - k, 0)
    base = np.where(i > 0, (cs[i] - cs[lo]) / np.maximum(i - lo, 1), env)
    return np.clip(env - base, 0, 3).astype(np.float32)


def read_sound(video, cache=None):
    """(enveloppe sonore a partir de t = 0, instants reels des images) d'une video.

    Les instants des images viennent du fichier : un telephone n'a pas toujours une cadence
    parfaitement reguliere, et numero d'image / i/s peut alors se decaler du son."""
    if cache and Path(cache).exists():
        z = np.load(cache)
        return z["env"], z["pts"]
    video = Path(video)
    if not video.exists():
        raise FusionImpossible(f"video introuvable : {video.name}")
    # -copyts + first_pts=0 : le son garde l'horloge du fichier, trous compris
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-copyts", "-i", str(video), "-map", "0:a:0",
           "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    blocks, size = [], SR * 60 * 2                 # par minute : 2 h de son tiennent en memoire
    try:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as p:
            while True:
                raw = p.stdout.read(size)
                if not raw:
                    break
                blocks.append(onset_envelope(np.frombuffer(raw[:len(raw) // 2 * 2], np.int16) / 32768.0))
        if not blocks:
            raise FusionImpossible(f"pas de son dans {video.name}")
        txt = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "packet=pts_time,flags", "-of", "csv=p=0", str(video)],
                             capture_output=True, text=True, check=True).stdout
    except FileNotFoundError:
        raise FusionImpossible("ffmpeg est introuvable sur le PC")
    pts = []
    for line in txt.splitlines():
        t, _, flags = line.partition(",")
        if t and t != "N/A" and "D" not in flags:       # D = image retiree au montage
            pts.append(float(t))
    env, pts = np.concatenate(blocks), np.sort(np.array(pts))
    if cache:
        np.savez_compressed(cache, env=env, pts=pts)
    return env, pts


def _white(e):
    e = np.minimum(e, np.percentile(e, 99.5) + 1e-6)     # un bruit isole ne domine pas
    e = e - e.mean()
    return e / max(float(e.std()), 1e-6)


def _corr(a, b):
    """Correlation normalisee par la duree commune. lags en echantillons : a(t + lag) = b(t)."""
    from scipy import signal
    c = signal.correlate(a, b, mode="full", method="fft")
    lags = np.arange(-len(b) + 1, len(a))
    n = np.minimum(len(a), lags + len(b)) - np.maximum(0, lags)
    return c / np.sqrt(np.maximum(n, 1)), lags, n


def synchronise(sound_a, sound_b):
    """Horloge B -> horloge A : tA = pente * tB + decalage."""
    a, b = _white(sound_a[0]), _white(sound_b[0])
    c, lags, n = _corr(a, b)
    need = min(MIN_OVERLAP_S * ENV_HZ, 0.5 * min(len(a), len(b)))
    c = np.where(n >= need, c, -np.inf)
    # la derive etale le pic sur un match long : on additionne les 100 ms voisines
    w = max(1, int(0.1 * ENV_HZ))
    ok = np.isfinite(c)
    s = np.convolve(np.where(ok, c, 0), np.ones(w) / math.sqrt(w), "same")
    s[~ok] = -np.inf
    k = int(np.argmax(s))
    far = ok & (np.abs(lags - lags[k]) > ENV_HZ)
    if not far.any():
        raise SonDifferent("videos trop courtes pour etre calees par le son")
    noise = s[far]
    score = float((s[k] - np.median(noise)) / max(float(noise.std()), 1e-6))
    ratio = float(s[k] / max(float(noise.max()), 1e-6))
    if score < MIN_SCORE or ratio < MIN_RATIO:
        raise SonDifferent(f"le son des deux videos ne correspond pas (score {score:.1f})")
    lag0 = lags[k]

    # mesure fine par fenetres : decalage local en fonction du temps
    win, reach = int(WIN_S * ENV_HZ), int(1.5 * ENV_HZ)
    pts = []
    for i0 in range(0, max(1, len(b) - win // 2), win):
        seg = b[i0:i0 + win]
        j0 = i0 + lag0 - reach
        j1 = i0 + lag0 + len(seg) + reach
        if j0 < 0 or j1 > len(a):
            continue
        cc_ = np.correlate(a[j0:j1], seg, "valid")
        m = int(np.argmax(cc_))
        z = (cc_[m] - np.median(cc_)) / max(float(cc_.std()), 1e-6)
        if z > 5:
            pts.append(((i0 + len(seg) / 2) / ENV_HZ, (lag0 + m - reach) / ENV_HZ))
    slope, inter, resid = 0.0, lag0 / ENV_HZ, None
    if pts:
        x, y = np.array(pts).T
        inter = float(np.median(y))
        if len(x) >= 4 and x[-1] - x[0] > 180:
            from scipy.stats import theilslopes
            sl, ic, _, _ = theilslopes(y, x)
            if abs(sl) <= MAX_DRIFT:
                slope, inter = float(sl), float(ic)
        resid = float(np.median(np.abs(y - (slope * x + inter))))
    return {"pente": 1.0 + slope, "decalage_s": inter, "score": round(score, 1),
            "fenetres": len(pts), "ecart_median_s": None if resid is None else round(resid, 4)}


# --------------------------------------------------------------------------- #
# Une vue : detections en metres avec leur incertitude
# --------------------------------------------------------------------------- #
class Vue:
    def __init__(self, folder, pts=None):
        folder = Path(folder)
        self.folder = folder
        self.calib = cc.CourtCalib.from_json(
            json.loads((folder / "calibration.json").read_text(encoding="utf-8")))
        t, self.frames, raw, self.meta, self.cuts = tk.load_cache(folder / "detections.npz", with_cuts=True)
        if self.calib.size is None:
            self.calib.size = (self.meta["w"], self.meta["h"])
        self.t_nominal = np.asarray(t, float)
        self.t = self.t_nominal
        if pts is not None and len(pts) > (self.frames.max() if len(self.frames) else 0):
            self.t = np.asarray(pts)[self.frames]
        self.dets = [self._court(r) for r in raw]
        self._center_embeddings()

    def _court(self, raw):
        dets = tk.court_dets(raw, self.calib)
        if not dets:
            return dets
        h_img = self.meta["h"]
        px = np.array([d["px"] for d in dets], float)
        hs = np.array([d["box"][3] - d["box"][1] for d in dets])
        noise = PIX_NOISE + PIX_NOISE_H * hs
        p0 = self.calib.to_court(px)
        dx = self.calib.to_court(px + [1.0, 0.0]) - p0
        dy = self.calib.to_court(px + [0.0, 1.0]) - p0
        sig = np.sqrt((dx ** 2 + dy ** 2) * noise[:, None] ** 2 + CALIB_SIGMA ** 2)
        for d, s in zip(dets, sig):
            d["cut"] = bool(d["box"][3] >= h_img - 3)
            # pieds hors de l'image : la profondeur est fausse, l'autre camera decide
            d["sig"] = np.where(np.isfinite(s), s, 9.0) * (np.array([3.0, 10.0]) if d["cut"] else 1.0)
            d["h"] = float(d["box"][3] - d["box"][1])
        return dets

    def _center_embeddings(self):
        """Chaque camera a sa lumiere et voit les joueurs sous un autre angle : on retire
        l'apparence moyenne de la camera pour comparer les joueurs d'une vue a l'autre."""
        es = [d["emb"] for ds in self.dets for d in ds if d.get("emb") is not None]
        mean = np.mean(es, axis=0) if len(es) >= 20 else None
        for ds in self.dets:
            for d in ds:
                e = d.get("emb")
                d["emb_c"] = None
                if e is not None and mean is not None:
                    v = e - mean
                    d["emb_c"] = v / max(float(np.linalg.norm(v)), 1e-6)

    def turned(self):
        """La meme vue dans le repere de la camera d'en face (demi-tour du terrain)."""
        for ds in self.dets:
            for d in ds:
                d["x"], d["y"] = tk.COURT_W - d["x"], tk.COURT_L - d["y"]


def _match(da, db):
    """Paires (i, j) d'un meme joueur vu par les deux cameras."""
    if not da or not db:
        return []
    from scipy.optimize import linear_sum_assignment
    pa, pb = np.array([(d["x"], d["y"]) for d in da]), np.array([(d["x"], d["y"]) for d in db])
    dist = np.linalg.norm(pa[:, None] - pb[None], axis=2)
    sig = np.sqrt(np.array([(d["sig"] ** 2).sum() for d in da])[:, None]
                  + np.array([(d["sig"] ** 2).sum() for d in db])[None])
    gate = np.clip(3 * sig, 1.0, GATE_M)
    cost = np.where(dist <= gate, dist, 1e3)
    return [(i, j) for i, j in zip(*linear_sum_assignment(cost)) if cost[i, j] < 1e3]


def _nearest(times, t):
    """Indice de l'instant le plus proche de chaque t, ou -1 si trop loin."""
    if not len(times):
        return np.full(len(t), -1)
    i = np.clip(np.searchsorted(times, t), 1, max(1, len(times) - 1))
    i = np.minimum(i, len(times) - 1)
    left = np.maximum(i - 1, 0)
    i = np.where(np.abs(times[left] - t) <= np.abs(times[i] - t), left, i)
    return np.where(np.abs(times[i] - t) <= MAX_DT, i, -1)


def _agreement(va, vb, link):
    """Desaccord median entre les vues, sans seuil : sert a verifier que la vue B est bien
    dans le bon sens et que les deux calibrations se correspondent."""
    from scipy.optimize import linear_sum_assignment
    out = []
    ks = np.flatnonzero(link >= 0)
    for k in ks[::max(1, len(ks) // 3000)]:
        da = [d for d in va.dets[k] if not d["cut"]]
        db = [d for d in vb.dets[link[k]] if not d["cut"]]
        if len(da) < 2 or len(db) < 2:
            continue
        dist = np.array([[math.hypot(a["x"] - b["x"], a["y"] - b["y"]) for b in db] for a in da])
        out.extend(dist[linear_sum_assignment(dist)])
    return (float(np.median(out)) if out else math.inf), len(out)


def _basis(p):
    x, y = p[:, 0] / tk.COURT_W * 2 - 1, p[:, 1] / tk.COURT_L * 2 - 1
    return np.stack([np.ones_like(x), x, y, x * y, y * y], axis=1)


def align_views(va, vb, link, rounds=3):
    """Corrige les petites erreurs de calibration : chaque camera est imprecise au loin, la ou
    l'autre est precise. On ajuste une deformation douce de chaque vue vers la moyenne ponderee
    des deux ; sans cela, la position saute (et la distance gonfle) quand un joueur passe d'une
    camera a l'autre. Renvoie l'ecart median entre les vues apres correction."""
    ks = np.flatnonzero(link >= 0)
    ks = ks[::max(1, len(ks) // 6000)]
    med = None
    for r in range(rounds + 1):
        pa, pb, sa, sb = [], [], [], []
        for k in ks:
            da, db = va.dets[k], vb.dets[link[k]]
            for i, j in _match(da, db):
                a, b = da[i], db[j]
                if a["cut"] or b["cut"] or a["overlap"] or b["overlap"]:
                    continue
                pa.append((a["x"], a["y"])), pb.append((b["x"], b["y"]))
                sa.append(a["sig"]), sb.append(b["sig"])
        if len(pa) < MIN_PAIRS:
            return med
        pa, pb, wa, wb = np.array(pa), np.array(pb), np.array(sa) ** -2, np.array(sb) ** -2
        med = float(np.median(np.linalg.norm(pa - pb, axis=1)))
        if r == rounds:
            return med
        mean = (wa * pa + wb * pb) / (wa + wb)
        for v, p in ((va, pa), (vb, pb)):
            coef = np.zeros((5, 2))
            for ax in (0, 1):
                e = mean[:, ax] - p[:, ax]
                ok = np.abs(e - np.median(e)) < 3 * max(1.48 * np.median(np.abs(e - np.median(e))), 0.05)
                G = _basis(p[ok])
                coef[:, ax] = np.linalg.solve(G.T @ G + 1e-3 * len(G) * np.eye(5), G.T @ e[ok])
            for ds in v.dets:
                if ds:
                    q = np.array([(d["x"], d["y"]) for d in ds])
                    q = np.clip(q + _basis(q) @ coef, 0, [tk.COURT_W, tk.COURT_L])
                    for d, (x, y) in zip(ds, q):
                        d["x"], d["y"] = float(x), float(y)
    return med


def _merge(a, b):
    """Une seule detection a partir des deux vues d'un meme joueur (repere A)."""
    wa, wb = 1 / a["sig"] ** 2, 1 / b["sig"] ** 2
    p = (wa * [a["x"], a["y"]] + wb * [b["x"], b["y"]]) / (wa + wb)
    near = a if a["h"] >= b["h"] else b
    es = [d["emb_c"] for d in (a, b) if d["emb_c"] is not None]
    emb = None
    if es:
        m = np.sum(es, axis=0)
        emb = m / max(float(np.linalg.norm(m)), 1e-6)
    return {**near, "x": float(p[0]), "y": float(p[1]), "conf": max(a["conf"], b["conf"]),
            "cut": a["cut"] and b["cut"], "emb_c": emb, "vues": 2,
            "overlap": a["overlap"] and b["overlap"]}


def _tracker_view(d, side):
    """Pour le suivi, couleur et apparence viennent toujours du telephone le plus proche :
    la tenue n'a pas la meme couleur d'une camera a l'autre."""
    d = dict(d)
    if (side == "A") != (d["y"] < tk.NET_Y):
        d["desc"] = d["emb"] = None
    return d


# --------------------------------------------------------------------------- #
# Fusion
# --------------------------------------------------------------------------- #
def fuse(va, vb, sync):
    """-> (records, instants, compte rendu). va et vb sont dans leur propre repere."""
    tb = sync["pente"] * vb.t + sync["decalage_s"]
    link = _nearest(tb, va.t)
    common = int((link >= 0).sum())
    if common < MIN_PAIRS:
        raise FusionImpossible("les deux videos n'ont presque aucun moment en commun")
    err_same, _ = _agreement(va, vb, link)
    vb.turned()
    err, n = _agreement(va, vb, link)
    if n < MIN_PAIRS:
        raise FusionImpossible("trop peu de joueurs vus en meme temps par les deux cameras")
    if err_same < err and err_same <= MAX_MEDIAN_ERR:
        raise FusionImpossible("les deux telephones semblent etre du meme cote du terrain")
    if err > MAX_MEDIAN_ERR:
        raise FusionImpossible(f"les deux vues ne placent pas les joueurs au meme endroit "
                               f"({err:.1f} m d'ecart) : une calibration est a refaire")
    err_after = align_views(va, vb, link)

    # images de A, puis images de B la ou A ne filme pas
    lo, hi = float(va.t[0]), float(va.t[-1])
    extra = np.flatnonzero((tb < lo - MAX_DT) | (tb > hi + MAX_DT))
    steps = [(float(t), k, int(link[k])) for k, t in enumerate(va.t)]
    steps += [(float(tb[j]), -1, int(j)) for j in extra]
    steps.sort()
    t0 = min(0.0, steps[0][0])                    # pas d'instants negatifs

    tr = tk.PlayerTracker(calib=None, frame_h=None)
    records, times, cut_times = [], [], []
    seen = {"deux": 0, "A": 0, "B": 0}
    for t, k, j in steps:
        t = round(t - t0, 3)
        if times and t <= times[-1]:
            continue
        times.append(t)
        da = va.dets[k] if k >= 0 else []
        db = vb.dets[j] if j >= 0 else []
        cut = bool((k >= 0 and va.cuts[k]) or (j >= 0 and vb.cuts[j]))
        if cut:
            cut_times.append(t)
        pairs = _match(da, db)
        ia, jb = {i for i, _ in pairs}, {q for _, q in pairs}
        dets = [_tracker_view(_merge(da[i], db[q]), "A" if da[i]["h"] >= db[q]["h"] else "B")
                for i, q in pairs]
        dets += [_tracker_view({**d, "vues": "A"}, "A") for i, d in enumerate(da) if i not in ia]
        dets += [_tracker_view({**d, "vues": "B"}, "B") for q, d in enumerate(db) if q not in jb]
        for s, d in enumerate(tr.update(dets, t, cut=cut)):
            if d is None:
                continue
            seen["deux" if d["vues"] == 2 else d["vues"]] += 1
            records.append({"frame": int(va.frames[k]) if k >= 0 else -1, "t": t, "slot": s,
                            "joueur": "", "x_m": round(d["x"], 3), "y_m": round(d["y"], 3),
                            "px": round(float(d["px"][0]), 1), "py": round(float(d["px"][1]), 1),
                            "conf": round(d["conf"], 3), "pieds": d.get("pieds", 0),
                            "emb": d.get("emb_c")})
    tot = max(1, sum(seen.values()))
    info = {"desaccord_median_m": round(err, 2),
            "desaccord_apres_correction_m": None if err_after is None else round(err_after, 2), "debut_a_s": round(-t0, 3),
            "vus_par_les_deux_pct": round(100 * seen["deux"] / tot, 1),
            "vus_par_a_seul_pct": round(100 * seen["A"] / tot, 1),
            "vus_par_b_seul_pct": round(100 * seen["B"] / tot, 1), "suivi": tr.stats}
    return records, times, cut_times, info


def keep_names(records, folder_a, va, t_shift):
    """Garde les J1..J4 de la video A, pour que les photos et les noms deja choisis sur la page
    restent bons : on prend la correspondance la plus frequente sur tout le match."""
    from scipy.optimize import linear_sum_assignment
    path = Path(folder_a) / "positions.csv"
    if not path.exists():
        return
    real = {int(f): round(float(t) + t_shift, 3) for f, t in zip(va.frames, va.t)}
    old = {}
    with open(path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter=";"):
            t = real.get(int(r["frame"]))
            if t is not None:
                old.setdefault(t, []).append((int(r["slot"]), float(r["x_m"]), float(r["y_m"])))
    votes = np.zeros((4, 4))
    for r in records:
        for s, x, y in old.get(r["t"], ()):
            if math.hypot(x - r["x_m"], y - r["y_m"]) < 1.5:
                votes[r["slot"], s] += 1
    if not votes.any():
        return
    m = dict(zip(*[a.tolist() for a in linear_sum_assignment(-votes)]))
    for r in records:
        r["slot"] = m[r["slot"]]


def fusionner(folder_a, folder_b, out_dir, video_a=None, video_b=None, decalage=None, titre=None):
    """Fusionne deux analyses et ecrit les resultats habituels dans out_dir. Renvoie les stats.
    Leve FusionImpossible si les deux videos ne vont pas ensemble."""
    import padel_tracker as pt
    folder_a, folder_b, out = Path(folder_a), Path(folder_b), Path(out_dir)
    pts_a = pts_b = None
    if decalage is None:
        sa = read_sound(video_a, folder_a / SOUND_FILE)
        sb = read_sound(video_b, folder_b / SOUND_FILE)
        sync = synchronise(sa, sb)
        pts_a, pts_b = sa[1], sb[1]
    else:
        sync = {"pente": 1.0, "decalage_s": float(decalage), "score": None}
    va, vb = Vue(folder_a, pts_a), Vue(folder_b, pts_b)
    records, times, cut_times, info = fuse(va, vb, sync)
    ident = pt.finish_identities(records, cut_times)
    keep_names(records, folder_a, va, info["debut_a_s"])
    for r in records:
        r["joueur"] = pt.PLAYER_NAMES[r["slot"]]
    records.sort(key=lambda r: (r["t"], r["slot"]))
    out.mkdir(parents=True, exist_ok=True)
    meta = {"video": titre or str(folder_a), "fps": va.meta["fps"], "stride": va.meta["stride"],
            "debut_s": va.meta["debut_s"], "images_analysees": len(times), "suivi": info.pop("suivi"),
            "identites": ident,
            "deux_cameras": {**info, "decalage_s": round(sync["decalage_s"], 3),
                             "derive_ms_par_min": round((sync["pente"] - 1) * 60000, 2),
                             "score_son": sync["score"]}}
    return pt.write_outputs(records, times, meta, out)


def main():
    ap = argparse.ArgumentParser(description="Fusion de deux videos du meme match")
    ap.add_argument("dossier_a")
    ap.add_argument("dossier_b")
    ap.add_argument("--video-a")
    ap.add_argument("--video-b")
    ap.add_argument("--decalage", type=float, default=None,
                    help="instant A = instant B + decalage (s), au lieu du calage par le son")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    if a.decalage is None and not (a.video_a and a.video_b):
        ap.error("indique --video-a et --video-b, ou --decalage")
    try:
        stats = fusionner(a.dossier_a, a.dossier_b, a.out, a.video_a, a.video_b, a.decalage)
    except FusionImpossible as e:
        raise SystemExit(f"Fusion impossible : {e}")
    print(json.dumps(stats["meta"]["deux_cameras"], indent=1, ensure_ascii=False))
    for name, p in stats["joueurs"].items():
        print(f"  {name:16s} vu {p['presence_pct']:5.1f} % | {p['distance_m']:7.1f} m")


if __name__ == "__main__":
    main()
