"""
low_impact.py - pour que l'analyse ne rende pas le PC inutilisable.

A importer AVANT torch / cv2 / ultralytics :
    import low_impact; low_impact.apply()

- priorite du processus "inferieure a la normale" (Windows) : le PC reste reactif ;
- nombre de fils de calcul CPU limite (PADEL_CPU_THREADS, defaut 4) ;
- liberation de la memoire (RAM + carte graphique) apres une analyse : release().
"""

import gc
import os

_applied = False


def threads():
    try:
        return max(1, int(os.environ.get("PADEL_CPU_THREADS", "4")))
    except ValueError:
        return 4


def apply():
    global _applied
    if _applied:
        return
    _applied = True
    n = str(threads())
    for var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                "NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(var, n)
    if os.name == "nt" and os.environ.get("PADEL_LOW_PRIORITY", "1") == "1":
        try:
            import ctypes
            BELOW_NORMAL = 0x00004000
            k32 = ctypes.windll.kernel32
            k32.SetPriorityClass(k32.GetCurrentProcess(), BELOW_NORMAL)
        except Exception:
            pass
    try:
        import cv2
        cv2.setNumThreads(int(n))
    except Exception:
        pass
    try:
        import torch
        torch.set_num_threads(int(n))
    except Exception:
        pass


def release():
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass
