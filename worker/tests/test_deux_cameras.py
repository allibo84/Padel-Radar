"""
Test de la fusion de deux telephones (deux_cameras.py) sur un match simule.

    python tests/test_deux_cameras.py

Quatre joueurs se deplacent, avec un changement de cote. Deux telephones les filment depuis les
deux fonds (cadrage, joueurs trop petits ou coupes, erreurs de calibration, decalage de 12,4 s).
On compare aux vraies positions : chaque telephone seul, puis la fusion. Deux petites videos
avec du son verifient aussi le calage (ffmpeg necessaire).
"""
import csv
import json
import math
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import court_calib as cc          # noqa: E402
import deux_cameras as dc         # noqa: E402
import padel_tracker as pt        # noqa: E402
import tracking as tk             # noqa: E402

W, H = 1920, 1080
DECALAGE = 12.4
DUREE = 600.0
HZ = 12.0


class Camera:
    """Telephone derriere le fond y = 0, au centre, dans son propre repere."""
    def __init__(self, hauteur, recul=0.4, inclinaison=12.0, champ=75.0):
        f = W / 2 / math.tan(math.radians(champ / 2))
        a = math.radians(inclinaison)
        self.K = np.array([[f, 0, W / 2], [0, f, H / 2], [0, 0, 1]])
        self.R = np.array([[1, 0, 0], [0, -math.sin(a), -math.cos(a)], [0, math.cos(a), -math.sin(a)]])
        self.C = np.array([5.0, -recul, hauteur])

    def project(self, p):
        q = (self.K @ self.R @ (np.asarray(p, float) - self.C).T).T
        return q[:, :2] / q[:, 2:3], q[:, 2]


def parcours(rng):
    """Vraies positions (4, n, 2) : 2 contre 2, changement de cote a mi-match."""
    n = int(DUREE * HZ)
    t = np.arange(n) / HZ
    P = np.zeros((4, n, 2))
    for s in range(4):
        pos = np.array([2.5 if s % 2 == 0 else 7.5, 3.0 if s < 2 else 17.0])
        goal, wait = pos.copy(), 0
        for i in range(n):
            pres = (s < 2) == (t[i] < DUREE / 2)
            if wait <= 0:
                x = rng.uniform(0.6, 4.8) + (5 * (s % 2))
                y = rng.uniform(1.0, 9.0)
                goal, wait = np.array([x if x < 9.4 else 9.4, y if pres else 20 - y]), rng.uniform(1, 4) * HZ
            wait -= 1
            d = goal - pos
            L = np.linalg.norm(d)
            pos = pos + d / max(L, 1e-6) * min(L, 2.8 / HZ)
            P[s, i] = pos
    return t, P


def filmer(cam, t, P, rng, dossier, tenues, tourne):
    """Ecrit detections.npz et calibration.json comme le ferait l'analyse d'une video."""
    dossier.mkdir(parents=True)
    coins, _ = cam.project([[0, 0.8, 0], [10, 0.8, 0], [10, 20, 0], [0, 20, 0]])
    src = (coins + rng.normal(0, 4, (4, 2))).astype(np.float32)      # clics imprecis
    import cv2
    M = cv2.getPerspectiveTransform(src, np.float32([[0, 0.8], [10, 0.8], [10, 20], [0, 20]]))
    calib = cc.CourtCalib(M, size=(W, H))
    (dossier / "calibration.json").write_text(json.dumps(calib.to_json()), encoding="utf-8")
    cache = tk.DetectionCache()
    biais = rng.normal(size=64)
    for i, ti in enumerate(t):
        raw = []
        for s in range(4):
            x, y = P[s, i]
            if tourne:
                x, y = 10 - x, 20 - y
            pts, z = cam.project([[x, y, 0], [x, y, 1.8]])
            if z.min() < 0.3:
                continue
            (fx, fy), (_, hy) = pts
            h = fy - hy
            box = np.array([fx - 0.2 * h, hy, fx + 0.2 * h, fy]) + rng.normal(0, 1.5 + 0.01 * h, 4)
            vu = np.clip(box, 0, [W, H, W, H])
            part = (vu[2] - vu[0]) * (vu[3] - vu[1]) / max((box[2] - box[0]) * (box[3] - box[1]), 1)
            if part < 0.4 or h < 45 or rng.random() < 0.06 + (0.12 if h < 90 else 0):
                continue
            d = {"box": vu, "conf": float(rng.uniform(0.55, 0.9))}
            desc = np.full(tk.DESC_DIM, 0.002) + rng.uniform(0, 0.004, tk.DESC_DIM)
            desc[(3 * s + (1 if tourne else 0)) % 24] += 0.4         # couleur differente par camera
            d["desc"] = (desc / desc.sum()).astype(np.float32)
            if i % 6 == 0:
                e = tenues[s] + 1.5 * biais + rng.normal(0, 0.6, 64)
                d["emb"] = (e / np.linalg.norm(e)).astype(np.float32)
            raw.append(d)
        cache.add(i, ti, raw)
    cache.save(dossier / "detections.npz", {"fps": HZ, "stride": 1, "debut_s": 0, "w": W, "h": H})


def mesurer(dossier, t, P, tourne=False, t0=0.0):
    """Presence, erreur de position, bon joueur et erreur sur la distance parcourue."""
    vus, err, noms = 0, [], np.zeros((4, 4))
    lignes = []
    with open(dossier / "positions.csv", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f, delimiter=";"):
            i = int(round((float(r["t"]) - t0) * HZ))
            if 0 <= i < len(t):
                x, y = float(r["x_m"]), float(r["y_m"])
                if tourne:
                    x, y = 10 - x, 20 - y
                d = np.hypot(P[:, i, 0] - x, P[:, i, 1] - y)
                s = int(d.argmin())
                noms[int(r["slot"]), s] += 1
                err.append(d[s])
                lignes.append(r)
    from scipy.optimize import linear_sum_assignment
    a, b = linear_sum_assignment(-noms)
    st = json.loads((dossier / "stats.json").read_text(encoding="utf-8"))["joueurs"]
    dist = np.array([p["distance_m"] for p in st.values()])[a]
    vraie = np.linalg.norm(np.diff(P, axis=1), axis=2).sum(1)[b]
    return {"presence": 100 * len(lignes) / (4 * len(t)), "erreur_m": float(np.median(err)),
            "bon_nom": 100 * noms[a, b].sum() / noms.sum(), "p90_m": float(np.percentile(err, 90)),
            "distance": 100 * float(np.mean(dist / vraie))}


def scenario(nom, hauteur, inclinaison, graine):
    rng = np.random.default_rng(graine)
    t, P = parcours(rng)
    tenues = rng.normal(size=(4, 64))
    cam = Camera(hauteur, inclinaison=inclinaison)
    with tempfile.TemporaryDirectory() as tmp:
        A, B, F = Path(tmp) / "A", Path(tmp) / "B", Path(tmp) / "F"
        filmer(cam, t, P, rng, A, tenues, False)
        k = int(DECALAGE * HZ)                    # B demarre plus tard
        filmer(cam, t[:-k], P[:, k:], rng, B, tenues, True)
        for d in (A, B):
            pt.replay(d, out_dir=d)
        dec = k / HZ
        dc.fusionner(A, B, F, decalage=dec)
        res = {"A seul": mesurer(A, t, P), "B seul": mesurer(B, t[:-k], P[:, k:], True),
               "fusion": mesurer(F, t, P)}
        try:
            dc.fusionner(A, A, F, decalage=0.0)
            sys.exit("deux telephones du meme cote : la fusion aurait du etre refusee")
        except dc.FusionImpossible as e:
            print(f"  refus attendu : {e}")
        try:                                       # mauvais calage : les positions se contredisent
            dc.fusionner(A, B, F, decalage=dec + 60)
            print("  ! mauvais calage accepte")
        except dc.FusionImpossible as e:
            print(f"  refus attendu : {e}")
    print(nom)
    for k_, m in res.items():
        print(f"  {k_:8s} vus {m['presence']:5.1f} % | erreur {m['erreur_m']:.2f} m (90 % sous {m['p90_m']:.2f}) "
              f"| bon nom {m['bon_nom']:5.1f} % | distance {m['distance']:5.1f} % de la vraie")
    f = res["fusion"]
    assert f["presence"] >= max(res["A seul"]["presence"], res["B seul"]["presence"])
    assert f["erreur_m"] <= (res["A seul"]["erreur_m"] + res["B seul"]["erreur_m"]) / 2
    assert f["p90_m"] <= min(res["A seul"]["p90_m"], res["B seul"]["p90_m"])
    assert f["bon_nom"] > 95
    return res


def test_son():
    """Deux vraies petites videos : B demarre 7,25 s apres A et saute des images."""
    rng = np.random.default_rng(3)
    sr, n = 48000, 90
    son = rng.normal(0, 0.01, sr * n)
    for ti in np.cumsum(rng.uniform(0.4, 2.0, 200)):
        i = int(ti * sr)
        if i + 2400 < len(son):
            son[i:i + 2400] += rng.normal(0, 0.4, 2400) * np.exp(-np.arange(2400) / 500)
    with tempfile.TemporaryDirectory() as tmp:
        videos = []
        for nom, debut in (("a", 0.0), ("b", 7.25)):
            x = son[int(debut * sr):] + rng.normal(0, 0.02, len(son) - int(debut * sr))
            with wave.open(f"{tmp}/{nom}.wav", "wb") as w:
                w.setparams((1, 2, sr, 0, "NONE", ""))
                w.writeframes((np.clip(x, -1, 1) * 32000).astype(np.int16).tobytes())
            vf = "select='not(between(t,20,23))'" if nom == "b" else "null"     # images manquantes
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=64x36:r=30",
                            "-i", f"{tmp}/{nom}.wav", "-vf", vf, "-fps_mode", "vfr", "-shortest",
                            f"{tmp}/{nom}.mp4"], check=True)
            videos.append(dc.read_sound(f"{tmp}/{nom}.mp4", f"{tmp}/{nom}.npz"))
        s = dc.synchronise(*videos)
        print(f"calage par le son : {s}")
        assert abs(s["decalage_s"] - 7.25) < 0.03
        trou = np.diff(videos[1][1]).max()
        assert trou > 2.9, "les instants reels des images ne sont pas lus"


ESSAIS = {
    "son": test_son,
    "haut": lambda: scenario("Telephones en hauteur (2,7 m)", 2.7, 14, 1),
    "bas": lambda: scenario("Telephones bas (1,2 m)", 1.2, 3, 2),
}

if __name__ == "__main__":
    for nom_ in sys.argv[1:] or ESSAIS:            # ex. : test_deux_cameras.py son haut
        ESSAIS[nom_]()
    print("OK")
