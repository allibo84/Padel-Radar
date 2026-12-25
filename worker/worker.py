#!/usr/bin/env python3
"""
worker.py - tourne en continu sur le PC.

Boucle toutes les PADEL_POLL_S secondes :
  1. Nouvelle video dans le dossier Google Drive synchronise (PADEL_INBOX) ?
     -> copie locale, extraction d'une image du terrain, envoi a Supabase,
        statut "a_calibrer", puis la video quitte le dossier Drive.
  2. Match passe au statut "pret" (coins cliques sur la page web) ?
     -> analyse avec padel_tracker, envoi des stats + carte de chaleur + positions,
        statut "termine" (ou "erreur").

Lancement :  python worker.py
Reglages  :  fichier .env a cote de ce script (voir .env.example)
"""

import gzip
import json
import logging
import os
import shutil
import sys
import time
import threading
import traceback
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import low_impact
low_impact.apply()   # priorite basse + threads limites, avant torch/cv2
try:  # Avast intercepte le HTTPS : utiliser le magasin de certificats Windows
    import truststore
    truststore.inject_into_ssl()
except Exception:
    pass

import cv2
from dotenv import load_dotenv
from supabase import create_client

import archive_results as ar
import deux_cameras as dc
import padel_tracker as pt

HERE = Path(__file__).resolve().parent
load_dotenv(HERE / ".env")


def env(name, default=None, required=False):
    val = os.environ.get(name, default)
    if required and not val:
        sys.exit(f"Variable manquante dans .env : {name}")
    return val


SUPABASE_URL = env("SUPABASE_URL", required=True)
SUPABASE_SERVICE_KEY = env("SUPABASE_SERVICE_KEY", required=True)
OWNER = env("PADEL_OWNER_ID", required=True)
INBOX = Path(env("PADEL_INBOX", required=True))
WORK = Path(env("PADEL_WORK", str(Path.home() / "padel_work")))
ARCHIVE = env("PADEL_ARCHIVE", "")          # vide = supprimer la video apres analyse
POLL = int(env("PADEL_POLL_S", "30"))
STRIDE = int(env("PADEL_STRIDE", "0"))      # 0 = auto (~12 images analysees / s)
MODEL = env("PADEL_MODEL", "yolo11s.pt")
DEVICE = env("PADEL_DEVICE", "0")           # 0 = carte NVIDIA, cpu = processeur
ANNOTATE = env("PADEL_ANNOTATE", "0") == "1"  # video annotee gardee en local
RESULTS_ARCHIVE = env("PADEL_RESULTS_ARCHIVE", "")  # copie des resultats (Freebox), vide = non
UPLOAD_ON = env("PADEL_UPLOAD", "1") == "1"          # reception des videos du telephone
UPLOAD_PORT = int(env("PADEL_UPLOAD_PORT", "8765"))
UPLOAD_MAX = int(float(env("PADEL_UPLOAD_MAX_GO", "20")) * 2**30)
PUBLISHABLE_KEY = env("PADEL_SUPABASE_PUBLISHABLE_KEY", "")  # sinon lue dans docs/config.js

DUO = env("PADEL_DEUX_CAMERAS", "1") == "1"         # fusion de deux telephones, 0 = non
DUO_DAYS = 3        # les deux videos d'un match arrivent a moins de 3 jours d'ecart

BUCKET = "padel"
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv"}
TABLE = "padel_matches"

VIDEOS_DIR = WORK / "videos"
RESULTS_DIR = WORK / "resultats"
STATE_FILE = WORK / "etat.json"
PENDING_ARCHIVE = WORK / ar.PENDING_NAME   # resultats a recopier quand l'archive revient
for d in (VIDEOS_DIR, RESULTS_DIR):
    d.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%d/%m %H:%M:%S",
    handlers=[logging.StreamHandler(), logging.FileHandler(WORK / "worker.log", encoding="utf-8")],
)
log = logging.getLogger("padel")
logging.getLogger("httpx").setLevel(logging.WARNING)   # pas une ligne par requete Supabase
sb = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)


# --------------------------------------------------------------------------- #
def now_iso():
    return datetime.now(timezone.utc).isoformat()


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"enregistres": {}}


def save_state(state):
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def update_match(match_id, **fields):
    fields["updated_at"] = now_iso()
    sb.table(TABLE).update(fields).eq("id", match_id).execute()


def upload(path_in_bucket, data, content_type):
    sb.storage.from_(BUCKET).upload(
        path_in_bucket, data, {"content-type": content_type, "upsert": "true"}
    )
    return path_in_bucket


def local_video(match_id):
    """Video en attente, ou deja archivee (cas d'une nouvelle calibration)."""
    found = list(VIDEOS_DIR.glob(f"{match_id}.*"))
    if not found and ARCHIVE:
        found = list(Path(ARCHIVE).glob(f"{match_id}_*"))
    return found[0] if found else None


# --------------------------------------------------------------------------- #
# Etape 1 : nouvelles videos dans le dossier Drive
# --------------------------------------------------------------------------- #
_sizes = {}
UPLOADED = set()                 # videos recues completes du telephone (pas d'attente)
WAKE = threading.Event()         # reveille la boucle des qu'une video arrive
STATE = {"enregistres": {}}


def on_upload_complete(path):
    UPLOADED.add(Path(path).name)
    WAKE.set()


def match_for_file(name):
    return STATE["enregistres"].get(name)


def _copie_finie(f, calme_s=30):
    """Copie terminee : rien d'ecrit depuis 30 s et personne n'a le fichier ouvert
    (copie USB ou reseau encore en cours = ouverture exclusive refusee)."""
    try:
        if time.time() - f.stat().st_mtime < calme_s:
            return False
    except OSError:
        return False
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wintypes.HANDLE
    h = k32.CreateFileW(str(f), 0x80000000, 0, None, 3, 0x80, None)  # GENERIC_READ, aucun partage
    if h in (None, wintypes.HANDLE(-1).value):
        return False
    k32.CloseHandle(h)
    return True


def stable_new_videos(state):
    """Videos dont la taille n'a pas bouge depuis le passage precedent."""
    ready = []
    if not INBOX.exists():
        log.warning(f"Dossier introuvable : {INBOX}")
        return ready
    for f in sorted(INBOX.iterdir()):
        if not f.is_file() or f.suffix.lower() not in VIDEO_EXT:
            continue
        if f.name in state["enregistres"]:
            continue
        try:
            size = f.stat().st_size
        except OSError:
            continue
        if f.name in UPLOADED:
            if size > 0:
                ready.append(f)
        elif size > 0 and _sizes.get(f.name) == size and _copie_finie(f):
            ready.append(f)
        _sizes[f.name] = size
    return ready


def extract_frame(video_path):
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError("video illisible")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    duration = n / fps if n else None
    target = int(min(5 * fps, n // 2)) if n else 0
    cap.set(cv2.CAP_PROP_POS_FRAMES, target)
    ok, frame = cap.read()
    if not ok:
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        ok, frame = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError("impossible de lire une image de la video")
    h, w = frame.shape[:2]
    scale = min(1.0, 1600 / w)
    small = cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ok, jpg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return jpg.tobytes(), w, h, duration


def register_video(f, state):
    log.info(f"Nouvelle video : {f.name}")
    row = sb.table(TABLE).insert({
        "owner": OWNER, "fichier": f.name, "titre": f.stem,
        "statut": "a_calibrer", "message": "Copie de la video...",
    }).execute().data[0]
    match_id = row["id"]
    state["enregistres"][f.name] = match_id
    save_state(state)

    try:
        dest = VIDEOS_DIR / f"{match_id}{f.suffix.lower()}"
        # meme disque : deplacement instantane (une video de 1 h 30 fait ~10 Go) ;
        # autre disque / Drive : copie puis suppression de l'original
        shutil.move(str(f), str(dest))
        jpg, w, h, duration = extract_frame(dest)
        frame_path = upload(f"{OWNER}/{match_id}/frame.jpg", jpg, "image/jpeg")
        update_match(match_id, frame_path=frame_path, frame_w=w, frame_h=h,
                     duree_s=round(duration, 1) if duration else None,
                     message="Clique les 4 coins du terrain sur la page web")
        log.info(f"  -> pret pour la calibration (match {match_id})")
    except Exception as e:
        log.error(f"  -> echec : {e}")
        update_match(match_id, statut="erreur", message=f"Preparation impossible : {e}")


# --------------------------------------------------------------------------- #
# Etape 2 : analyse des matchs calibres
# --------------------------------------------------------------------------- #
def archive_results(row, out_dir, suffix=""):
    """Copie sur la Freebox ; ne fait jamais echouer l'analyse."""
    if not RESULTS_ARCHIVE:
        return
    try:
        import re
        titre = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_",
                       str(row.get("titre") or Path(row["fichier"]).stem)).strip(" .")[:60]
        ar.archive(out_dir, ar.default_name(f"{titre}_{row['id'][:8]}{suffix}"), RESULTS_ARCHIVE,
                   PENDING_ARCHIVE, log)
    except Exception:
        log.error("Archive des resultats :\n" + traceback.format_exc())


def _duo_partner(row):
    """Match avec lequel celui-ci est deja fusionne, ou None."""
    st = row.get("stats") or {}
    return st.get("fusionne_dans") or ((st.get("meta") or {}).get("deux_cameras") or {}).get("avec")


def fuse_with_other_phone(match_id):
    """Cherche, parmi les matchs recents, la video de l'autre telephone (meme son) et fusionne.

    Le match garde est celui deja complete sur la page (noms, score), sinon le premier arrive.
    L'autre garde ses propres stats dans la base avec "fusionne_dans" : la page le masque, pour
    ne pas compter le match deux fois. Une erreur ici ne touche pas aux analyses deja faites."""
    try:
        row = sb.table(TABLE).select("*").eq("id", match_id).single().execute().data
        since = datetime.fromisoformat(row["created_at"]) - timedelta(days=DUO_DAYS)
        others = (sb.table(TABLE).select("*").eq("owner", OWNER).eq("statut", "termine")
                  .neq("id", match_id).gte("created_at", since.isoformat())
                  .order("created_at", desc=True).execute().data)
        for other in others:
            if _duo_partner(other) not in (None, match_id):
                continue
            if not (RESULTS_DIR / other["id"] / "detections.npz").exists() or not local_video(other["id"]):
                continue
            a, b = sorted((row, other), key=lambda r: (not r.get("infos"), r["created_at"]))
            log.info(f"Deux telephones ? {a['fichier']} + {b['fichier']}")
            out = RESULTS_DIR / f"{a['id']}_deux"
            try:
                stats = dc.fusionner(RESULTS_DIR / a["id"], RESULTS_DIR / b["id"], out,
                                     local_video(a["id"]), local_video(b["id"]), titre=a["fichier"])
            except dc.SonDifferent as e:
                log.info(f"  -> non : {e}")
                continue
            except dc.FusionImpossible as e:
                log.warning(f"  -> fusion impossible : {e}")
                update_match(match_id, message=f"Les deux vid\u00e9os n'ont pas pu \u00eatre fusionn\u00e9es : {e}")
                continue
            stats["meta"]["deux_cameras"]["avec"] = b["id"]
            (out / "stats.json").write_text(json.dumps(stats, indent=2, ensure_ascii=False, default=float),
                                            encoding="utf-8")
            heat = upload(f"{OWNER}/{a['id']}/heatmaps.png", (out / "heatmaps.png").read_bytes(), "image/png")
            pos = upload(f"{OWNER}/{a['id']}/positions.csv.gz",
                         gzip.compress((out / "positions.csv").read_bytes()), "application/gzip")
            update_match(a["id"], stats=json.loads(json.dumps(stats, default=float)), message=None,
                         heatmap_path=heat, positions_path=pos)
            update_match(b["id"], stats={**(b.get("stats") or {}), "fusionne_dans": a["id"]}, message=None)
            archive_results(a, out, "_deux_telephones")
            log.info(f"  -> fusionne : {stats['meta']['deux_cameras']}")
            return
    except Exception:
        log.error("Fusion de deux telephones :\n" + traceback.format_exc())


def analyse_match(row):
    match_id = row["id"]
    video = local_video(match_id)
    if video is None:
        update_match(match_id, statut="erreur", message="Video introuvable sur le PC")
        return
    coins = row.get("coins")
    # v1 : liste de 4 coins [u, v] normalises ; v2 : {version: 2, points: [{id, px}], lignes: [...]}
    is_v2 = isinstance(coins, dict) and int(coins.get("version", 1)) >= 2
    if is_v2:
        if len(coins.get("points") or []) < 4:
            update_match(match_id, statut="a_calibrer", message="Il faut au moins 4 points reperes")
            return
    elif not coins or len(coins) != 4:
        update_match(match_id, statut="a_calibrer", message="Coins manquants")
        return

    log.info(f"Analyse : {row['fichier']} ({match_id})")
    update_match(match_id, statut="en_cours", progression=0, message="Analyse en cours")

    cap = cv2.VideoCapture(str(video))
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    if is_v2:
        corners_px = coins  # denormalise dans padel_tracker avec la taille reelle de la video
    else:
        corners_px = [[float(x) * w, float(y) * h] for x, y in coins]

    out_dir = RESULTS_DIR / match_id
    out_dir.mkdir(parents=True, exist_ok=True)
    args = Namespace(video=str(video), out=str(out_dir), calib=None, model=MODEL,
                     conf=0.35, imgsz=1280, stride=STRIDE, start=0.0, max_seconds=None,
                     device=DEVICE, annotate=ANNOTATE, vignettes=True)

    last = {"pct": -1, "t": 0.0}

    def progress(frac):
        pct = int(frac * 95)
        if pct >= last["pct"] + 2 and time.time() - last["t"] > 10:
            last.update(pct=pct, t=time.time())
            try:
                update_match(match_id, progression=pct)
            except Exception:
                pass

    try:
        records, sample_times, meta = pt.process_video(args, corners_px=corners_px,
                                                        progress_cb=progress)
        if not sample_times:
            raise RuntimeError("aucune image analysee")
        meta["video"] = row["fichier"]
        stats = pt.write_outputs(records, sample_times, meta, out_dir)

        heat = upload(f"{OWNER}/{match_id}/heatmaps.png",
                      (out_dir / "heatmaps.png").read_bytes(), "image/png")
        pos = upload(f"{OWNER}/{match_id}/positions.csv.gz",
                     gzip.compress((out_dir / "positions.csv").read_bytes()),
                     "application/gzip")
        for n in range(1, 5):  # photo de chaque joueur (pour les nommer sur la page web)
            p = out_dir / f"joueur_{n}.jpg"
            if p.exists():
                try:
                    upload(f"{OWNER}/{match_id}/joueur_{n}.jpg", p.read_bytes(), "image/jpeg")
                except Exception as e:
                    log.warning(f"Vignette joueur {n} non envoyee : {e}")
        update_match(match_id, statut="termine", progression=100, message=None,
                     stats=json.loads(json.dumps(stats, default=float)),
                     heatmap_path=heat, positions_path=pos)
        log.info("  -> termine")

        archive_results(row, out_dir)

        if video.parent != VIDEOS_DIR:
            pass  # video deja archivee
        elif ARCHIVE:
            Path(ARCHIVE).mkdir(parents=True, exist_ok=True)
            shutil.move(str(video), str(Path(ARCHIVE) / f"{match_id}_{row['fichier']}"))
        else:
            video.unlink()
        if DUO:
            fuse_with_other_phone(match_id)
    except Exception as e:
        log.error("  -> erreur\n" + traceback.format_exc())
        update_match(match_id, statut="erreur", message=f"Erreur d'analyse : {e}")
    finally:
        low_impact.release()   # rend la RAM et la memoire de la carte graphique


def pending_matches():
    return (sb.table(TABLE).select("*").eq("owner", OWNER).eq("statut", "pret")
            .order("created_at").execute().data)


# --------------------------------------------------------------------------- #
def reset_interrupted():
    """Un match reste 'en_cours' si le PC s'est eteint pendant l'analyse : on le relance."""
    rows = sb.table(TABLE).select("id").eq("owner", OWNER).eq("statut", "en_cours").execute().data
    for r in rows:
        update_match(r["id"], statut="pret", message="Analyse relancee apres interruption")


def single_instance():
    """Un seul worker a la fois (demarrage automatique + lancement a la main)."""
    if os.name != "nt":
        return True
    import ctypes
    k32 = ctypes.windll.kernel32
    k32.CreateMutexW.restype = ctypes.c_void_p
    h = k32.CreateMutexW(None, False, "Local\\PadelRadarWorker")
    if k32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
        return False
    STATE["mutex"] = h                 # garde le verrou tant que le processus vit
    return True


def main():
    if not single_instance():
        log.warning("Un autre worker Padel Radar tourne deja : celui-ci attend (nouvel essai dans 1 min).")
        time.sleep(30)
        sys.exit(3)
    log.info(f"Worker demarre - surveillance de : {INBOX}")
    state = load_state()
    low_impact.keep_awake(True)   # pas de mise en veille tant que le worker tourne
    STATE["enregistres"] = state["enregistres"]   # meme dict, partage avec le serveur d'envoi
    reset_interrupted()
    if UPLOAD_ON:
        try:
            import upload_server as us
            key = PUBLISHABLE_KEY or us.publishable_key_from_config(HERE.parent / "docs")
            if not key:
                raise RuntimeError("cle publishable introuvable (PADEL_SUPABASE_PUBLISHABLE_KEY)")
            store = us.UploadStore(WORK, INBOX, UPLOAD_MAX, on_complete=on_upload_complete,
                                   match_lookup=match_for_file)
            us.start_server(UPLOAD_PORT, store, us.TokenChecker(SUPABASE_URL, key, OWNER))
            try:
                import tunnel
                tunnel.start(UPLOAD_PORT, sb, OWNER, HERE / "bin", log)
            except Exception as e:
                log.warning(f"Tunnel non demarre : {e}")
        except Exception:
            log.error("Serveur d'envoi non demarre :\n" + traceback.format_exc())
    while True:
        if RESULTS_ARCHIVE:
            try:
                ar.retry_pending(RESULTS_ARCHIVE, PENDING_ARCHIVE, log)
            except Exception:
                log.error("Archive en attente :\n" + traceback.format_exc())
        try:
            for f in stable_new_videos(state):
                register_video(f, state)
            for row in pending_matches():
                analyse_match(row)
        except KeyboardInterrupt:
            raise
        except Exception:
            log.error("Erreur dans la boucle :\n" + traceback.format_exc())
        WAKE.wait(POLL)   # attend POLL secondes, ou moins si une video vient d'arriver
        WAKE.clear()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("Arret demande.")
