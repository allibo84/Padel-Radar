#!/usr/bin/env python3
"""
court_calib.py - calibration du terrain de padel (pixels <-> metres).

Repere (le meme que padel_tracker.py) :
    x : 0 -> 10 m de gauche a droite, vu depuis la camera
    y : 0 -> 20 m du fond cote camera vers le fond oppose ; filet a y = 10 m
    lignes de service a 6,95 m du filet : y = 3,05 (proche) et y = 16,95 (loin)
    ligne centrale de service : x = 5, entre les deux lignes de service

Modele : pixel -> (correction grand angle) -> homographie -> metres.
  - Correction grand angle (fisheye) par le modele "division" a 1 ou 2 coefficients :
        xd = (pixel - centre) / f        (centre = centre de l'image, f = demi-cote)
        xu = xd / (1 + l1*r^2 + l2*r^4)  avec r = |xd|
    Ce modele represente bien les forts grand-angles (cameras AIBall) et se corrige
    sans iteration. Sur un terrain plat, la focale n'est pas mesurable separement
    (l'homographie l'absorbe) : f est donc fixee, seuls l1 et l2 sont estimes.
  - Homographie H (3x3) : xu -> metres sur le sol.
  - Le modele est choisi automatiquement (perspective seule pour un telephone,
    1 ou 2 coefficients si la courbure des lignes le justifie).

Calibration guidee : l'utilisateur clique les repères visibles (coins de fond,
extremites des lignes de service, T, pieds du filet) puis, en option, des points
le long des lignes (qui contraignent leur rectitude).
"""

import json
import math
import sys

import cv2
import numpy as np

COURT_W = 10.0
COURT_L = 20.0
NET_Y = 10.0
SERVICE_DIST = 6.95
SY_NEAR = NET_Y - SERVICE_DIST   # 3.05 m
SY_FAR = NET_Y + SERVICE_DIST    # 16.95 m

COURT_CORNERS_M = np.array([[0, 0], [COURT_W, 0], [COURT_W, COURT_L], [0, COURT_L]],
                           dtype=np.float32)
CORNER_LABELS = ["coin PROCHE gauche", "coin PROCHE droit", "coin LOIN droit", "coin LOIN gauche"]

# Reperes ponctuels, dans l'ordre ou ils sont demandes (du fond vers la camera).
LANDMARKS = [
    ("Fond LOIN gauche (coin au pied des vitres)", (0.0, COURT_L)),
    ("Fond LOIN droit (coin au pied des vitres)", (COURT_W, COURT_L)),
    ("Service LOIN gauche (bout de ligne contre la vitre)", (0.0, SY_FAR)),
    ("T de service LOIN (centre)", (COURT_W / 2, SY_FAR)),
    ("Service LOIN droit (bout de ligne contre la vitre)", (COURT_W, SY_FAR)),
    ("Pied du filet GAUCHE (au sol)", (0.0, NET_Y)),
    ("Pied du filet au CENTRE (au sol)", (COURT_W / 2, NET_Y)),
    ("Pied du filet DROIT (au sol)", (COURT_W, NET_Y)),
    ("Service PROCHE gauche (bout de ligne contre la vitre)", (0.0, SY_NEAR)),
    ("T de service PROCHE (centre)", (COURT_W / 2, SY_NEAR)),
    ("Service PROCHE droit (bout de ligne contre la vitre)", (COURT_W, SY_NEAR)),
    ("Fond PROCHE gauche (coin au pied des vitres)", (0.0, 0.0)),
    ("Fond PROCHE droit (coin au pied des vitres)", (COURT_W, 0.0)),
]

# Lignes : (nom, axe fixe, valeur, extremite A, extremite B)
LINES = [
    ("Ligne de fond LOIN", "y", COURT_L, (0, COURT_L), (COURT_W, COURT_L)),
    ("Ligne de service LOIN", "y", SY_FAR, (0, SY_FAR), (COURT_W, SY_FAR)),
    ("Ligne centrale de service", "x", COURT_W / 2, (COURT_W / 2, SY_NEAR), (COURT_W / 2, SY_FAR)),
    ("Ligne de service PROCHE", "y", SY_NEAR, (0, SY_NEAR), (COURT_W, SY_NEAR)),
    ("Ligne de fond PROCHE", "y", 0.0, (0, 0), (COURT_W, 0)),
    ("Bas des vitres / grilles cote GAUCHE", "x", 0.0, (0, 0), (0, COURT_L)),
    ("Bas des vitres / grilles cote DROIT", "x", COURT_W, (COURT_W, 0), (COURT_W, COURT_L)),
]

# Identifiants (communs avec la page web). Gauche/droite et proche/loin : vus depuis
# la camera (proche = fond cote camera, y = 0 ; gauche = x = 0).
LANDMARK_IDS = ["fond_loin_g", "fond_loin_d", "service_loin_g", "service_loin_t",
                "service_loin_d", "filet_g", "filet_c", "filet_d", "service_proche_g",
                "service_proche_t", "service_proche_d", "fond_proche_g", "fond_proche_d"]
LINE_IDS = ["fond_loin", "service_loin", "centrale", "service_proche", "fond_proche",
            "laterale_g", "laterale_d"]

NAME_TO_ID = {n: i for (n, _xy), i in zip(LANDMARKS, LANDMARK_IDS)}
NAME_TO_ID.update({ln[0]: i for ln, i in zip(LINES, LINE_IDS)})

# Segments dessines pour le controle visuel : (A, B, couleur BGR)
DRAW_SEGMENTS = [
    ((0, 0), (COURT_W, 0), (0, 0, 255)),                 # fonds : rouge
    ((0, COURT_L), (COURT_W, COURT_L), (0, 0, 255)),
    ((0, 0), (0, COURT_L), (255, 255, 255)),             # cotes : blanc
    ((COURT_W, 0), (COURT_W, COURT_L), (255, 255, 255)),
    ((0, NET_Y), (COURT_W, NET_Y), (0, 255, 255)),       # filet : jaune
    ((0, SY_NEAR), (COURT_W, SY_NEAR), (255, 160, 0)),   # service : bleu
    ((0, SY_FAR), (COURT_W, SY_FAR), (255, 160, 0)),
    ((COURT_W / 2, SY_NEAR), (COURT_W / 2, SY_FAR), (255, 160, 0)),
]

MODEL_NAMES = {0: "perspective (sans correction)", 1: "grand-angle 1 coefficient",
               2: "grand-angle 2 coefficients"}


# --------------------------------------------------------------------------- #
# Modele
# --------------------------------------------------------------------------- #
class CourtCalib:
    """Conversion pixels <-> metres du terrain."""

    def __init__(self, H, lam=(0.0, 0.0), f=1.0, c=(0.0, 0.0), size=None, model=0):
        self.H = np.asarray(H, dtype=np.float64)
        self.Hinv = np.linalg.inv(self.H)
        self.lam = (float(lam[0]), float(lam[1]))
        self.f = float(f)
        self.c = np.asarray(c, dtype=np.float64)
        self.size = tuple(size) if size else None
        self.model = model
        self._build_lut()

    # ---- constructeurs ---------------------------------------------------- #
    @classmethod
    def from_corners(cls, corners_px):
        """Ancien format (v1, page web) : 4 coins en pixels, sans correction."""
        corners = np.asarray(corners_px, dtype=np.float32).reshape(4, 2)
        H = cv2.getPerspectiveTransform(corners, COURT_CORNERS_M)
        return cls(H, model=0)

    @classmethod
    def from_json(cls, data):
        if int(data.get("version", 1)) < 2:
            return cls.from_corners(data["corners_px"])
        d = data["distorsion"]
        K = np.asarray(data["K"], dtype=np.float64)
        return cls(data["H"], lam=d.get("lambda", [0, 0]), f=K[0, 0], c=(K[0, 2], K[1, 2]),
                   size=data.get("image_size"), model=int(data.get("modele_id", 0)))

    # ---- distorsion -------------------------------------------------------- #
    def _build_lut(self):
        l1, l2 = self.lam
        self._lut = None
        if l1 == 0 and l2 == 0:
            return
        if self.size:
            rmax = 2.0 * math.hypot(self.size[0] / 2, self.size[1] / 2) / self.f
        else:
            rmax = 4.0
        rd = np.linspace(0, rmax, 4000)
        den = 1 + l1 * rd ** 2 + l2 * rd ** 4
        ok = (den > 1e-3) & (1 - l1 * rd ** 2 - 3 * l2 * rd ** 4 > 0)
        n = int(np.argmin(ok)) if not ok.all() else len(rd)
        n = max(n, 2)
        self._lut = (rd[:n] / den[:n], rd[:n])          # ru croissant -> rd

    def undistort_norm(self, px):
        xd = (np.asarray(px, dtype=np.float64).reshape(-1, 2) - self.c) / self.f
        l1, l2 = self.lam
        if l1 == 0 and l2 == 0:
            return xd
        r2 = (xd ** 2).sum(1)
        den = np.maximum(1 + l1 * r2 + l2 * r2 ** 2, 1e-3)
        return xd / den[:, None]

    def distort_norm(self, xu):
        """xu normalise sans distorsion -> xd normalise ; NaN si hors du domaine."""
        xu = np.asarray(xu, dtype=np.float64).reshape(-1, 2)
        if self._lut is None:
            return xu
        ru = np.hypot(xu[:, 0], xu[:, 1])
        ru_tab, rd_tab = self._lut
        rd = np.interp(ru, ru_tab, rd_tab)
        scale = np.where(ru > 1e-12, rd / np.maximum(ru, 1e-12), 1.0)
        out = xu * scale[:, None]
        out[ru > ru_tab[-1]] = np.nan
        return out

    # ---- conversions ------------------------------------------------------- #
    def to_court(self, px):
        xu = self.undistort_norm(px)
        hom = np.c_[xu, np.ones(len(xu))] @ self.H.T
        return hom[:, :2] / hom[:, 2:3]

    def to_image(self, court):
        court = np.asarray(court, dtype=np.float64).reshape(-1, 2)
        hom = np.c_[court, np.ones(len(court))] @ self.Hinv.T
        ref = (np.array([COURT_W / 2, COURT_L / 2, 1.0]) @ self.Hinv.T)[2]
        xu = hom[:, :2] / hom[:, 2:3]
        bad = np.sign(hom[:, 2]) != np.sign(ref)
        px = self.distort_norm(xu) * self.f + self.c
        px[bad] = np.nan
        return px

    def court_polylines(self, n=80):
        """Lignes du terrain projetees dans l'image : liste de (points int32, couleur)."""
        out = []
        lim = None
        if self.size:
            w, h = self.size
            lim = (-w, -h, 2 * w, 2 * h)
        for a, b, color in DRAW_SEGMENTS:
            t = np.linspace(0, 1, n)[:, None]
            pts = self.to_image(np.asarray(a) * (1 - t) + np.asarray(b) * t)
            valid = ~np.isnan(pts[:, 0])
            if lim:
                valid &= (pts[:, 0] > lim[0]) & (pts[:, 1] > lim[1]) & \
                         (pts[:, 0] < lim[2]) & (pts[:, 1] < lim[3])
            run = []
            for p, v in zip(pts, valid):
                if v:
                    run.append(p)
                elif len(run) > 1:
                    out.append((np.round(run).astype(np.int32), color))
                    run = []
                else:
                    run = []
            if len(run) > 1:
                out.append((np.round(run).astype(np.int32), color))
        return out

    def to_json(self, report=None):
        corners = []
        for p in self.to_image(COURT_CORNERS_M):
            corners.append(None if np.isnan(p[0]) else [round(float(p[0]), 1), round(float(p[1]), 1)])
        d = {
            "version": 2,
            "repere": "x 0->10 m gauche->droite vu de la camera ; y 0 (fond cote camera) -> 20 m ; filet y=10",
            "image_size": list(self.size) if self.size else None,
            "modele": MODEL_NAMES[self.model],
            "modele_id": self.model,
            "K": [[self.f, 0, float(self.c[0])], [0, self.f, float(self.c[1])], [0, 0, 1]],
            "distorsion": {"type": "division", "lambda": list(self.lam),
                           "formule": "xd=(pixel-centre)/f ; xu = xd/(1 + l1*r^2 + l2*r^4)"},
            "H": self.H.tolist(),
            "corners_px": corners,
            "ordre": CORNER_LABELS,
        }
        if report:
            d.update({k: report[k] for k in ("erreur_m", "points", "lignes", "points_ignores",
                                             "points_de_lignes_ignores", "modeles_essayes_rms_px",
                                             "points_echanges", "rms_avant_echange_px")
                      if k in report})
        return d


# --------------------------------------------------------------------------- #
# Estimation (moindres carres)
# --------------------------------------------------------------------------- #
def _unpack(theta, nl):
    H = np.append(theta[:8], 1.0).reshape(3, 3)
    lam = list(theta[8:8 + nl]) + [0.0] * (2 - nl)
    return H, lam


def _apply(theta, nl, xd):
    """xd normalise (distordu) -> metres."""
    H, lam = _unpack(theta, nl)
    r2 = (xd ** 2).sum(1)
    den = np.maximum(1 + lam[0] * r2 + lam[1] * r2 ** 2, 1e-3)
    xu = xd / den[:, None]
    hom = np.c_[xu, np.ones(len(xu))] @ H.T
    w = np.where(np.abs(hom[:, 2]) < 1e-9, 1e-9, hom[:, 2])
    return hom[:, :2] / w[:, None]


def _distort(xu, lam):
    """Inverse du modele division (Newton) : xu -> xd normalises."""
    l1, l2 = lam
    if l1 == 0 and l2 == 0:
        return xu
    ru = np.hypot(xu[:, 0], xu[:, 1])
    rd = ru.copy()
    for _ in range(20):
        g = rd - ru * (1 + l1 * rd ** 2 + l2 * rd ** 4)
        dg = 1 - ru * (2 * l1 * rd + 4 * l2 * rd ** 3)
        dg = np.where(np.abs(dg) < 1e-6, 1e-6, dg)
        rd = np.clip(rd - g / dg, 0, 10)
    return xu * np.where(ru > 1e-12, rd / np.maximum(ru, 1e-12), 1.0)[:, None]


def _project(theta, nl, court):
    """metres -> xd normalise (distordu)."""
    H, lam = _unpack(theta, nl)
    try:
        Hinv = np.linalg.inv(H)
    except np.linalg.LinAlgError:
        return np.full((len(court), 2), 1e3)
    hom = np.c_[court, np.ones(len(court))] @ Hinv.T
    w = np.where(np.abs(hom[:, 2]) < 1e-9, 1e-9, hom[:, 2])
    return _distort(hom[:, :2] / w[:, None], lam)


def fit_calibration(points, lines, size):
    """points : [(nom, (x_m, y_m), (u, v))] ; lines : [(nom, axe, valeur, [(u, v), ...])]
    size : (largeur, hauteur) de l'image. Retourne (CourtCalib, rapport).

    Les clics aberrants (ex. un coin hors champ clique au bord de l'image) sont detectes
    par un premier ajustement robuste puis ignores ; ils sont listes dans le rapport."""
    from scipy.optimize import least_squares

    if len(points) < 4:
        raise ValueError("il faut au moins 4 points reperes")
    w, h = size
    f0 = max(w, h) / 2.0
    c0 = np.array([w / 2.0, h / 2.0])
    P_px = np.array([p[2] for p in points], dtype=np.float64)
    P_m = np.array([p[1] for p in points], dtype=np.float64)
    L_px, L_axis, L_val, L_line = [], [], [], []
    for j, (_nom, axe, val, pts) in enumerate(lines):
        for q in pts:
            L_px.append(q)
            L_axis.append(0 if axe == "x" else 1)
            L_val.append(val)
            L_line.append(j)
    L_px = np.array(L_px, dtype=np.float64).reshape(-1, 2)
    L_axis = np.array(L_axis, dtype=int)
    L_val = np.array(L_val, dtype=np.float64)
    L_line = np.array(L_line, dtype=int)
    Pd = (P_px - c0) / f0
    Ld = (L_px - c0) / f0
    r_img = math.hypot(w / 2, h / 2) / f0

    def point_res(theta, nl, kp, kl):
        """Residus en pixels : (n_reperes x 2), (n_points_de_lignes x 2)."""
        rp = (_project(theta, nl, P_m[kp]) - Pd[kp]) * f0
        if kl.any():
            cl = _apply(theta, nl, Ld[kl])                 # clic -> sol
            cl[np.arange(int(kl.sum())), L_axis[kl]] = L_val[kl]  # point le plus proche sur la ligne
            rl = (_project(theta, nl, cl) - Ld[kl]) * f0
        else:
            rl = np.zeros((0, 2))
        return rp, rl

    def residuals(theta, nl, kp, kl):
        rp, rl = point_res(theta, nl, kp, kl)
        return np.nan_to_num(np.r_[rp.ravel(), rl.ravel()], nan=1e3, posinf=1e3, neginf=-1e3)

    lam_min = -0.95 / (r_img * 1.05) ** 2      # la correction reste inversible sur l'image

    def valid_lam(lam):
        rr = np.linspace(0, r_img * 1.05, 200)
        return not (np.any(1 - lam[0] * rr ** 2 - 3 * lam[1] * rr ** 4 <= 0) or
                    np.any(1 + lam[0] * rr ** 2 + lam[1] * rr ** 4 <= 0.05))

    def init_theta(kp, lam0):
        r2 = (Pd[kp] ** 2).sum(1)
        xu = Pd[kp] / (1 + lam0[0] * r2 + lam0[1] * r2 ** 2)[:, None]
        Hs, _ = cv2.findHomography(xu, P_m[kp], 0)
        if Hs is None or abs(Hs[2, 2]) < 1e-12:
            return None
        return np.r_[(Hs / Hs[2, 2]).ravel()[:8], lam0[0], lam0[1]]

    def fit_models(kp, kl):
        """Ajuste les 3 modeles (0, 1, 2 coefficients), plusieurs departs chacun,
        coefficients bornes pour rester inversibles. -> {nl: (theta, rms_px, cout)}"""
        fits = {}
        n_res = 2 * int(kp.sum()) + 2 * int(kl.sum())
        for nl in (0, 1, 2):
            if n_res <= 8 + nl + 2:
                break
            if nl == 0:
                starts = [(0.0, 0.0)]
            elif nl == 1:
                starts = [(l1, 0.0) for l1 in (0.0, -0.1, -0.2, -0.3, -0.4, -0.5, 0.1)
                          if l1 > lam_min]
            else:
                b = float(fits[1][0][8]) if 1 in fits else -0.2
                starts = [(b, 0.0), (b, -0.03), (b, 0.03)]
            lo = np.r_[np.full(8, -np.inf), [lam_min, -0.3][:nl]]
            hi = np.r_[np.full(8, np.inf), [0.5, 0.3][:nl]]
            best = None
            for lam0 in starts:
                x0 = init_theta(kp, lam0)
                if x0 is None:
                    continue
                x0 = x0[:8 + nl]
                try:
                    if nl == 0:
                        sol = least_squares(residuals, x0, args=(nl, kp, kl), x_scale="jac",
                                            method="lm", max_nfev=3000)
                    else:
                        sol = least_squares(residuals, x0, args=(nl, kp, kl), x_scale="jac",
                                            method="trf", bounds=(lo, hi), max_nfev=3000)
                except Exception:
                    continue
                lam = list(sol.x[8:8 + nl]) + [0.0] * (2 - nl)
                if not valid_lam(lam):
                    continue
                if best is None or sol.cost < best[2]:
                    best = (sol.x, float(np.sqrt(np.mean(sol.fun ** 2))), float(sol.cost))
            if best is not None:
                fits[nl] = best
        return fits

    def choose(fits):
        chosen = 0
        for nl in (1, 2):
            if nl in fits and fits[nl][1] < 0.8 * fits[chosen][1] and \
               fits[chosen][1] - fits[nl][1] > 0.5:
                chosen = nl
        return chosen

    keepP = np.ones(len(P_m), bool)
    keepL = np.ones(len(L_px), bool)
    n_total = len(P_m) + len(L_px)

    # Clics aberrants : avec le MEILLEUR modele (distorsion comprise), on retire UN point
    # a la fois (le pire) et on recalcule, tant que le pire residu depasse
    # max(10 px, 4 x la mediane) ; au plus 20 % des clics, jamais moins de 5 reperes.
    for _ in range(max(1, int(0.2 * n_total)) + 1):
        fits = fit_models(keepP, keepL)
        if 0 not in fits:
            raise ValueError("calcul impossible avec ces points")
        nb = min(fits, key=lambda k: fits[k][1])
        rp, rl = point_res(fits[nb][0], nb, keepP, keepL)
        nP = np.nan_to_num(np.hypot(*rp.T), nan=1e4)
        nL = np.nan_to_num(np.hypot(*rl.T), nan=1e4) if len(rl) else np.zeros(0)
        allr = np.r_[nP, nL]
        thr = max(10.0, 4.0 * float(np.median(allr)))
        if allr.max() <= thr or (n_total - keepP.sum() - keepL.sum()) >= int(0.2 * n_total):
            break
        k = int(np.argmax(allr))
        if k < len(nP):
            if int(keepP.sum()) <= 5:
                break
            keepP[np.flatnonzero(keepP)[k]] = False
        else:
            keepL[np.flatnonzero(keepL)[k - len(nP)]] = False
    fits = fit_models(keepP, keepL)
    chosen = choose(fits)
    theta, rms, _ = fits[chosen]
    lam = list(theta[8:8 + chosen]) + [0.0] * (2 - chosen)
    H = np.append(theta[:8], 1.0).reshape(3, 3)
    calib = CourtCalib(H, lam=lam, f=f0, c=c0, size=(w, h), model=chosen)

    # rapport d'erreur (en metres sur le sol, et en pixels), sur les points gardes
    est = calib.to_court(P_px)
    errs = np.hypot(*(est - P_m).T)
    errs_px = np.hypot(*(np.nan_to_num(calib.to_image(P_m), nan=1e4) - P_px).T)
    rep_points = [{"id": NAME_TO_ID.get(p[0], p[0]), "nom": p[0], "terrain_m": list(p[1]), "px": [round(float(p[2][0]), 1),
                   round(float(p[2][1]), 1)], "erreur_cm": round(float(e) * 100, 1),
                   "erreur_px": round(float(ep), 1), "ignore": bool(not k)}
                  for p, e, ep, k in zip(points, errs, errs_px, keepP)]
    # Un point lointain clique a 2 px pres peut deja valoir 30-50 cm : on ne signale
    # comme suspect qu'un point garde a la fois loin en metres ET loin dans l'image.
    suspects = [p[0] for p, e, ep, k in zip(points, errs, errs_px, keepP)
                if k and e > 0.30 and ep > 6]
    rep_lines, all_line_err = [], []
    for j, (nom, axe, val, pts) in enumerate(lines):
        if not pts:
            continue
        cl = calib.to_court(np.array(pts, dtype=np.float64))
        e = np.abs(cl[:, 0 if axe == "x" else 1] - val)
        kj = keepL[L_line == j]
        if kj.any():
            all_line_err.extend(e[kj].tolist())
        rep_lines.append({"nom": nom, "axe": axe, "valeur": val,
                          "px": [[round(float(a), 1), round(float(b), 1)] for a, b in pts],
                          "ignores": [int(i) for i in np.flatnonzero(~kj)],
                          "erreur_cm_moy": round(float(e[kj].mean()) * 100, 1) if kj.any() else None})
    ek, epk = errs[keepP], errs_px[keepP]
    worst = int(np.flatnonzero(keepP)[np.argmax(ek)])
    report = {
        "modele": MODEL_NAMES[chosen],
        "erreur_m": {
            "moyenne": round(float(ek.mean()), 3),
            "max": round(float(ek.max()), 3),
            "pire_point": points[worst][0],
            "lignes_moyenne": round(float(np.mean(all_line_err)), 3) if all_line_err else None,
            "rms_clics_px": round(rms, 2),
            "max_px": round(float(epk.max()), 1),
            "points_suspects": suspects,
        },
        "points_ignores": [p[0] for p, k in zip(points, keepP) if not k],
        "points_de_lignes_ignores": int((~keepL).sum()),
        "points": rep_points,
        "lignes": rep_lines,
        "modeles_essayes_rms_px": {MODEL_NAMES[k]: round(v[1], 2) for k, v in fits.items()},
    }
    return calib, report


# --------------------------------------------------------------------------- #
# Clics au format commun (page web / sauvegarde) :
#   {"version": 2, "image_w", "image_h", "points": [{"id", "px": [u, v]}],
#    "lignes": [{"id", "px": [[u, v], ...]}], "sautes": [id...]}   u, v normalises 0..1
# --------------------------------------------------------------------------- #
def clicks_to_json(lm, line_pts, size, phase=None, cur_line=0):
    w, h = size
    d = {"version": 2, "image_w": w, "image_h": h, "points": [], "lignes": [], "sautes": []}
    for i, v in enumerate(lm):
        if v == "skip":
            d["sautes"].append(LANDMARK_IDS[i])
        elif v is not None:
            d["points"].append({"id": LANDMARK_IDS[i], "px": [v[0] / w, v[1] / h]})
    for j, pts in enumerate(line_pts):
        if pts:
            d["lignes"].append({"id": LINE_IDS[j], "px": [[u / w, v / h] for u, v in pts]})
    if phase:
        d["phase"] = phase
        d["ligne_courante"] = LINE_IDS[cur_line]
    return d


def clicks_from_json(data, size):
    """-> (lm, line_pts) en pixels de l'image de taille size (denormalise)."""
    w, h = size
    lm = [None] * len(LANDMARKS)
    line_pts = [[] for _ in LINES]
    for p in data.get("points", []):
        if p.get("id") in LANDMARK_IDS:
            lm[LANDMARK_IDS.index(p["id"])] = (float(p["px"][0]) * w, float(p["px"][1]) * h)
    for s in data.get("sautes", []):
        if s in LANDMARK_IDS and lm[LANDMARK_IDS.index(s)] is None:
            lm[LANDMARK_IDS.index(s)] = "skip"
    for ln in data.get("lignes", []):
        if ln.get("id") in LINE_IDS:
            line_pts[LINE_IDS.index(ln["id"])] = [(float(u) * w, float(v) * h) for u, v in ln["px"]]
    return lm, line_pts


SWAP_TRIGGER_PX = 15.0    # au-dela, on cherche deux reperes cliques l'un pour l'autre


def fit_from_clicks(lm, line_pts, size):
    pts = [(LANDMARKS[i][0], LANDMARKS[i][1], v) for i, v in enumerate(lm)
           if v not in (None, "skip")]
    lns = [(LINES[j][0], LINES[j][1], LINES[j][2], line_pts[j]) for j in range(len(LINES))
           if line_pts[j]]
    calib, report = fit_calibration(pts, lns, size)
    bad = report["erreur_m"]["rms_clics_px"]
    if bad <= SWAP_TRIGGER_PX or len(pts) < 6:
        return calib, report
    # Clics tres incoherents : souvent deux reperes cliques dans le mauvais ordre
    # (ex. pied du filet droit <-> T de service proche). On classe chaque echange de deux
    # clics avec une homographie rapide, puis on refait le calcul complet pour les 3 meilleurs.
    import cv2 as _cv2
    P_m = np.array([p[1] for p in pts], np.float64)
    P_px = np.array([p[2] for p in pts], np.float64)

    def quick(px):
        Hq, _ = _cv2.findHomography(P_m, px, 0)
        if Hq is None:
            return 1e9
        pr = _cv2.perspectiveTransform(P_m.reshape(-1, 1, 2), Hq).reshape(-1, 2)
        r = np.sort(np.hypot(*(pr - px).T))
        return float(np.mean(r[:-1]))          # on tolere un clic aberrant
    cands = []
    for a in range(len(pts)):
        for b in range(a + 1, len(pts)):
            q = P_px.copy(); q[[a, b]] = q[[b, a]]
            cands.append((quick(q), a, b))
    cands.sort()
    best = None
    for _, a, b in cands[:3]:
        q = list(pts)
        q[a] = (pts[a][0], pts[a][1], pts[b][2])
        q[b] = (pts[b][0], pts[b][1], pts[a][2])
        try:
            c2, r2 = fit_calibration(q, lns, size)
        except Exception:
            continue
        score = r2["erreur_m"]["rms_clics_px"] + 5.0 * len(r2["points_ignores"])
        if best is None or score < best[0]:
            best = (score, c2, r2, (pts[a][0], pts[b][0]))
    if best and best[2]["erreur_m"]["rms_clics_px"] < min(SWAP_TRIGGER_PX, 0.5 * bad):
        _, calib, report, pair = best
        report["points_echanges"] = list(pair)
        report["rms_avant_echange_px"] = round(bad, 2)
    return calib, report


def fit_from_web(data, size):
    """Calibration v2 envoyee par la page web (coordonnees normalisees 0..1)."""
    lm, line_pts = clicks_from_json(data, size)
    return fit_from_clicks(lm, line_pts, size)


def error_summary(report):
    e = report["erreur_m"]
    txt = (f"Modele : {report['modele']} - erreur moyenne {e['moyenne'] * 100:.0f} cm, "
           f"max {e['max'] * 100:.0f} cm ({e['pire_point']})")
    if e.get("lignes_moyenne") is not None:
        txt += f", lignes {e['lignes_moyenne'] * 100:.0f} cm"
    txt += f" ; clics {e.get('rms_clics_px', 0):.1f} px"
    if report.get("points_ignores") or report.get("points_de_lignes_ignores"):
        txt += (f"\nClics aberrants ignores : {', '.join(report.get('points_ignores', [])) or '-'}"
                f" ; {report.get('points_de_lignes_ignores', 0)} point(s) de lignes")
    if e.get("points_suspects"):
        txt += "\nATTENTION erreur > 30 cm sur : " + ", ".join(e["points_suspects"]) + \
               " (point mal clique ?)"
    return txt


# --------------------------------------------------------------------------- #
# Controle visuel
# --------------------------------------------------------------------------- #
def draw_check(frame, calib, report=None):
    img = frame.copy()
    th = max(2, int(round(img.shape[1] / 640)))
    for pts, color in calib.court_polylines():
        cv2.polylines(img, [pts], False, color, th, cv2.LINE_AA)
    if report:
        for p in report.get("points", []):
            u, v = map(int, p["px"])
            if p.get("ignore"):   # clic aberrant ecarte du calcul
                cv2.circle(img, (u, v), 5 * th, (0, 0, 255), th)
                cv2.line(img, (u - 4 * th, v - 4 * th), (u + 4 * th, v + 4 * th), (0, 0, 255), th)
                cv2.line(img, (u - 4 * th, v + 4 * th), (u + 4 * th, v - 4 * th), (0, 0, 255), th)
                tx = min(max(u + 6 * th, 5), img.shape[1] - 120 * th)
                ty = min(max(v - 6 * th, 20 * th), img.shape[0] - 5)
                cv2.putText(img, "ignore", (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.5 * th,
                            (0, 0, 255), th, cv2.LINE_AA)
                continue
            cv2.circle(img, (u, v), 3 * th, (0, 255, 0), -1)
            q = calib.to_image([p["terrain_m"]])[0]
            if not np.isnan(q[0]):
                cv2.drawMarker(img, (int(q[0]), int(q[1])), (0, 0, 255), cv2.MARKER_CROSS,
                               6 * th, th)
        for ln in report.get("lignes", []):
            ign = set(ln.get("ignores", []))
            for i, (u, v) in enumerate(ln["px"]):
                cv2.circle(img, (int(u), int(v)), 2 * th,
                           (0, 0, 255) if i in ign else (255, 255, 0), -1)
        e = report["erreur_m"]
        lines = [f"Calibration : {report['modele']}",
                 f"Erreur moyenne {e['moyenne'] * 100:.0f} cm - max {e['max'] * 100:.0f} cm"
                 f" - clics {e.get('rms_clics_px', 0):.1f} px"]
        n_ign = len(report.get("points_ignores", [])) + report.get("points_de_lignes_ignores", 0)
        if n_ign:
            lines.append(f"{n_ign} clic(s) aberrant(s) ignore(s) (en rouge)")
        if report.get("points_echanges"):
            a, b = report["points_echanges"]
            lines.append(f"Corrige : clics inverses '{a}' <-> '{b}'")
        sus = e.get("points_suspects", [])
        if sus:
            lines.append("ATTENTION > 30 cm : " + ascii_txt(", ".join(sus))[:90])
        # en haut, sous l'aide de la fenetre : le bas de l'image porte souvent des lignes
        _banner(img, lines, origin=(10, int(img.shape[0] * 0.11)), scale=1.0, warn=bool(sus))
    return img


def ascii_txt(s):
    import unicodedata
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def _banner(img, lines, origin=(10, 10), scale=0.7, warn=False):
    x, y = origin
    hh = int(34 * scale) + 6
    width = max(cv2.getTextSize(l, cv2.FONT_HERSHEY_SIMPLEX, scale, 2)[0][0] for l in lines) + 20
    cv2.rectangle(img, (x, y), (x + width, y + hh * len(lines) + 6), (0, 0, 0), -1)
    for i, l in enumerate(lines):
        color = (80, 80, 255) if (warn and i == len(lines) - 1) else (255, 255, 255)
        cv2.putText(img, l, (x + 10, y + hh * (i + 1) - 6), cv2.FONT_HERSHEY_SIMPLEX, scale,
                    color, 2, cv2.LINE_AA)


# --------------------------------------------------------------------------- #
# Interface de calibration
# --------------------------------------------------------------------------- #
def _draw_schema(img, lm_state, cur_lm, phase, cur_line, line_pts):
    """Petit schema du terrain en haut a droite (fond LOIN en haut)."""
    sh = 240
    sc = sh / COURT_L
    sw = int(COURT_W * sc)
    pad = 12
    h, w = img.shape[:2]
    x0, y0 = w - sw - pad - 10, pad + 10
    cv2.rectangle(img, (x0 - 10, y0 - 10), (x0 + sw + 10, y0 + sh + 10), (30, 60, 30), -1)

    def m2p(x, y):
        return int(x0 + x * sc), int(y0 + (COURT_L - y) * sc)

    for a, b, _c in DRAW_SEGMENTS:
        cv2.line(img, m2p(*a), m2p(*b), (200, 200, 200), 1)
    if phase == "lignes":
        for j, (_n, _a, _v, a, b) in enumerate(LINES):
            if j == cur_line:
                cv2.line(img, m2p(*a), m2p(*b), (0, 255, 255), 4)
            elif line_pts[j]:
                cv2.line(img, m2p(*a), m2p(*b), (0, 220, 0), 2)
    for i, (_n, (x, y)) in enumerate(LANDMARKS):
        st = lm_state[i]
        if phase == "points" and i == cur_lm:
            cv2.circle(img, m2p(x, y), 9, (0, 255, 255), 2)
            cv2.circle(img, m2p(x, y), 4, (0, 255, 255), -1)
        elif st == "skip":
            cv2.circle(img, m2p(x, y), 4, (120, 120, 120), -1)
        elif st is not None:
            cv2.circle(img, m2p(x, y), 5, (0, 220, 0), -1)
        else:
            cv2.circle(img, m2p(x, y), 3, (230, 230, 230), 1)
    cv2.putText(img, "camera", (x0 + sw // 2 - 28, y0 + sh + 8), cv2.FONT_HERSHEY_SIMPLEX,
                0.45, (200, 200, 200), 1)


def calibrate_interactive(frame, title="Calibration du terrain", save_path=None, resume=None):
    """Fenetre guidee. Retourne (CourtCalib, rapport). Echap = quitter le programme.
    save_path : fichier ou les clics sont enregistres apres chaque action.
    resume : clics deja enregistres (format clicks_to_json) a reprendre."""
    h, w = frame.shape[:2]
    s = min(1.0, 1400 / w, 860 / h)
    base = cv2.resize(frame, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    win = title
    cv2.namedWindow(win, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(win, base.shape[1], base.shape[0])
    try:
        cv2.setWindowProperty(win, cv2.WND_PROP_TOPMOST, 1)
    except Exception:
        pass

    lm = [None] * len(LANDMARKS)       # None = pas encore, "skip" = non visible, (u, v)
    line_pts = [[] for _ in LINES]
    history = []
    st = {"phase": "points", "line": 0, "msg": "", "result": None, "check": None}

    def cur_lm():
        for i, v in enumerate(lm):
            if v is None:
                return i
        return None

    if resume:  # reprise des clics enregistres (meme ordre d'historique que si recliques)
        lm, line_pts = clicks_from_json(resume, (w, h))
        for i, v in enumerate(lm):
            if v is not None:
                history.append(("skip" if v == "skip" else "lm", i))
        if resume.get("phase") == "lignes" or cur_lm() is None:
            st["phase"] = "lignes"
            history.append(("tolines",))
            cur = resume.get("ligne_courante")
            st["line"] = LINE_IDS.index(cur) if cur in LINE_IDS else 0
            for j in range(st["line"] + 1):
                for _ in line_pts[j]:
                    history.append(("line", j))
                if j < st["line"]:
                    history.append(("nextline", j))
        st["msg"] = f"Clics precedents repris ({sum(1 for v in lm if v not in (None, 'skip'))} points)"

    def save():
        if not save_path:
            return
        try:
            d = clicks_to_json(lm, line_pts, (w, h), st["phase"] if st["phase"] != "verif"
                               else "lignes", st["line"])
            with open(save_path, "w", encoding="utf-8") as fh:
                json.dump(d, fh, indent=1)
        except Exception as e:
            print(f"Sauvegarde des clics impossible : {e}")

    def n_points():
        return sum(1 for v in lm if v not in (None, "skip"))

    def go_lines():
        history.append(("tolines",))
        st["phase"] = "lignes"
        st["msg"] = ""

    def do_fit():
        if n_points() < 4:
            st["msg"] = "Il faut au moins 4 points reperes (6 ou plus conseilles)"
            return
        try:
            calib, report = fit_from_clicks(lm, line_pts, (w, h))
        except Exception as e:
            st["msg"] = f"Calcul impossible : {ascii_txt(str(e))}"
            return
        st["result"] = (calib, report)
        chk = draw_check(frame, calib, report)
        st["check"] = cv2.resize(chk, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        st["phase"] = "verif"
        print(error_summary(report), flush=True)

    def on_click(event, x, y, _f, _p):
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        px = (x / s, y / s)
        if st["phase"] == "points":
            i = cur_lm()
            if i is None:
                return
            lm[i] = px
            history.append(("lm", i))
            st["msg"] = ""
            if cur_lm() is None:
                go_lines()
        elif st["phase"] == "lignes":
            line_pts[st["line"]].append(px)
            history.append(("line", st["line"]))
        save()

    cv2.setMouseCallback(win, on_click)

    save()
    if resume and n_points() >= 4:   # clics repris : directement a la verification
        do_fit()
    while True:
        if st.get("dirty"):
            save()
            st["dirty"] = False
        phase = st["phase"]
        if phase == "verif":
            img = st["check"].copy()
            _banner(img, ["Entree = valider la calibration",
                          "Retour arriere = corriger les points   Echap = quitter"],
                    origin=(10, 10), scale=0.6)
        else:
            img = base.copy()
            for i, v in enumerate(lm):
                if v not in (None, "skip"):
                    p = (int(v[0] * s), int(v[1] * s))
                    cv2.circle(img, p, 6, (0, 255, 0), -1)
                    cv2.putText(img, str(i + 1), (p[0] + 7, p[1] - 7), cv2.FONT_HERSHEY_SIMPLEX,
                                0.6, (0, 255, 0), 2)
            for j, pts in enumerate(line_pts):
                for (u, v) in pts:
                    cv2.circle(img, (int(u * s), int(v * s)), 4,
                               (0, 255, 255) if j == st["line"] and phase == "lignes"
                               else (255, 255, 0), -1)
            if phase == "points":
                i = cur_lm()
                lines = [f"Point {i + 1}/{len(LANDMARKS)} : clique {ascii_txt(LANDMARKS[i][0])}",
                         f"S = pas visible   Retour arriere = annuler   "
                         f"Entree = passer aux lignes ({n_points()} points)   Echap = quitter"]
            else:
                j = st["line"]
                lines = [f"Ligne {j + 1}/{len(LINES)} : clique quelques points le long de : "
                         f"{ascii_txt(LINES[j][0])}",
                         f"(optionnel, {len(line_pts[j])} points)  N ou S = ligne suivante   "
                         f"Retour arriere = annuler   Entree = terminer"]
            if st["msg"]:
                lines.append(st["msg"])
            _banner(img, lines, origin=(10, 10), scale=0.6, warn=bool(st["msg"]))
            _draw_schema(img, lm, cur_lm(), phase, st["line"], line_pts)
        cv2.imshow(win, img)
        key = cv2.waitKeyEx(20)
        if key == -1:
            try:
                if cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                    sys.exit("Calibration annulee (fenetre fermee).")
            except cv2.error:
                sys.exit("Calibration annulee (fenetre fermee).")
            continue
        st["dirty"] = True
        k = key & 0xFF
        if k == 27:
            cv2.destroyAllWindows()
            sys.exit("Calibration annulee.")
        if phase == "verif":
            if k in (13, 10):
                cv2.destroyWindow(win)
                return st["result"]
            if k == 8:
                st["phase"] = "lignes"
            continue
        if k == 8:  # retour arriere
            if history:
                act = history.pop()
                if act[0] == "lm":
                    lm[act[1]] = None
                    st["phase"] = "points"
                elif act[0] == "skip":
                    lm[act[1]] = None
                    st["phase"] = "points"
                elif act[0] == "line":
                    line_pts[act[1]].pop()
                    st["line"] = act[1]
                    st["phase"] = "lignes"
                elif act[0] == "nextline":
                    st["line"] = act[1]
                    st["phase"] = "lignes"
                elif act[0] == "tolines":
                    st["phase"] = "points"
                    if cur_lm() is None:  # tout etait rempli : on annule aussi le dernier
                        if history:
                            prev = history.pop()
                            lm[prev[1]] = None
            st["msg"] = ""
            continue
        if phase == "points":
            if k in (ord("s"), ord("S")):
                i = cur_lm()
                lm[i] = "skip"
                history.append(("skip", i))
                if cur_lm() is None:
                    go_lines()
            elif k in (13, 10):
                if n_points() < 4:
                    st["msg"] = "Il faut au moins 4 points reperes (6 ou plus conseilles)"
                else:
                    go_lines()
        else:
            if k in (ord("n"), ord("N"), ord("s"), ord("S")):
                if st["line"] < len(LINES) - 1:
                    history.append(("nextline", st["line"]))
                    st["line"] += 1
                else:
                    do_fit()
            elif k in (13, 10):
                do_fit()
