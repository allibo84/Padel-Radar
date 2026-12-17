#!/usr/bin/env python3
"""
upload_server.py - reception des videos envoyees depuis la page web (telephone).

Ecoute UNIQUEMENT sur 127.0.0.1 ; l'acces depuis Internet passe par le tunnel
(cloudflared) qui se connecte a ce port en local.

Routes (contrat de docs/app.js) :
  GET  /ping              -> {ok: true}                       (sans jeton)
  POST /uploads           {nom, taille, type} -> {id, recu}
  GET  /uploads/{id}      -> {recu, taille, termine, match_id}
  PUT  /uploads/{id}      morceau, en-tete Content-Range: bytes debut-fin/total -> {recu}
                          409 + {recu} si debut != recu (le telephone repart de la)
Toutes les routes sauf /ping et OPTIONS exigent Authorization: Bearer <jeton Supabase>
du proprietaire (PADEL_OWNER_ID), verifie aupres de Supabase (cache 60 s).

Etat sur disque (PADEL_WORK\\uploads\\<id>.json + <id>.part) : un envoi reprend
apres un redemarrage du PC. Fichier complet -> deplace (atomique) dans le dossier
d'arrivee, puis on_complete(chemin) le fait enregistrer par le worker.
"""

import json
import logging
import os
import re
import threading
import time
import unicodedata
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".mkv"}
MAX_CHUNK = 64 * 1024 * 1024
log = logging.getLogger("padel")


def _https_session():
    import requests
    try:  # Avast intercepte le HTTPS : on utilise le magasin de certificats Windows
        import truststore
        truststore.inject_into_ssl()
    except Exception:
        pass
    return requests.Session()


def safe_name(nom):
    nom = unicodedata.normalize("NFKD", str(nom)).encode("ascii", "ignore").decode()
    nom = Path(nom.replace("\\", "/")).name
    nom = re.sub(r"[^A-Za-z0-9._ -]+", "_", nom).strip(" .")
    stem, ext = os.path.splitext(nom)
    return (stem[:80] or "video") + ext.lower()


class TokenChecker:
    """Verifie un jeton Supabase : il doit appartenir a PADEL_OWNER_ID."""

    def __init__(self, supabase_url, publishable_key, owner_id, ttl=60):
        self.url = supabase_url.rstrip("/") + "/auth/v1/user"
        self.key = publishable_key
        self.owner = owner_id
        self.ttl = ttl
        self.cache = {}
        self.lock = threading.Lock()
        self.http = None

    def ok(self, token):
        if not token:
            return False
        now = time.time()
        with self.lock:
            hit = self.cache.get(token)
            if hit and hit[1] > now:
                return hit[0]
        try:
            if self.http is None:
                self.http = _https_session()
            r = self.http.get(self.url, headers={"apikey": self.key,
                                                 "Authorization": f"Bearer {token}"}, timeout=10)
            good = r.status_code == 200 and r.json().get("id") == self.owner
        except Exception as e:
            log.warning(f"Verification du jeton impossible : {e}")
            return False
        with self.lock:
            if len(self.cache) > 200:
                self.cache.clear()
            self.cache[token] = (good, now + (self.ttl if good else 10))
        return good


class UploadStore:
    def __init__(self, work_dir, inbox, max_bytes, on_complete=None, match_lookup=None):
        self.dir = Path(work_dir) / "uploads"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.inbox = Path(inbox)
        self.max_bytes = max_bytes
        self.on_complete = on_complete
        self.match_lookup = match_lookup
        self.locks = {}
        self.glock = threading.Lock()

    def _lock(self, uid):
        with self.glock:
            return self.locks.setdefault(uid, threading.Lock())

    def _meta_path(self, uid):
        return self.dir / f"{uid}.json"

    def load(self, uid):
        if not re.fullmatch(r"[0-9a-f]{32}", uid or ""):
            return None
        p = self._meta_path(uid)
        if not p.exists():
            return None
        m = json.loads(p.read_text(encoding="utf-8"))
        part = self.dir / f"{uid}.part"
        if not m.get("termine_fichier"):
            m["recu"] = part.stat().st_size if part.exists() else 0  # la verite est sur le disque
        return m

    def save(self, m):
        p = self._meta_path(m["id"])
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)

    def create(self, nom, taille, typ):
        nom = safe_name(nom)
        ext = Path(nom).suffix.lower()
        if ext not in VIDEO_EXT and not str(typ or "").startswith("video/"):
            raise ValueError("seules les videos sont acceptees")
        if ext not in VIDEO_EXT:
            nom = Path(nom).stem + ".mp4"
        taille = int(taille)
        if taille <= 0 or taille > self.max_bytes:
            raise ValueError(f"taille refusee (max {self.max_bytes / 2**30:.3g} Go)")
        uid = uuid.uuid4().hex
        m = {"id": uid, "nom": nom, "taille": taille, "recu": 0, "cree_le": time.time(),
             "termine_fichier": False, "fichier_final": None}
        (self.dir / f"{uid}.part").touch()
        self.save(m)
        log.info(f"Envoi annonce depuis le telephone : {nom} ({taille / 1e6:.0f} Mo)")
        return m

    def status(self, m):
        match_id = None
        if m.get("termine_fichier") and self.match_lookup and m.get("fichier_final"):
            match_id = self.match_lookup(Path(m["fichier_final"]).name)
        return {"recu": m["recu"], "taille": m["taille"],
                "termine": bool(m.get("termine_fichier") and match_id), "match_id": match_id}

    def write_chunk(self, uid, start, end, total, stream, length):
        """Retourne (code_http, corps)."""
        with self._lock(uid):
            m = self.load(uid)
            if m is None:
                return 404, {"erreur": "envoi inconnu"}
            if total != m["taille"] or end < start or end >= m["taille"] or \
               length != end - start + 1 or length > MAX_CHUNK:
                return 400, {"erreur": "Content-Range invalide", "recu": m["recu"]}
            if m.get("termine_fichier"):
                return 409, {"recu": m["recu"]}
            if start != m["recu"]:
                return 409, {"recu": m["recu"]}
            part = self.dir / f"{uid}.part"
            written = 0
            with open(part, "ab") as f:
                while written < length:
                    buf = stream.read(min(1024 * 1024, length - written))
                    if not buf:
                        break
                    f.write(buf)
                    written += len(buf)
                f.flush()
                os.fsync(f.fileno())
            if written != length:  # coupure : on retire le morceau incomplet
                with open(part, "r+b") as f:
                    f.truncate(start)
                return 400, {"erreur": "morceau incomplet", "recu": start}
            m["recu"] = start + length
            if m["recu"] >= m["taille"]:
                self._finish(m, part)
            self.save(m)
            return 200, {"recu": m["recu"]}

    def _finish(self, m, part):
        self.inbox.mkdir(parents=True, exist_ok=True)
        stem, ext = os.path.splitext(m["nom"])
        dest = self.inbox / m["nom"]
        i = 2
        while dest.exists() or (self.match_lookup and self.match_lookup(dest.name)):
            dest = self.inbox / f"{stem}_{i}{ext}"   # nom deja pris (ou deja analyse)
            i += 1
        try:
            os.replace(part, dest)          # meme disque : deplacement atomique
        except OSError:                     # autre disque : copie puis renommage
            tmp = dest.with_suffix(dest.suffix + ".partiel")
            import shutil
            shutil.copyfile(part, tmp)
            os.replace(tmp, dest)
            part.unlink(missing_ok=True)
        m["termine_fichier"] = True
        m["fichier_final"] = str(dest)
        log.info(f"Video recue du telephone : {dest.name}")
        if self.on_complete:
            try:
                self.on_complete(dest)
            except Exception as e:
                log.error(f"Enregistrement de la video recue : {e}")


def make_handler(store, checker):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "PadelRadar"

        def log_message(self, fmt, *a):  # pas de journal par requete
            pass

        def _cors(self):
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
            self.send_header("Access-Control-Allow-Headers",
                             "Authorization, Content-Type, Content-Range")
            self.send_header("Access-Control-Max-Age", "600")

        def _json(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _drain(self):
            n = int(self.headers.get("Content-Length") or 0)
            while n > 0:
                b = self.rfile.read(min(n, 1024 * 1024))
                if not b:
                    break
                n -= len(b)

        def _auth(self):
            h = self.headers.get("Authorization", "")
            tok = h[7:].strip() if h.lower().startswith("bearer ") else ""
            if checker.ok(tok):
                return True
            self._drain()
            self._json(401, {"erreur": "non autorise"})
            return False

        def _uid(self):
            m = re.fullmatch(r"/uploads/([0-9a-f]{32})/?", self.path.split("?")[0])
            return m.group(1) if m else None

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/ping", "/ping/"):
                return self._json(200, {"ok": True})
            if not self._auth():
                return
            uid = self._uid()
            m = store.load(uid) if uid else None
            if m is None:
                return self._json(404, {"erreur": "envoi inconnu"})
            self._json(200, store.status(m))

        def do_POST(self):
            if self.path.split("?")[0].rstrip("/") != "/uploads":
                self._drain()
                return self._json(404, {"erreur": "route inconnue"})
            if not self._auth():
                return
            n = int(self.headers.get("Content-Length") or 0)
            if n > 10000:
                self._drain()
                return self._json(413, {"erreur": "trop gros"})
            try:
                d = json.loads(self.rfile.read(n) or b"{}")
                m = store.create(d.get("nom", "video.mp4"), d.get("taille", 0), d.get("type", ""))
            except Exception as e:
                return self._json(400, {"erreur": str(e)})
            self._json(200, {"id": m["id"], "recu": 0})

        def do_PUT(self):
            uid = self._uid()
            if not uid:
                self._drain()
                return self._json(404, {"erreur": "route inconnue"})
            if not self._auth():
                return
            cr = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", self.headers.get("Content-Range", "").strip())
            length = int(self.headers.get("Content-Length") or -1)
            if not cr or length < 0:
                self._drain()
                return self._json(400, {"erreur": "Content-Range ou Content-Length manquant"})
            start, end, total = map(int, cr.groups())
            m = store.load(uid)
            if m is not None and start != m["recu"]:
                self._drain()
                return self._json(409, {"recu": m["recu"]})
            code, body = store.write_chunk(uid, start, end, total, self.rfile, length)
            if code != 200 and code != 409:
                self.close_connection = True
            self._json(code, body)

    return H


def start_server(port, store, checker):
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(store, checker))
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, name="upload-server", daemon=True)
    t.start()
    log.info(f"Serveur d'envoi pret sur http://127.0.0.1:{port}")
    return srv


def publishable_key_from_config(docs_dir):
    """Lit la cle publishable (publique) de docs/config.js."""
    try:
        txt = (Path(docs_dir) / "config.js").read_text(encoding="utf-8")
        m = re.search(r"SUPABASE_ANON_KEY\s*:\s*\"([^\"]+)\"", txt)
        return m.group(1) if m else None
    except OSError:
        return None
