"""
tracking.py - suivi des 4 joueurs (version 2) + cache des detections.

Ameliorations par rapport au suivi "par proximite" :
  - couleur des tenues (histogramme du torse) dans le cout d'association :
    deux joueurs qui se croisent ne s'echangent plus ;
  - saut maximal 4 m (au lieu de 8 m) ;
  - un joueur perdu n'est repris que si la couleur correspond, du cote de son partenaire ;
  - pas 3 joueurs du meme cote plus de 2 s si l'un d'eux y est arrive par un saut
    (un changement de cote en marchant reste autorise) ;
  - pieds coupes par le bas de l'image : position re-estimee avec la taille du joueur,
    sinon marquee douteuse (pieds = 2).

Le cache (detections.npz) contient pour chaque image analysee les boites YOLO, la
confiance et le descripteur couleur : le suivi et les stats peuvent etre rejoues en
quelques secondes sans refaire l'analyse video (padel_tracker.py --rejouer DOSSIER).
"""

import math

import cv2
import numpy as np

NET_Y = 10.0
COURT_W, COURT_L = 10.0, 20.0
MAX_SPEED = 8.0
MAX_JUMP = 4.0          # m, deplacement maximal accepte entre deux observations
LOST_S = 1.5            # s sans observation -> joueur "perdu"
W_COLOR = 3.0           # poids de la couleur (1 unite de distance couleur = 3 m)
REACQ_COLOR = 0.40      # distance couleur maximale pour reprendre un joueur perdu
ACQ_CONF = 0.5          # confiance minimale pour qu'une place vide prenne un nouveau joueur
SIDE_VIOL_S = 2.0       # 3 joueurs du meme cote plus de 2 s -> on corrige
JUMP_MEMORY_S = 10.0
DESC_DIM = 8 * 3 + 4
PARTNER = [1, 0, 3, 2]


# --------------------------------------------------------------------------- #
def descriptor(frame, box):
    """Histogramme couleur du torse (teinte x saturation + luminosite), normalise."""
    h_img, w_img = frame.shape[:2]
    x1, y1, x2, y2 = box
    bw, bh = x2 - x1, y2 - y1
    xa, xb = int(max(0, x1 + 0.25 * bw)), int(min(w_img, x2 - 0.25 * bw))
    ya, yb = int(max(0, y1 + 0.15 * bh)), int(min(h_img, y1 + 0.50 * bh))
    if xb - xa < 3 or yb - ya < 3:
        return None
    hsv = cv2.cvtColor(frame[ya:yb, xa:xb], cv2.COLOR_BGR2HSV)
    hs = cv2.calcHist([hsv], [0, 1], None, [8, 3], [0, 180, 0, 256]).ravel()
    v = cv2.calcHist([hsv], [2], None, [4], [0, 256]).ravel()
    d = np.concatenate([hs / max(hs.sum(), 1), v / max(v.sum(), 1)]) / 2.0
    return d.astype(np.float32)


class CutDetector:
    """Coupure de montage / fondu au noir (videos AIBall = montage de points).

    Compare une miniature en niveaux de gris a celle de l'image analysee precedente.
    Renvoie True pendant une coupure ou un fondu : les joueurs peuvent y changer de place
    d'un coup, le suivi repart de zero et l'identite est retrouvee par l'apparence."""
    DIFF = 12.0       # ecart moyen de luminosite (0-255) entre deux images analysees
    HIST = 0.25       # ecart d'histogramme (0-1)
    DARK = 0.6        # image plus sombre que 60 % de la luminosite habituelle = fondu

    def __init__(self):
        self.prev = None
        self.lum_ref = None

    def update(self, frame):
        g = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (160, 90)).astype(np.float32)
        hist = cv2.calcHist([g.astype(np.uint8)], [0], None, [32], [0, 256]).ravel()
        hist /= max(float(hist.sum()), 1.0)
        lum = float(g.mean())
        cut = False
        if self.prev is not None:
            d = float(np.mean(np.abs(g - self.prev[0])))
            h = 0.5 * float(np.abs(hist - self.prev[1]).sum())
            cut = d > self.DIFF or h > self.HIST
        if self.lum_ref is None:
            self.lum_ref = lum
        elif not cut:
            self.lum_ref = 0.99 * self.lum_ref + 0.01 * lum
        if self.lum_ref > 20 and lum < self.DARK * self.lum_ref:
            cut = True
        self.prev = (g, hist)
        return cut


def color_dist(a, b):
    if a is None or b is None:
        return 0.3
    bc = float(np.sum(np.sqrt(np.clip(a, 0, None) * np.clip(b, 0, None))))
    return math.sqrt(max(0.0, 1.0 - min(bc, 1.0)))


def reid_dist(a, b):
    """Distance d'apparence ReID (OSNet) : 1 - cosinus, bornee a [0, 1]."""
    if a is None or b is None:
        return None
    return float(np.clip(1.0 - float(np.dot(a, b)), 0.0, 1.0))


def _iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


# --------------------------------------------------------------------------- #
class PlayerTracker:
    def __init__(self, calib=None, frame_h=None, n=4):
        self.n = n
        self.calib = calib
        self.frame_h = frame_h
        self.last = [None] * n
        self.last_t = [None] * n
        self.hist = [None] * n
        self.emb = [None] * n           # apparence ReID (option PADEL_REID=1)
        self.box_h = [None] * n         # hauteur de boite recente (pieds visibles)
        self.box_h_t = [None] * n
        self.jump_t = [-1e9] * n        # dernier saut / reprise
        self.forced_lost = [False] * n
        self.viol_since = None
        self.ready = False
        self.stats = {"reprises": 0, "corrections_cote": 0, "pieds_estimes": 0,
                      "pieds_douteux": 0}

    # -- initialisation : 2 joueurs de chaque cote --------------------------------
    def _init(self, dets, t):
        near = sorted([d for d in dets if d["y"] < NET_Y], key=lambda d: -d["conf"])[:2]
        far = sorted([d for d in dets if d["y"] >= NET_Y], key=lambda d: -d["conf"])[:2]
        if self.stats.get("coupures"):
            # apres une coupure : on repart avec les joueurs visibles, les autres
            # seront pris des qu'ils apparaissent (les noms sont refaits par l'apparence)
            near = [d for d in near if d["conf"] >= ACQ_CONF]
            far = [d for d in far if d["conf"] >= ACQ_CONF]
            if not near and not far:
                return [None] * self.n
        elif len(near) < 2 or len(far) < 2:
            return [None] * self.n
        out = [None] * self.n
        for base, grp in ((0, sorted(near, key=lambda d: d["x"])), (2, sorted(far, key=lambda d: d["x"]))):
            for i, d in enumerate(grp):
                self._accept(base + i, d, t)
                out[base + i] = d
        self.ready = True
        return out

    def _accept(self, s, d, t, jumped=False):
        self.last[s] = (d["x"], d["y"])
        self.last_t[s] = t
        self.forced_lost[s] = False
        if jumped:
            self.jump_t[s] = t
        if d.get("desc") is not None and not d.get("overlap"):
            if self.hist[s] is None:
                self.hist[s] = d["desc"].copy()
            elif d["conf"] >= 0.5:
                self.hist[s] = 0.95 * self.hist[s] + 0.05 * d["desc"]
        e = d.get("emb")
        if e is not None and not d.get("overlap") and d["conf"] >= 0.5:
            if self.emb[s] is None:
                self.emb[s] = e.copy()
            else:
                m = 0.9 * self.emb[s] + 0.1 * e
                self.emb[s] = m / max(float(np.linalg.norm(m)), 1e-6)
        if not d.get("cut"):
            self.box_h[s] = d["box"][3] - d["box"][1]
            self.box_h_t[s] = t

    def _fix_feet(self, s, d, t):
        """Pieds coupes par le bas de l'image : on re-estime avec la taille recente."""
        if not d.get("cut"):
            d["pieds"] = 0
            return
        if self.calib is not None and self.box_h[s] and t - self.box_h_t[s] < 5.0:
            x1, y1, x2, _ = d["box"]
            foot = np.array([[(x1 + x2) / 2, y1 + self.box_h[s]]], dtype=np.float64)
            try:
                cx, cy = self.calib.to_court(foot)[0]
                if np.isfinite(cx) and np.isfinite(cy):
                    d["x"] = float(np.clip(cx, 0, COURT_W))
                    d["y"] = float(np.clip(cy, 0, COURT_L))
                    d["pieds"] = 1
                    self.stats["pieds_estimes"] += 1
                    return
            except Exception:
                pass
        d["pieds"] = 2
        self.stats["pieds_douteux"] += 1

    def _partner_half(self, s, t):
        p = PARTNER[s]
        if self.last[p] is None or self.forced_lost[p] or t - self.last_t[p] > 3.0:
            return None
        return self.last[p][1] < NET_Y

    def reset(self):
        """Coupure de montage : on oublie les positions (l'apparence est gardee a part)."""
        self.last = [None] * self.n
        self.last_t = [None] * self.n
        self.forced_lost = [False] * self.n
        self.jump_t = [-1e9] * self.n
        self.viol_since = None
        self.ready = False
        self.stats["coupures"] = self.stats.get("coupures", 0) + 1

    def update(self, dets, t, cut=False):
        if cut:
            if self.ready:
                self.reset()
            return [None] * self.n
        for d in dets:
            if self.frame_h:
                d["cut"] = d["box"][3] >= self.frame_h - 3
        if not self.ready:
            return self._init(dets, t)
        assigned = [None] * self.n
        if not dets:
            return assigned
        from scipy.optimize import linear_sum_assignment

        big = 1e6
        cost = np.full((self.n, len(dets)), big)
        kind = np.zeros((self.n, len(dets)), dtype=np.int8)   # 1 = suivi, 2 = reprise
        for s in range(self.n):
            if self.last[s] is None:
                # place vide (apres une coupure) : prend un joueur net, du cote de son partenaire
                p = PARTNER[s]
                side = (self.last[p][1] < NET_Y) if self.last[p] is not None else (s < 2)
                n_side = sum(1 for o in range(self.n) if o != s and self.last[o] is not None
                             and (self.last[o][1] < NET_Y) == side)
                if n_side >= 2:
                    continue
                for j, d in enumerate(dets):
                    if d["conf"] >= ACQ_CONF and not d.get("overlap") and (d["y"] < NET_Y) == side:
                        cost[s, j] = 5.0
                        kind[s, j] = 2
                continue
            lx, ly = self.last[s]
            dt = max(t - self.last_t[s], 1e-3)
            allowed = min(MAX_SPEED * dt + 1.0, MAX_JUMP)
            lost = self.forced_lost[s] or dt > LOST_S
            ph = self._partner_half(s, t)
            for j, d in enumerate(dets):
                dist = math.hypot(d["x"] - lx, d["y"] - ly)
                cd = color_dist(self.hist[s], d.get("desc"))
                rd = reid_dist(self.emb[s], d.get("emb"))
                if rd is not None:              # couleur + ReID a parts egales
                    cd = 0.5 * cd + 0.5 * rd
                if dist <= allowed and not self.forced_lost[s]:
                    cost[s, j] = dist + W_COLOR * cd
                    kind[s, j] = 1
                elif lost and cd < REACQ_COLOR and (ph is None or (d["y"] < NET_Y) == ph):
                    cost[s, j] = 3.0 + W_COLOR * cd + 0.1 * dist
                    kind[s, j] = 2
        rows, cols = linear_sum_assignment(cost)
        for s, j in zip(rows, cols):
            if cost[s, j] >= big:
                continue
            d = dict(dets[j])
            self._fix_feet(s, d, t)
            jumped = kind[s, j] == 2 or math.hypot(d["x"] - self.last[s][0],
                                                   d["y"] - self.last[s][1]) > 2.0
            if kind[s, j] == 2:
                self.stats["reprises"] += 1
            self._accept(s, d, t, jumped=jumped)
            assigned[s] = d
        self._check_sides(t, assigned)
        return assigned

    def _check_sides(self, t, assigned):
        live = [s for s in range(self.n) if self.last[s] is not None and not self.forced_lost[s]
                and t - self.last_t[s] < 1.0]
        near = [s for s in live if self.last[s][1] < NET_Y]
        far = [s for s in live if self.last[s][1] >= NET_Y]
        crowd = near if len(near) >= 3 else far if len(far) >= 3 else None
        if crowd is None:
            self.viol_since = None
            return
        if self.viol_since is None:
            self.viol_since = t
            return
        if t - self.viol_since < SIDE_VIOL_S:
            return
        # l'intrus : celui dont le partenaire est de l'autre cote ET arrive par un saut
        cands = [s for s in crowd if PARTNER[s] not in crowd and t - self.jump_t[s] < JUMP_MEMORY_S]
        if not cands:
            return
        s = max(cands, key=lambda k: self.jump_t[k])
        self.forced_lost[s] = True
        assigned[s] = None
        self.viol_since = None
        self.stats["corrections_cote"] += 1


# --------------------------------------------------------------------------- #
# Cache des detections
# --------------------------------------------------------------------------- #
class DetectionCache:
    """Detections YOLO par image + (option) apparence ReID quantifiee + coupures de montage."""
    def __init__(self):
        self.t, self.frame, self.rows = [], [], []
        self.cut = []
        self.emb_idx, self.emb = [], []

    def add(self, frame_idx, t, dets, cut=False):
        k = len(self.t)
        self.t.append(t)
        self.frame.append(frame_idx)
        self.cut.append(bool(cut))
        for d in dets:
            desc = d.get("desc")
            if desc is None:
                desc = np.full(DESC_DIM, np.nan, np.float32)
            e = d.get("emb")
            if e is not None:
                self.emb_idx.append(len(self.rows))
                self.emb.append(np.clip(np.round(np.asarray(e) * 127.0), -127, 127).astype(np.int8))
            self.rows.append(np.concatenate([[k], d["box"], [d["conf"]], desc]).astype(np.float32))

    def save(self, path, meta):
        rows = np.stack(self.rows) if self.rows else np.zeros((0, 6 + DESC_DIM), np.float32)
        extra = {}
        if self.emb:
            extra = {"emb_idx": np.array(self.emb_idx, np.int64), "emb": np.stack(self.emb)}
        np.savez_compressed(path, t=np.array(self.t, np.float64), frame=np.array(self.frame, np.int64),
                            rows=rows.astype(np.float32), coupure=np.array(self.cut, np.bool_),
                            meta=np.array([meta.get("fps", 0), meta.get("stride", 0),
                                           meta.get("debut_s", 0), meta.get("w", 0),
                                           meta.get("h", 0)], np.float64), **extra)


def load_cache(path, with_cuts=False):
    """Relit detections.npz. Les anciens caches (sans apparence ni coupures) restent lisibles."""
    z = np.load(path)
    t, frame, rows, m = z["t"], z["frame"], z["rows"], z["meta"]
    embs = {}
    if "emb" in z.files:
        q = z["emb"].astype(np.float32) / 127.0
        q /= np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-6)
        embs = {int(i): q[n] for n, i in enumerate(z["emb_idx"])}
    per = [[] for _ in range(len(t))]
    for i, r in enumerate(rows):
        desc = r[6:]
        per[int(r[0])].append({"box": r[1:5].astype(np.float64), "conf": float(r[5]),
                               "desc": None if np.isnan(desc).any() else desc,
                               "emb": embs.get(i)})
    meta = {"fps": float(m[0]), "stride": int(m[1]), "debut_s": float(m[2]),
            "w": int(m[3]), "h": int(m[4])}
    if with_cuts:
        cuts = z["coupure"].astype(bool) if "coupure" in z.files else np.zeros(len(t), bool)
        return t, frame, per, meta, cuts
    return t, frame, per, meta


def court_dets(raw, calib):
    """Boites YOLO -> detections sur le terrain (pieds en metres)."""
    if not raw:
        return []
    boxes = np.array([d["box"] for d in raw])
    feet = np.stack([(boxes[:, 0] + boxes[:, 2]) / 2, boxes[:, 3]], axis=1)
    court = calib.to_court(feet)
    out = []
    for d, (cx, cy), fp in zip(raw, court, feet):
        if -1.0 <= cx <= COURT_W + 1.0 and -1.5 <= cy <= COURT_L + 1.5:
            out.append({"x": float(np.clip(cx, 0, COURT_W)), "y": float(np.clip(cy, 0, COURT_L)),
                        "conf": d["conf"], "box": d["box"], "px": fp, "desc": d.get("desc"),
                        "emb": d.get("emb"), "src": d})
    out = sorted(out, key=lambda d: -d["conf"])[:6]
    for i, a in enumerate(out):
        a["overlap"] = any(_iou(a["box"], b["box"]) > 0.05 for k, b in enumerate(out) if k != i)
    return out
