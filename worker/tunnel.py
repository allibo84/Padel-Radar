#!/usr/bin/env python3
"""
tunnel.py - rend le serveur d'envoi local joignable depuis le telephone.

Lance  bin\\cloudflared.exe tunnel --url http://127.0.0.1:<port>  (tunnel "quick",
sans compte Cloudflare), lit l'adresse https://xxx.trycloudflare.com qu'il affiche,
l'ecrit dans la table padel_pc (owner, upload_url, vu_le) et rafraichit vu_le
chaque minute. Si cloudflared s'arrete, il est relance (l'adresse change alors,
et la table est mise a jour).

Si bin\\cloudflared.exe n'existe pas : rien n'est lance (message dans le journal).
Desactivable avec PADEL_TUNNEL=0 dans .env.
"""

import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def _now():
    return datetime.now(timezone.utc).isoformat()


class Tunnel:
    def __init__(self, port, sb, owner, bin_dir, log):
        self.port, self.sb, self.owner, self.log = port, sb, owner, log
        self.exe = Path(bin_dir) / "cloudflared.exe"
        self.url = None
        self.proc = None
        self.lock = threading.Lock()

    def _publish(self, url):
        try:
            self.sb.table("padel_pc").upsert(
                {"owner": self.owner, "upload_url": url, "vu_le": _now()},
                on_conflict="owner").execute()
        except Exception as e:
            self.log.warning(f"padel_pc non mis a jour : {e}")

    def _run_once(self):
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.proc = subprocess.Popen(
            [str(self.exe), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{self.port}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace", creationflags=flags)
        for line in self.proc.stdout:          # cloudflared ecrit l'adresse dans son journal
            m = URL_RE.search(line)
            if m and m.group(0) != self.url:
                with self.lock:
                    self.url = m.group(0)
                self.log.info(f"Tunnel public : {self.url}")
                self._publish(self.url)
        return self.proc.wait()

    def _loop(self):
        delay = 5
        while True:
            t0 = time.time()
            try:
                code = self._run_once()
                self.log.warning(f"cloudflared s'est arrete (code {code}), relance dans {delay} s")
            except Exception as e:
                self.log.warning(f"cloudflared impossible a lancer : {e}")
            with self.lock:
                self.url = None
            if time.time() - t0 > 300:
                delay = 5
            time.sleep(delay)
            delay = min(delay * 2, 300)

    def _heartbeat(self):
        while True:
            time.sleep(60)
            with self.lock:
                url = self.url
            if url:
                self._publish(url)

    def start(self):
        threading.Thread(target=self._loop, name="tunnel", daemon=True).start()
        threading.Thread(target=self._heartbeat, name="tunnel-vu-le", daemon=True).start()

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


def start(port, sb, owner, bin_dir, log):
    if os.environ.get("PADEL_TUNNEL", "1") == "0":
        log.info("Tunnel desactive (PADEL_TUNNEL=0)")
        return None
    t = Tunnel(port, sb, owner, bin_dir, log)
    if not t.exe.exists():
        log.info(f"Tunnel non lance : {t.exe} absent (envoi depuis le telephone indisponible)")
        return None
    t.start()
    return t
