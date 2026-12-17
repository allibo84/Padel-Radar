"""
enrichir_cache.py - ajoute l'apparence ReID et les coupures a un ancien detections.npz.

Les analyses faites avant le 18/12/2026 n'ont dans leur cache que les boites YOLO.
Ce script relit la video aux memes images, calcule les coupures de montage et les
vecteurs d'apparence (1 image analysee sur 6), puis ecrit un nouveau cache. Ensuite :
    python padel_tracker.py --rejouer DOSSIER_SORTIE
donne les noms par l'apparence sans refaire la detection (quelques minutes au lieu d'une heure).

Usage :
    python enrichir_cache.py VIDEO DOSSIER_RESULTATS [--sortie DOSSIER]
Sans --sortie, le cache d'origine est garde sous detections_avant_reid.npz.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

import court_calib as cc
import reid
import tracking as tk
from padel_tracker import EMB_EVERY


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("dossier")
    ap.add_argument("--sortie", default=None)
    a = ap.parse_args()
    src = Path(a.dossier)
    out = Path(a.sortie) if a.sortie else src
    out.mkdir(parents=True, exist_ok=True)
    calib = cc.CourtCalib.from_json(json.loads((src / "calibration.json").read_text(encoding="utf-8")))
    t_arr, frames, per, meta = tk.load_cache(src / "detections.npz")
    if calib.size is None:
        calib.size = (meta["w"], meta["h"])
    model = reid.from_env()
    if model is None:
        sys.exit("ReID indisponible : rien a faire")
    cap = cv2.VideoCapture(a.video)
    cutdet = tk.CutDetector()
    cache = tk.DetectionCache()
    pos = 0
    n_cut = n_emb = 0
    for k, (fi, t, raw) in enumerate(zip(frames, t_arr, per)):
        while pos < fi:
            cap.grab()
            pos += 1
        ok, frame = cap.read()
        pos += 1
        if not ok:
            break
        cut = cutdet.update(frame)
        n_cut += cut
        for d in raw:
            d["emb"] = None
        if not cut and k % EMB_EVERY == 0:
            dets = tk.court_dets(raw, calib)
            if dets:
                for d, e in zip(dets, model.embed(frame, [d["box"] for d in dets])):
                    d["src"]["emb"] = e
                    n_emb += e is not None
        cache.add(int(fi), float(t), raw, cut)
        if k % 2000 == 0:
            print(f"  {k}/{len(t_arr)} images", flush=True)
    if out == src:
        shutil.copyfile(src / "detections.npz", src / "detections_avant_reid.npz")
    else:
        shutil.copyfile(src / "calibration.json", out / "calibration.json")
    cache.save(str(out / "detections.npz"), {"fps": meta["fps"], "stride": meta["stride"],
                                              "debut_s": meta["debut_s"], "w": meta["w"], "h": meta["h"]})
    print(f"Cache enrichi : {out / 'detections.npz'} ({n_emb} apparences, {n_cut} images de coupure)")


if __name__ == "__main__":
    main()
