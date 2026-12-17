#!/usr/bin/env python3
"""
padel_tracker.py - MVP d'analyse de match de padel filme au telephone.

Ce que fait le script :
  1. Calibration guidee (court_calib.py) : tu cliques les reperes visibles du sol (coins,
     lignes de service, T, pieds du filet...) et, en option, des points le long des lignes ;
     correction automatique des grands-angles (AIBall). Sauvegardee dans calibration.json
     (reutilisable pour les videos filmees au meme endroit) + controle visuel calib_check.jpg.
  2. Detection des joueurs image par image (YOLO, classe "personne").
  3. Projection des pieds de chaque joueur sur un plan du terrain en metres (homographie).
  4. Suivi des 4 joueurs (J1..J4) par proximite, robuste aux pertes momentanees.
  5. Sorties dans le dossier de resultats :
       - positions.csv   : position de chaque joueur (en metres) a chaque instant analyse
       - stats.json      : distance parcourue, vitesse max, temps par zone (volee / transition / fond),
                           ecarts entre partenaires, temps alignes, temps au filet ensemble...
       - heatmaps.png    : carte de chaleur de chaque joueur sur le terrain
       - rapport.html    : rapport lisible avec les stats et les cartes
       - annotee.mp4     : (option --annotate) video avec les joueurs encadres + mini-terrain

Installation (une fois) :
    pip install ultralytics opencv-python scipy matplotlib
    (pour utiliser la RTX : installer PyTorch avec CUDA depuis pytorch.org avant ultralytics)

Utilisation :
    python padel_tracker.py match.mp4
    python padel_tracker.py match.mp4 --annotate --stride 2
    python padel_tracker.py match.mp4 --calib calib_club.json      # reutiliser une calibration
    python padel_tracker.py match.mp4 --max-seconds 60              # test rapide sur 1 minute

Conventions du terrain (vu depuis le telephone, place derriere la vitre du fond) :
    x : 0 -> 10 m de gauche a droite
    y : 0 -> 20 m du fond cote camera vers le fond oppose ; filet a y = 10 m
    Equipe A = cote camera au debut, Equipe B = cote oppose au debut.
"""

import argparse
import csv
import html
import json
import math
import sys
from pathlib import Path

import low_impact
low_impact.apply()   # priorite basse + threads limites (PC utilisable pendant l'analyse)

import cv2
import numpy as np

import court_calib as cc
import tracking as tk

# --------------------------------------------------------------------------- #
# Parametres
# --------------------------------------------------------------------------- #
COURT_W = 10.0          # largeur (m)
COURT_L = 20.0          # longueur (m)
NET_Y = 10.0            # position du filet (m)
SERVICE_DIST = 6.95     # distance filet -> ligne de service (m)

ZONE_VOLEE_MAX = 4.0        # < 4 m du filet  = volee
ZONE_TRANSITION_MAX = 7.0   # 4 a 7 m         = transition, au-dela = fond

ANALYSE_HZ = 12.4      # images analysees par seconde quand --stride 0 (auto)
EMB_EVERY = 6          # apparence ReID calculee 1 image analysee sur 6 (~2 par seconde)
MAX_SPEED = 8.0         # m/s, au-dela un deplacement est considere comme une erreur
ALIGN_DEPTH = 1.5       # partenaires "alignes" si moins de 1.5 m d'ecart en profondeur

PLAYER_NAMES = ["J1 (A, gauche)", "J2 (A, droite)", "J3 (B, gauche)", "J4 (B, droite)"]
PLAYER_COLORS_BGR = [(0, 200, 255), (0, 120, 255), (255, 200, 0), (255, 90, 0)]
PLAYER_COLORS_HEX = ["#ffc800", "#ff7800", "#00c8ff", "#005aff"]

COURT_CORNERS_M = np.array(
    [[0, 0], [COURT_W, 0], [COURT_W, COURT_L], [0, COURT_L]], dtype=np.float32
)
CORNER_LABELS = [
    "coin PROCHE gauche",
    "coin PROCHE droit",
    "coin LOIN droit",
    "coin LOIN gauche",
]


# --------------------------------------------------------------------------- #
# Calibration
# --------------------------------------------------------------------------- #
def calibration_frame(cap, start_frame):
    """Image utilisee pour la calibration : celle du debut, ou la premiere image claire
    si le debut est presque noir (fondu d'entree, ex. videos AIBall), au plus 60 s plus loin."""
    cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    ok, frame = cap.read()
    if not ok:
        return None
    if float(frame.mean()) < 15:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        step = max(1, int(fps / 2))
        for f_idx in range(start_frame + step, start_frame + int(60 * fps) + 1, step):
            cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
            ok2, frame2 = cap.read()
            if not ok2:
                break
            if float(frame2.mean()) >= 15:
                print(f"Image de calibration prise a {f_idx / fps:.1f} s (debut trop sombre)")
                return frame2
    return frame


def load_or_create_calibration(cap, calib_path, start_frame, clics_path=None, reprendre=None):
    """Retourne (CourtCalib, rapport ou None). Relit un calibration.json (v1 a 4 coins
    ou v2), sinon ouvre la calibration guidee et l'enregistre.
    clics_path : sauvegarde des clics apres chaque action (reprise si la fenetre se ferme).
    reprendre : True = reprendre les clics enregistres sans demander, None = demander."""
    if calib_path and Path(calib_path).exists():
        data = json.loads(Path(calib_path).read_text(encoding="utf-8"))
        print(f"Calibration chargee : {calib_path} (format v{data.get('version', 1)})")
        report = data if int(data.get("version", 1)) >= 2 and "erreur_m" in data else None
        return cc.CourtCalib.from_json(data), report

    frame = calibration_frame(cap, start_frame)
    if frame is None:
        sys.exit("Impossible de lire la video pour la calibration.")
    resume = None
    if clics_path and Path(clics_path).exists():
        try:
            old = json.loads(Path(clics_path).read_text(encoding="utf-8"))
            n = len(old.get("points", [])) + sum(len(l["px"]) for l in old.get("lignes", []))
        except Exception:
            old, n = None, 0
        if old and n:
            if reprendre is None:
                try:
                    rep = input(f"Des clics precedents existent ({n} clics). "
                                f"Les reprendre ? (O/N, Entree = O) : ").strip().lower()
                except EOFError:
                    rep = "o"
                reprendre = rep in ("", "o", "oui", "y", "yes")
            if reprendre:
                resume = old
    calib, report = cc.calibrate_interactive(frame, save_path=clics_path, resume=resume)
    if calib_path:
        Path(calib_path).write_text(json.dumps(calib.to_json(report), indent=2, ensure_ascii=False),
                                    encoding="utf-8")
        print(f"Calibration sauvegardee : {calib_path}")
    return calib, report


def to_court(H, pts_px):
    pts = np.asarray(pts_px, dtype=np.float32).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(pts, H).reshape(-1, 2)


# --------------------------------------------------------------------------- #
# Suivi des 4 joueurs
# --------------------------------------------------------------------------- #
class PlayerSlots:
    """Associe les detections aux 4 joueurs par proximite (algorithme hongrois)."""

    def __init__(self, n=4, max_speed=MAX_SPEED):
        self.n = n
        self.max_speed = max_speed
        self.last = [None] * n      # derniere position connue (x, y) en metres
        self.last_t = [None] * n
        self.ready = False

    def _init(self, dets, t):
        # 2 detections les plus proches de la camera = equipe A, les 2 autres = equipe B
        dets = sorted(dets, key=lambda d: d["y"])[:4]
        near = sorted(dets[:2], key=lambda d: d["x"])
        far = sorted(dets[2:], key=lambda d: d["x"])
        assigned = [None] * self.n
        for slot, d in enumerate(near + far):
            self.last[slot] = (d["x"], d["y"])
            self.last_t[slot] = t
            assigned[slot] = d
        self.ready = True
        return assigned

    def update(self, dets, t):
        if not self.ready:
            # on attend une image ou les 4 joueurs sont visibles,
            # 2 de chaque cote du filet
            near = [d for d in dets if d["y"] < NET_Y]
            far = [d for d in dets if d["y"] >= NET_Y]
            if len(near) >= 2 and len(far) >= 2:
                near = sorted(near, key=lambda d: -d["conf"])[:2]
                far = sorted(far, key=lambda d: -d["conf"])[:2]
                return self._init(near + far, t)
            return [None] * self.n

        assigned = [None] * self.n
        if not dets:
            return assigned

        from scipy.optimize import linear_sum_assignment

        big = 1e6
        cost = np.full((self.n, len(dets)), big)
        for s in range(self.n):
            lx, ly = self.last[s]
            dt = max(t - self.last_t[s], 1e-3)
            allowed = min(self.max_speed * dt + 1.0, 8.0)
            for j, d in enumerate(dets):
                dist = math.hypot(d["x"] - lx, d["y"] - ly)
                if dist <= allowed:
                    cost[s, j] = dist
        rows, cols = linear_sum_assignment(cost)
        for s, j in zip(rows, cols):
            if cost[s, j] < big:
                d = dets[j]
                assigned[s] = d
                self.last[s] = (d["x"], d["y"])
                self.last_t[s] = t
        return assigned


# --------------------------------------------------------------------------- #
# Traitement de la video
# --------------------------------------------------------------------------- #
def draw_minimap(frame, positions, size_h=260):
    """Dessine un mini-terrain en bas a droite de l'image."""
    scale = size_h / COURT_L
    mw, mh = int(COURT_W * scale), int(COURT_L * scale)
    pad = 15
    h, w = frame.shape[:2]
    x0, y0 = w - mw - pad, h - mh - pad
    overlay = frame.copy()
    cv2.rectangle(overlay, (x0 - 5, y0 - 5), (x0 + mw + 5, y0 + mh + 5), (40, 90, 40), -1)
    cv2.addWeighted(overlay, 0.7, frame, 0.3, 0, frame)
    cv2.rectangle(frame, (x0, y0), (x0 + mw, y0 + mh), (255, 255, 255), 1)

    def m2p(x, y):  # y = 0 (cote camera) en bas de la minimap
        return int(x0 + x * scale), int(y0 + (COURT_L - y) * scale)

    cv2.line(frame, m2p(0, NET_Y), m2p(COURT_W, NET_Y), (255, 255, 255), 2)
    for yy in (NET_Y - SERVICE_DIST, NET_Y + SERVICE_DIST):
        cv2.line(frame, m2p(0, yy), m2p(COURT_W, yy), (220, 220, 220), 1)
    cv2.line(frame, m2p(COURT_W / 2, NET_Y - SERVICE_DIST),
             m2p(COURT_W / 2, NET_Y + SERVICE_DIST), (220, 220, 220), 1)
    for s, pos in enumerate(positions):
        if pos is not None:
            cv2.circle(frame, m2p(*pos), 6, PLAYER_COLORS_BGR[s], -1)


def _iou(a, b):
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


def collect_thumbs(thumbs, frame, assigned, dets, tracker=None, t=None):
    """Garde, pour chaque joueur, l'image ou il est le mieux visible : grande boite,
    confiance elevee, aucune autre personne qui le chevauche, pas coupe par le bord.
    Avec le suivi : seulement quand la piste est stable (pas de saut/reprise depuis 3 s)
    et que la tenue ressemble a celle memorisee pour ce joueur (evite qu'un joueur
    proche, tres grand a l'image, soit pris pour la vignette d'un autre)."""
    h, w = frame.shape[:2]
    for s, d in enumerate(assigned):
        if d is None:
            continue
        if tracker is not None and t is not None:
            if t - tracker.jump_t[s] < 3.0 or tracker.hist[s] is None:
                continue
            if tk.color_dist(tracker.hist[s], d.get("desc")) > 0.25:
                continue
        b = d["box"]
        bw, bh = b[2] - b[0], b[3] - b[1]
        if bh < 40 or b[0] < 3 or b[1] < 3 or b[2] > w - 3 or b[3] > h - 3:
            continue
        if any(o["box"] is not b and _iou(b, o["box"]) > 0.02 for o in dets):
            continue
        score = bh * min(bw, bh) * d["conf"] ** 2
        if thumbs[s] is not None and thumbs[s][0] >= score:
            continue
        mx, my = 0.25 * bw, 0.12 * bh
        x1, y1 = int(max(0, b[0] - mx)), int(max(0, b[1] - my))
        x2, y2 = int(min(w, b[2] + mx)), int(min(h, b[3] + my))
        thumbs[s] = (score, frame[y1:y2, x1:x2].copy())


def _crop(frame, b):
    h, w = frame.shape[:2]
    bw, bh = b[2] - b[0], b[3] - b[1]
    mx, my = 0.25 * bw, 0.12 * bh
    x1, y1 = int(max(0, b[0] - mx)), int(max(0, b[1] - my))
    x2, y2 = int(min(w, b[2] + mx)), int(min(h, b[3] + my))
    return frame[y1:y2, x1:x2].copy()


def collect_group(best, frame, assigned, dets, tracker, t):
    """Meilleure image ou les 4 joueurs sont visibles ensemble, suivis de facon stable,
    sans chevauchement ni coupure : les 4 vignettes viennent alors de la MEME image,
    donc de 4 personnes differentes a coup sur."""
    h, w = frame.shape[:2]
    if any(d is None for d in assigned):
        return
    side = [d["y"] < tk.NET_Y for d in assigned]     # 2 contre 2, partenaires ensemble
    if not (side[0] == side[1] and side[2] == side[3] and side[0] != side[2]):
        return
    if min(abs(d["y"] - tk.NET_Y) for d in assigned) < 1.0:   # pas pendant un croisement au filet
        return
    sizes = []
    for s, d in enumerate(assigned):
        b = d["box"]
        if t - tracker.jump_t[s] < 3.0 or d.get("overlap") or d.get("cut"):
            return
        if b[0] < 3 or b[1] < 3 or b[2] > w - 3 or b[3] > h - 3:
            return
        if any(o["box"] is not b and _iou(b, o["box"]) > 0.02 for o in dets):
            return
        sizes.append(b[3] - b[1])
    score = min(sizes)
    if best[0] is None or score > best[0]:
        best[0] = score
        best[1] = [_crop(frame, d["box"]) for d in assigned]
        best[2] = t


def save_thumbs(thumbs, out_dir, height=200):
    """joueur_1.jpg ... joueur_4.jpg (~200 px de haut) dans le dossier de resultats."""
    saved = []
    for s, item in enumerate(thumbs):
        if item is None:
            continue
        crop = item[1]
        sc = height / crop.shape[0]
        img = cv2.resize(crop, None, fx=sc, fy=sc,
                         interpolation=cv2.INTER_AREA if sc < 1 else cv2.INTER_CUBIC)
        p = Path(out_dir) / f"joueur_{s + 1}.jpg"
        cv2.imwrite(str(p), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
        saved.append(p)
    return saved


def process_video(args, corners_px=None, progress_cb=None):
    """corners_px : coins deja connus (pixels) -> pas de calibration interactive.
    progress_cb(fraction) : appele regulierement pendant l'analyse."""
    from ultralytics import YOLO

    cap = cv2.VideoCapture(args.video)
    if not cap.isOpened():
        sys.exit(f"Impossible d'ouvrir la video : {args.video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    start_frame = int(args.start * fps)
    end_frame = total if args.max_seconds is None else min(
        total or 10**9, start_frame + int(args.max_seconds * fps))

    report = None
    if corners_px is None:
        calib_path = args.calib or str(Path(args.out) / "calibration.json")
        calib, report = load_or_create_calibration(
            cap, calib_path, start_frame, clics_path=str(Path(args.out) / "calib_clics.json"),
            reprendre=True if getattr(args, "reprendre_clics", False) else None)
    elif isinstance(corners_px, dict):  # calibration v2 venant de la page web (worker)
        vw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or int(corners_px.get("image_w") or 0)
        vh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or int(corners_px.get("image_h") or 0)
        calib, report = cc.fit_from_web(corners_px, (vw, vh))
        (Path(args.out) / "calibration.json").write_text(
            json.dumps(calib.to_json(report), indent=2, ensure_ascii=False), encoding="utf-8")
    else:  # 4 coins en pixels (page web v1) : ancien modele
        calib = cc.CourtCalib.from_corners(corners_px)
    own = Path(args.out) / "calibration.json"   # copie dans les resultats (rejeu, archive)
    if corners_px is None and not own.exists() and Path(calib_path).exists():
        import shutil
        shutil.copyfile(calib_path, own)
    if report:
        print(cc.error_summary(report))
        print("Controle visuel : calib_check.jpg dans le dossier de resultats")
    try:  # controle visuel : lignes du terrain reprojetees sur l'image
        chk = calibration_frame(cap, start_frame)
        if chk is not None:
            if calib.size is None:
                calib.size = (chk.shape[1], chk.shape[0])
            cv2.imwrite(str(Path(args.out) / "calib_check.jpg"), cc.draw_check(chk, calib, report))
    except Exception as e:
        print(f"calib_check.jpg non cree : {e}")
    court_lines_px = calib.court_polylines()

    model = YOLO(args.model)
    vid_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    vid_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    slots = tk.PlayerTracker(calib=calib, frame_h=vid_h)
    cache = tk.DetectionCache()
    cutdet = tk.CutDetector()
    cut_times = []
    import reid as _reid
    reid_model = _reid.from_env()           # actif si osnet_x0_25_msmt17.pt est present
    want_thumbs = bool(getattr(args, "vignettes", False))
    thumbs = [None] * 4
    thumbs_secours = [None] * 4    # sans exigence de stabilite, si rien de mieux
    groupe = [None, None, None]    # (taille min, 4 recadrages, instant) : meme image
    writer = None
    records, sample_times = [], []

    cap.set(cv2.CAP_PROP_POS_FRAMES, start_frame)
    frame_idx = start_frame
    if not args.stride or int(args.stride) <= 0:   # auto : ~12 images analysees par seconde
        args.stride = max(1, int(round(fps / ANALYSE_HZ)))
    args.stride = int(args.stride)
    print(f"Video {fps:.2f} i/s -> 1 image sur {args.stride} analysee ({fps / args.stride:.1f} par s)")
    n_to_do = max(1, (end_frame - start_frame) // args.stride)
    done = 0

    while frame_idx < end_frame:
        if (frame_idx - start_frame) % args.stride != 0:
            if not cap.grab():          # image sautee : decodee mais pas convertie (3x plus rapide)
                break
            frame_idx += 1
            continue
        ok, frame = cap.read()
        if not ok:
            break
        t = frame_idx / fps
        sample_times.append(t)

        res = model.predict(frame, classes=[0], conf=args.conf, imgsz=args.imgsz,
                            verbose=False, device=args.device)[0]
        raw = []
        if res.boxes is not None and len(res.boxes):
            boxes = res.boxes.xyxy.cpu().numpy()
            confs = res.boxes.conf.cpu().numpy()
            for b, c in zip(boxes, confs):
                raw.append({"box": b.astype(np.float64), "conf": float(c),
                            "desc": tk.descriptor(frame, b)})
        cut = cutdet.update(frame)              # coupure de montage / fondu au noir
        if cut:
            cut_times.append(t)
        # on garde les personnes dont les pieds sont sur le terrain (+ petite marge)
        dets = tk.court_dets(raw, calib)
        if reid_model is not None and dets and not cut and done % EMB_EVERY == 0:
            for d, e in zip(dets, reid_model.embed(frame, [d["box"] for d in dets])):
                d["emb"] = e
                d["src"]["emb"] = e             # garde dans le cache (rejeu)
        cache.add(frame_idx, t, raw, cut)

        assigned = slots.update(dets, t, cut=cut)
        if want_thumbs:
            collect_thumbs(thumbs, frame, assigned, dets, slots, t)
            collect_thumbs(thumbs_secours, frame, assigned, dets)
            collect_group(groupe, frame, assigned, dets, slots, t)
        for s, d in enumerate(assigned):
            if d is not None:
                records.append({
                    "frame": frame_idx, "t": round(t, 3), "slot": s,
                    "joueur": PLAYER_NAMES[s],
                    "x_m": round(d["x"], 3), "y_m": round(d["y"], 3),
                    "px": round(float(d["px"][0]), 1), "py": round(float(d["px"][1]), 1),
                    "conf": round(d["conf"], 3), "pieds": d.get("pieds", 0),
                    "emb": d.get("emb"),
                })

        if args.annotate:
            if writer is None:
                h, w = frame.shape[:2]
                writer = cv2.VideoWriter(str(Path(args.out) / "annotee.mp4"),
                                         cv2.VideoWriter_fourcc(*"mp4v"),
                                         fps / args.stride, (w, h))
            for pts, _color in court_lines_px:
                cv2.polylines(frame, [pts], False, (0, 255, 0), 2)
            for s, d in enumerate(assigned):
                if d is None:
                    continue
                x1, y1, x2, y2 = map(int, d["box"])
                cv2.rectangle(frame, (x1, y1), (x2, y2), PLAYER_COLORS_BGR[s], 3)
                cv2.putText(frame, f"J{s + 1}", (x1, y1 - 8),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.9, PLAYER_COLORS_BGR[s], 2)
            draw_minimap(frame, [(d["x"], d["y"]) if d else None for d in assigned])
            writer.write(frame)

        done += 1
        if progress_cb and done % 50 == 0:
            progress_cb(min(done / n_to_do, 1.0))
        if done % 50 == 0:
            pct = 100 * done / n_to_do if total else 0
            print(f"  {done} images analysees ({pct:.0f} %) - t = {t:.0f} s", flush=True)
        frame_idx += 1

    cap.release()
    if writer:
        writer.release()
    # noms definitifs par l'apparence (coupures, changements de cote, joueurs repris)
    t_groupe = round(groupe[2], 3) if groupe[1] is not None else None
    avant = {id(r): r["slot"] for r in records if t_groupe is not None and r["t"] == t_groupe}
    ident = finish_identities(records, cut_times)
    if want_thumbs:
        if groupe[1] is not None:      # 4 personnes differentes garanties
            print(f"Vignettes : image commune a {groupe[2]:.1f} s (plus petit joueur {groupe[0]:.0f} px)")
            ordre = list(groupe[1])
            apres = {avant[id(r)]: r["slot"] for r in records if id(r) in avant}
            if sorted(apres) == [0, 1, 2, 3] and sorted(apres.values()) == [0, 1, 2, 3]:
                for old, new in apres.items():
                    ordre[new] = groupe[1][old]
            save_thumbs([(0, c) for c in ordre], args.out)
        else:
            save_thumbs([a if a is not None else b for a, b in zip(thumbs, thumbs_secours)], args.out)
    meta = {"video": str(args.video), "fps": fps, "stride": args.stride,
            "debut_s": args.start, "images_analysees": len(sample_times),
            "suivi": slots.stats, "identites": ident}
    try:  # cache pour rejouer le suivi sans refaire l'analyse video
        cache.save(str(Path(args.out) / "detections.npz"),
                   {"fps": fps, "stride": args.stride, "debut_s": args.start, "w": vid_w, "h": vid_h})
    except Exception as e:
        print(f"detections.npz non cree : {e}")
    return records, sample_times, meta


# --------------------------------------------------------------------------- #
# Analyse des donnees
# --------------------------------------------------------------------------- #
def _rolling_nanmedian(a, w):
    """Mediane glissante qui ignore les trous (NaN) ; lisse le bruit de detection."""
    out = np.full_like(a, np.nan)
    half = w // 2
    for i in range(len(a)):
        if np.isnan(a[i]):
            continue
        out[i] = np.nanmedian(a[max(0, i - half): i + half + 1])
    return out


def build_tracks(records, sample_times, smooth_s=0.3):
    times = np.array(sample_times, dtype=float)
    index = {round(t, 3): i for i, t in enumerate(times)}
    P = np.full((4, len(times), 2), np.nan)
    D = np.zeros((4, len(times)), dtype=bool)     # position douteuse (pieds coupes)
    for r in records:
        i = index.get(round(r["t"], 3))
        if i is not None:
            P[r["slot"], i] = (r["x_m"], r["y_m"])
            D[r["slot"], i] = int(r.get("pieds", 0) or 0) == 2
    if len(times) > 1:
        step = float(np.median(np.diff(times)))
        w = max(3, int(round(smooth_s / step)) | 1)
        for s in range(4):
            for k in range(2):
                P[s, :, k] = _rolling_nanmedian(P[s, :, k], w)
    return times, P, D


PAUSE_SPEED = 0.6     # m/s : en dessous (moyenne des joueurs), personne ne joue vraiment
PAUSE_MIN_S = 8.0     # duree minimale d'une pause


def detect_pauses(times, P):
    """True pour les instants de pause (entre les points, changements de cote...)."""
    n = len(times)
    if n < 3:
        return np.zeros(n, dtype=bool)
    step = float(np.median(np.diff(times)))
    k = max(1, int(round(1.0 / step)))
    sp = np.full((4, n), np.nan)
    for s in range(4):
        d = np.hypot(P[s, k:, 0] - P[s, :-k, 0], P[s, k:, 1] - P[s, :-k, 1]) / (times[k:] - times[:-k])
        sp[s, :-k] = np.where(d <= MAX_SPEED, d, np.nan)
    import warnings
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        act = np.nanmean(sp, axis=0)
    w = max(3, int(round(4.0 / step)) | 1)        # moyenne glissante sur 4 s
    a = np.nan_to_num(act, nan=0.0)
    cnt = np.convolve(~np.isnan(act), np.ones(w), "same")
    smooth = np.convolve(a, np.ones(w), "same") / np.maximum(cnt, 1)
    low = (smooth < PAUSE_SPEED) | (cnt == 0)
    pause = np.zeros(n, dtype=bool)
    i = 0
    while i < n:
        if low[i]:
            j = i
            while j < n and low[j]:
                j += 1
            if times[j - 1] - times[i] >= PAUSE_MIN_S:
                pause[i:j] = True
            i = j
        else:
            i += 1
    return pause


def analyse(times, P, D=None):
    n = len(times)
    duration = float(times[-1] - times[0]) if n > 1 else 0.0
    if D is None:
        D = np.zeros((4, n), dtype=bool)
    pause = detect_pauses(times, P)
    play = ~pause
    step = float(np.median(np.diff(times))) if n > 1 else 0.0
    play_s = float(play.sum()) * step
    players = {}
    for s in range(4):
        xy = P[s]
        valid = ~np.isnan(xy[:, 0])
        nv = int(valid.sum())
        dist = 0.0
        for i in range(n - 1):
            if valid[i] and valid[i + 1] and play[i] and play[i + 1]:
                d = float(np.hypot(*(xy[i + 1] - xy[i])))
                dt = times[i + 1] - times[i]
                if dt > 0 and d / dt <= MAX_SPEED:
                    dist += d
        speeds = []
        for i in range(n):
            if not valid[i] or not play[i]:
                continue
            j = int(np.searchsorted(times, times[i] + 1.0))
            if j < n and valid[j] and play[j] and times[j] - times[i] <= 1.5:
                v = float(np.hypot(*(xy[j] - xy[i]))) / (times[j] - times[i])
                if v <= MAX_SPEED:
                    speeds.append(v)
        # pointe = 99e centile (une erreur de suivi isolee ne fait plus la vitesse max)
        vmax = float(np.percentile(speeds, 99)) if speeds else 0.0
        vmax_raw = max(speeds) if speeds else 0.0
        zmask = valid & play & ~D[s]
        nz = int(zmask.sum())
        if nz:
            dn = np.abs(xy[zmask, 1] - NET_Y)
            zones = {
                "volee": round(100 * float(np.mean(dn < ZONE_VOLEE_MAX)), 1),
                "transition": round(100 * float(np.mean(
                    (dn >= ZONE_VOLEE_MAX) & (dn < ZONE_TRANSITION_MAX))), 1),
                "fond": round(100 * float(np.mean(dn >= ZONE_TRANSITION_MAX)), 1),
            }
            dist_filet = round(float(np.mean(dn)), 2)
        else:
            zones, dist_filet = {"volee": 0, "transition": 0, "fond": 0}, None
        present_min = int((valid & play).sum()) * step / 60 if n else 0
        players[PLAYER_NAMES[s]] = {
            "presence_pct": round(100 * nv / n, 1) if n else 0,
            "distance_m": round(dist, 1),
            "distance_par_min_m": round(dist / present_min, 1) if present_min > 0 else None,
            "vitesse_max_kmh": round(vmax * 3.6, 1),
            "vitesse_max_brute_kmh": round(vmax_raw * 3.6, 1),
            "positions_douteuses_pct": round(100 * float((valid & D[s]).sum()) / nv, 1) if nv else 0,
            "distance_moyenne_au_filet_m": dist_filet,
            "zones_pct": zones,
        }

    teams = {}
    for name, (a, b) in (("Equipe A (J1+J2)", (0, 1)), ("Equipe B (J3+J4)", (2, 3))):
        pa, pb = P[a], P[b]
        ok = ~np.isnan(pa[:, 0]) & ~np.isnan(pb[:, 0]) & play
        same_half = np.sign(pa[:, 1] - NET_Y) == np.sign(pb[:, 1] - NET_Y)
        m = ok & same_half
        if m.sum() == 0:
            teams[name] = {"echantillons": 0}
            continue
        lat = np.abs(pa[m, 0] - pb[m, 0])
        dep = np.abs(pa[m, 1] - pb[m, 1])
        both_net = (np.abs(pa[m, 1] - NET_Y) < ZONE_VOLEE_MAX) & \
                   (np.abs(pb[m, 1] - NET_Y) < ZONE_VOLEE_MAX)
        teams[name] = {
            "ecart_lateral_moyen_m": round(float(lat.mean()), 2),
            "ecart_profondeur_moyen_m": round(float(dep.mean()), 2),
            "temps_alignes_pct": round(100 * float(np.mean(dep < ALIGN_DEPTH)), 1),
            "temps_au_filet_ensemble_pct": round(100 * float(both_net.mean()), 1),
            "echantillons": int(m.sum()),
        }
    return {"duree_analysee_s": round(duration, 1), "temps_de_jeu_s": round(play_s, 1),
            "pauses_s": round(max(0.0, duration - play_s), 1), "joueurs": players, "equipes": teams}


# --------------------------------------------------------------------------- #
# Sorties
# --------------------------------------------------------------------------- #
def draw_court(ax):
    ax.add_patch(__import__("matplotlib.patches", fromlist=["Rectangle"]).Rectangle(
        (0, 0), COURT_W, COURT_L, fill=False, lw=2, color="white"))
    ax.plot([0, COURT_W], [NET_Y, NET_Y], color="white", lw=3)
    for yy in (NET_Y - SERVICE_DIST, NET_Y + SERVICE_DIST):
        ax.plot([0, COURT_W], [yy, yy], color="white", lw=1)
    ax.plot([COURT_W / 2] * 2, [NET_Y - SERVICE_DIST, NET_Y + SERVICE_DIST], color="white", lw=1)
    ax.set_xlim(-0.5, COURT_W + 0.5)
    ax.set_ylim(-0.5, COURT_L + 0.5)
    ax.set_aspect("equal")
    ax.set_xticks([])
    ax.set_yticks([])
    ax.set_facecolor("#2f6b3a")


def save_heatmaps(P, path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(1, 4, figsize=(14, 7.5))
    for s, ax in enumerate(axes):
        xy = P[s][~np.isnan(P[s][:, 0])]
        draw_court(ax)
        if len(xy):
            hist, xe, ye = np.histogram2d(xy[:, 0], xy[:, 1], bins=[20, 40],
                                          range=[[0, COURT_W], [0, COURT_L]])
            hist = cv2.GaussianBlur(hist.astype(np.float32), (5, 5), 0)
            hist = np.ma.masked_where(hist <= hist.max() * 0.02, hist)
            ax.imshow(hist.T, origin="lower", extent=[0, COURT_W, 0, COURT_L],
                      cmap="inferno", alpha=0.85, aspect="auto")
        ax.set_title(PLAYER_NAMES[s], color=PLAYER_COLORS_HEX[s], fontsize=12, fontweight="bold")
        draw_court(ax)  # redessine les lignes par-dessus
        ax.text(COURT_W / 2, -0.3, "cote camera", ha="center", va="top", color="grey", fontsize=8)
    fig.patch.set_facecolor("#111")
    fig.tight_layout()
    fig.savefig(path, dpi=110, facecolor=fig.get_facecolor())
    plt.close(fig)


def save_csv(records, path):
    fields = ["frame", "t", "slot", "joueur", "x_m", "y_m", "px", "py", "conf", "pieds"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, delimiter=";")
        w.writeheader()
        w.writerows(records)


def save_report(stats, meta, path):
    rows = []
    for name, p in stats["joueurs"].items():
        z = p["zones_pct"]
        rows.append(
            f"<tr><td>{html.escape(name)}</td><td>{p['presence_pct']} %</td>"
            f"<td>{p['distance_m']} m</td><td>{p['distance_par_min_m'] or '-'} m</td>"
            f"<td>{p['vitesse_max_kmh']} km/h</td><td>{p['distance_moyenne_au_filet_m'] or '-'} m</td>"
            f"<td>{z['volee']} %</td><td>{z['transition']} %</td><td>{z['fond']} %</td></tr>")
    trows = []
    for name, t in stats["equipes"].items():
        if not t.get("echantillons"):
            trows.append(f"<tr><td>{html.escape(name)}</td><td colspan=4>Pas assez de donnees</td></tr>")
            continue
        trows.append(
            f"<tr><td>{html.escape(name)}</td><td>{t['ecart_lateral_moyen_m']} m</td>"
            f"<td>{t['ecart_profondeur_moyen_m']} m</td><td>{t['temps_alignes_pct']} %</td>"
            f"<td>{t['temps_au_filet_ensemble_pct']} %</td></tr>")
    doc = f"""<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Analyse padel</title><style>
body{{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:0;padding:20px;max-width:1100px}}
h1{{margin-top:0}} table{{border-collapse:collapse;width:100%;margin:12px 0 28px;font-size:14px}}
th,td{{padding:8px 10px;border-bottom:1px solid #333;text-align:right}}
th:first-child,td:first-child{{text-align:left}} th{{color:#9c9;font-weight:600}}
img{{width:100%;border-radius:8px}} .meta{{color:#999;font-size:13px}}
</style></head><body>
<h1>Analyse du match</h1>
<p class="meta">{html.escape(Path(meta['video']).name)} - {stats['duree_analysee_s']} s analysees
- {meta['images_analysees']} images (1 sur {meta['stride']})</p>
<h2>Joueurs</h2><table><tr><th>Joueur</th><th>Detecte</th><th>Distance</th><th>Dist./min</th>
<th>Vitesse max</th><th>Dist. moy. filet</th><th>Volee</th><th>Transition</th><th>Fond</th></tr>
{''.join(rows)}</table>
<h2>Equipes</h2><table><tr><th>Equipe</th><th>Ecart lateral moy.</th><th>Ecart profondeur moy.</th>
<th>Temps alignes</th><th>Au filet ensemble</th></tr>{''.join(trows)}</table>
<h2>Cartes de chaleur</h2><img src="heatmaps.png" alt="Cartes de chaleur">
</body></html>"""
    Path(path).write_text(doc, encoding="utf-8")


def finish_identities(records, cut_times):
    """Renomme les morceaux de suivi par l'apparence, puis retire les vecteurs ReID."""
    import identites
    try:
        rep_ = identites.relabel(records, cut_times)
    except Exception as e:          # jamais bloquant : on garde les noms du suivi
        rep_ = {"identites": f"erreur, noms du suivi gardes : {e}"}
    for r in records:
        r.pop("emb", None)
        r["joueur"] = PLAYER_NAMES[r["slot"]]
    records.sort(key=lambda r: (r["t"], r["slot"]))
    print(f"Identites : {rep_}")
    return rep_


def write_outputs(records, sample_times, meta, out_dir):
    out = Path(out_dir)
    times, P, D = build_tracks(records, sample_times)
    stats = analyse(times, P, D)
    stats["meta"] = meta
    save_csv(records, out / "positions.csv")
    (out / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False), encoding="utf-8")
    save_heatmaps(P, out / "heatmaps.png")
    save_report(stats, meta, out / "rapport.html")
    return stats


def replay(src_dir, calib_path=None, out_dir=None):
    """Rejoue le suivi + les stats a partir de detections.npz (quelques secondes)."""
    src = Path(src_dir)
    out = Path(out_dir or src / "rejeu")
    out.mkdir(parents=True, exist_ok=True)
    calib_path = Path(calib_path or src / "calibration.json")
    calib = cc.CourtCalib.from_json(json.loads(calib_path.read_text(encoding="utf-8")))
    t_arr, frames, per, cm, cuts = tk.load_cache(src / "detections.npz", with_cuts=True)
    if calib.size is None:
        calib.size = (cm["w"], cm["h"])
    tr = tk.PlayerTracker(calib=calib, frame_h=cm["h"])
    records = []
    cut_times = [float(t) for t, c in zip(t_arr, cuts) if c]
    for fi, t, raw, cut in zip(frames, t_arr, per, cuts):
        assigned = tr.update(tk.court_dets(raw, calib), float(t), cut=bool(cut))
        for s_, d in enumerate(assigned):
            if d is not None:
                records.append({"frame": int(fi), "t": round(float(t), 3), "slot": s_,
                                "joueur": PLAYER_NAMES[s_], "x_m": round(d["x"], 3),
                                "y_m": round(d["y"], 3), "px": round(float(d["px"][0]), 1),
                                "py": round(float(d["px"][1]), 1), "conf": round(d["conf"], 3),
                                "pieds": d.get("pieds", 0), "emb": d.get("emb")})
    ident = finish_identities(records, cut_times)
    meta = {"video": str(src), "fps": cm["fps"], "stride": cm["stride"], "debut_s": cm["debut_s"],
            "images_analysees": len(t_arr), "suivi": tr.stats, "identites": ident, "rejeu": True}
    return write_outputs(records, [float(x) for x in t_arr], meta, out), out


# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Analyse d'un match de padel filme au telephone")
    ap.add_argument("video", nargs="?", help="fichier video (mp4, mov...)")
    ap.add_argument("--rejouer", default=None, metavar="DOSSIER",
                    help="rejouer suivi + stats depuis DOSSIER/detections.npz (sans video)")
    ap.add_argument("--out", default=None, help="dossier de sortie (defaut : <video>_analyse)")
    ap.add_argument("--calib", default=None, help="fichier de calibration .json a creer/reutiliser")
    ap.add_argument("--model", default="yolo11s.pt", help="modele YOLO (yolo11n/s/m.pt...)")
    ap.add_argument("--conf", type=float, default=0.35, help="seuil de confiance de detection")
    ap.add_argument("--imgsz", type=int, default=1280, help="taille d'image pour YOLO")
    ap.add_argument("--stride", type=int, default=0,
                    help="analyser 1 image sur N (0 = auto, ~12 par seconde quel que soit le nb d'i/s)")
    ap.add_argument("--start", type=float, default=0.0, help="debut de l'analyse (s)")
    ap.add_argument("--max-seconds", type=float, default=None, help="duree max analysee (s)")
    ap.add_argument("--device", default=None, help="0 = 1re carte NVIDIA, cpu = processeur")
    ap.add_argument("--annotate", action="store_true", help="generer la video annotee")
    ap.add_argument("--vignettes", action="store_true",
                    help="enregistrer une photo de chaque joueur (joueur_1.jpg ... joueur_4.jpg)")
    ap.add_argument("--reprendre-clics", action="store_true",
                    help="reprendre sans demander les clics de calibration enregistres")
    args = ap.parse_args()
    if args.rejouer:
        stats, out = replay(args.rejouer, args.calib, args.out)
        print(f"Rejeu termine : {out}")
        print(json.dumps(stats, indent=1, ensure_ascii=False)[:3000])
        return
    if not args.video:
        ap.error("indique une video (ou --rejouer DOSSIER)")

    args.out = args.out or str(Path(args.video).with_suffix("")) + "_analyse"
    Path(args.out).mkdir(parents=True, exist_ok=True)

    print("Analyse en cours...")
    low_impact.keep_awake(True)   # pas de mise en veille pendant l'analyse
    records, sample_times, meta = process_video(args)
    if not sample_times:
        sys.exit("Aucune image analysee.")
    stats = write_outputs(records, sample_times, meta, args.out)

    print(f"\nTermine - resultats dans : {args.out}")
    for name, p in stats["joueurs"].items():
        z = p["zones_pct"]
        print(f"  {name:16s} {p['distance_m']:7.1f} m | max {p['vitesse_max_kmh']:4.1f} km/h | "
              f"volee {z['volee']:4.1f} % transition {z['transition']:4.1f} % fond {z['fond']:4.1f} %")


if __name__ == "__main__":
    main()
