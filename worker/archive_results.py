#!/usr/bin/env python3
"""
archive_results.py - copie les resultats d'une analyse (stats, positions, cartes de
chaleur, rapport, calibration...) vers l'archive (disque de la Freebox), SANS les videos.

Si l'archive est injoignable, le dossier est mis dans une file locale
(PADEL_WORK\\archive_en_attente) et sera recopie plus tard (retry_pending).
Une erreur de copie ne leve jamais d'exception vers l'appelant.

Utilisation manuelle :
    python archive_results.py <dossier_sortie> [--nom NOM]
Reglages (.env) : PADEL_RESULTS_ARCHIVE, PADEL_WORK
"""

import argparse
import logging
import os
import shutil
import sys
import threading
from datetime import datetime
from pathlib import Path

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv"}
PENDING_NAME = "archive_en_attente"
CHECK_TIMEOUT_S = 15      # le partage doit repondre en moins de 15 s
COPY_TIMEOUT_S = 300      # copie des petits fichiers : 5 min maximum


class ArchiveTimeout(Exception):
    pass


def _with_timeout(fn, timeout, what):
    """Lance fn dans un fil separe : un partage reseau bloque ne fige plus le programme."""
    box = {}

    def run():
        try:
            box["ok"] = fn()
        except BaseException as e:
            box["err"] = e
    t = threading.Thread(target=run, daemon=True, name=f"archive-{what}")
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise ArchiveTimeout(f"{what} : pas de reponse apres {timeout} s")
    if "err" in box:
        raise box["err"]
    return box.get("ok")


def reachable(dest) -> bool:
    """Le dossier d'archive repond-il vite ? (Freebox eteinte, Wi-Fi coupe -> False)"""
    try:
        return bool(_with_timeout(lambda: Path(dest).is_dir() or Path(dest).parent.is_dir(),
                                  CHECK_TIMEOUT_S, "verification"))
    except Exception:
        return False


def _ignore_videos(_dir, names):
    return [n for n in names if Path(n).suffix.lower() in VIDEO_EXT]


def _copy_tree(src: Path, dest_root: Path, name: str) -> Path:
    """Copie src -> dest_root/name via un dossier temporaire, puis renomme (pas de
    dossier a moitie copie visible). Ne remplace jamais un dossier existant."""
    dest_root.mkdir(parents=True, exist_ok=True)
    final = dest_root / name
    i = 2
    while final.exists():
        final = dest_root / f"{name}_{i}"
        i += 1
    tmp = dest_root / f".{final.name}.partiel"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(src, tmp, ignore=_ignore_videos)
    tmp.rename(final)
    return final


def default_name(match_id: str = "") -> str:
    stamp = datetime.now().strftime("%Y-%m-%d_%Hh%M")
    return f"{stamp}_{match_id}" if match_id else stamp


def archive(out_dir, name, dest, pending_dir, log=None) -> bool:
    """Archive out_dir sous dest/name. Retourne True si copie sur l'archive,
    False si mis en file d'attente locale (ou impossible). Ne leve pas d'exception."""
    log = log or logging.getLogger("padel")
    out_dir = Path(out_dir)
    if not dest:
        log.info("Archive des resultats : PADEL_RESULTS_ARCHIVE vide, rien a faire")
        return False
    if not out_dir.is_dir():
        log.error(f"Archive des resultats : dossier introuvable {out_dir}")
        return False
    try:
        if not reachable(dest):
            raise ArchiveTimeout(f"{dest} ne repond pas")
        final = _with_timeout(lambda: _copy_tree(out_dir, Path(dest), name),
                              COPY_TIMEOUT_S, "copie")
        log.info(f"Resultats archives : {final}")
        return True
    except Exception as e:
        log.warning(f"Archive injoignable ({e}) -> mise en attente locale")
    try:
        q = _copy_tree(out_dir, Path(pending_dir), name)
        log.info(f"  en attente : {q}")
    except Exception as e:
        log.error(f"  impossible de mettre en attente : {e}")
    return False


def retry_pending(dest, pending_dir, log=None) -> int:
    """Recopie les dossiers en attente vers l'archive. Retourne le nombre envoye."""
    log = log or logging.getLogger("padel")
    pending_dir = Path(pending_dir)
    if not dest or not pending_dir.is_dir():
        return 0
    if not any(p.is_dir() and not p.name.startswith(".") for p in pending_dir.iterdir()):
        return 0
    if not reachable(dest):
        return 0
    sent = 0
    for d in sorted(p for p in pending_dir.iterdir() if p.is_dir() and not p.name.startswith(".")):
        try:
            final = _with_timeout(lambda: _copy_tree(d, Path(dest), d.name),
                                  COPY_TIMEOUT_S, "copie")
        except Exception as e:
            log.warning(f"Archive toujours injoignable ({e}), nouvel essai au prochain tour")
            break
        shutil.rmtree(d, ignore_errors=True)  # copie locale en attente, desormais archivee
        log.info(f"Resultats en attente archives : {final}")
        sent += 1
    return sent


def main():
    here = Path(__file__).resolve().parent
    try:
        from dotenv import load_dotenv
        load_dotenv(here / ".env")
    except ImportError:
        pass
    ap = argparse.ArgumentParser(description="Archiver les resultats d'une analyse")
    ap.add_argument("dossier", help="dossier de sortie de padel_tracker")
    ap.add_argument("--nom", default=None, help="nom du sous-dossier (defaut : date_heure_dossier)")
    a = ap.parse_args()

    dest = os.environ.get("PADEL_RESULTS_ARCHIVE", "")
    work = Path(os.environ.get("PADEL_WORK", str(Path.home() / "padel_work")))
    work.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s",
                        datefmt="%d/%m %H:%M:%S",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(work / "worker.log", encoding="utf-8")])
    log = logging.getLogger("padel")
    pending = work / PENDING_NAME
    retry_pending(dest, pending, log)
    name = a.nom or default_name(Path(a.dossier).name)
    ok = archive(a.dossier, name, dest, pending, log)
    logging.shutdown()
    os._exit(0 if ok else 1)   # ne pas attendre un fil bloque sur le reseau


if __name__ == "__main__":
    main()
