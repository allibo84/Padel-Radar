"""reid.py - apparence des joueurs par re-identification (OSNet x0.25, poids MSMT17).

Sert a retrouver qui est qui apres une coupure de montage, un changement de cote ou un
joueur perdu (identites.py). Actif par defaut si le fichier de poids est present.
- PADEL_REID       : auto (defaut, actif si les poids existent), 1 (exige), 0 (desactive)
- PADEL_REID_POIDS : fichier osnet_x0_25_msmt17.pt (defaut : a cote de ce fichier)
Le reseau lui-meme est dans osnet.py (aucune bibliotheque supplementaire).
Si quelque chose manque, l'analyse continue sans ReID (message dans la console).
"""
import os
import sys

import cv2
import numpy as np

_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


class ReID:
    def __init__(self, weights, device=None):
        import torch
        import osnet
        self.torch = torch
        self.dev = "cuda" if torch.cuda.is_available() and device != "cpu" else "cpu"
        self.model = osnet.osnet_x0_25(weights).to(self.dev)

    def embed(self, frame, boxes):
        """Un vecteur 512 normalise par boite (ou None si la boite est trop petite)."""
        crops, idx = [], []
        h, w = frame.shape[:2]
        for i, b in enumerate(boxes):
            x1, y1, x2, y2 = [int(v) for v in b]
            x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
            if x2 - x1 < 6 or y2 - y1 < 12:
                continue
            c = cv2.resize(frame[y1:y2, x1:x2], (128, 256))[:, :, ::-1].astype(np.float32) / 255.0
            crops.append((c - _MEAN) / _STD)
            idx.append(i)
        out = [None] * len(boxes)
        if not crops:
            return out
        x = self.torch.from_numpy(np.stack(crops).transpose(0, 3, 1, 2)).to(self.dev)
        with self.torch.no_grad():
            f = self.model(x).float().cpu().numpy()
        f /= np.maximum(np.linalg.norm(f, axis=1, keepdims=True), 1e-6)
        for k, i in enumerate(idx):
            out[i] = f[k]
        return out


def from_env():
    mode = os.environ.get("PADEL_REID", "auto").strip().lower()
    if mode in ("0", "non", "off", "false"):
        return None
    here = os.path.dirname(os.path.abspath(__file__))
    weights = os.environ.get("PADEL_REID_POIDS", os.path.join(here, "osnet_x0_25_msmt17.pt"))
    if not os.path.exists(weights):
        print(f"ReID indisponible (poids absents : {weights}) : noms par le suivi seul")
        return None
    try:
        r = ReID(weights)
        print(f"ReID actif (OSNet x0.25, {r.dev})")
        return r
    except Exception as e:
        print(f"ReID indisponible, analyse sans ReID : {e}")
        return None
