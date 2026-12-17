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


def set_priority(pid, cls=0x00004000):
    """Change la priorite d'un processus Windows (BELOW_NORMAL par defaut)."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k32.OpenProcess(0x0200 | 0x0400, False, pid)   # SET_INFORMATION | QUERY_INFORMATION
    if not h:
        return False
    try:
        return bool(k32.SetPriorityClass(h, cls))
    finally:
        k32.CloseHandle(h)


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
            set_priority(os.getpid(), BELOW_NORMAL)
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


def keep_awake(on=True):
    """Empeche la mise en veille du PC (l'ecran peut s'eteindre) tant que on=True.
    Par l'API Windows uniquement : aucun reglage d'alimentation n'est modifie.
    A appeler depuis le fil principal (l'effet est lie au fil appelant)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(
            ctypes.c_uint(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)))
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
