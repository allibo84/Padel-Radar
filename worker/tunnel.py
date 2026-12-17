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

DNS_WAIT_S = 150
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
        self.stopping = False
        self.ready_url = None

    def _publish(self, url):
        try:
            self.sb.table("padel_pc").upsert(
                {"owner": self.owner, "upload_url": url, "vu_le": _now()},
                on_conflict="owner").execute()
        except Exception as e:
            self.log.warning(f"padel_pc non mis a jour : {e}")

    def _resolves(self, url):
        """L'adresse est-elle deja connue du DNS public ? (sinon le telephone echoue)"""
        import json
        import urllib.request
        host = url.split("//", 1)[1].split("/", 1)[0]
        try:
            with urllib.request.urlopen(f"https://dns.google/resolve?name={host}&type=A",
                                        timeout=8) as r:
                return json.load(r).get("Status") == 0
        except Exception:
            return False

    def _publish_when_ready(self, url, proc):
        """N'ecrit l'adresse dans padel_pc qu'une fois connue du DNS public. Si Cloudflare
        ne l'a pas creee apres DNS_WAIT_S (ca arrive), on relance cloudflared (nouvelle adresse)."""
        t0 = time.time()
        while time.time() - t0 < DNS_WAIT_S and not self.stopping and self.url == url:
            if self._resolves(url):
                self.log.info(f"Tunnel joignable apres {time.time() - t0:.0f} s : {url}")
                self.ready_url = url
                self._publish(url)
                return
            time.sleep(5)
        if self.url == url and not self.stopping and proc.poll() is None:
            self.log.warning(f"Adresse jamais creee par Cloudflare apres {DNS_WAIT_S} s, "
                             "relance du tunnel")
            proc.terminate()

    def _run_once(self):
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self.proc = subprocess.Popen(
            [str(self.exe), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", f"http://127.0.0.1:{self.port}"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace", creationflags=flags)
        self.tail = []
        for line in self.proc.stdout:          # cloudflared ecrit l'adresse dans son journal
            self.tail = (self.tail + [line.strip()])[-4:]
            m = URL_RE.search(line)
            if m and m.group(0) != self.url:
                with self.lock:
                    self.url = m.group(0)
                self.log.info(f"Tunnel public : {self.url} (attente du DNS...)")
                threading.Thread(target=self._publish_when_ready, args=(self.url, self.proc),
                                 daemon=True).start()
        return self.proc.wait()

    def _loop(self):
        delay = 5
        while not self.stopping:
            t0 = time.time()
            try:
                code = self._run_once()
                last = " | ".join(l for l in getattr(self, "tail", []) if "ERR" in l or "fail" in l)
                if "429" in last:      # Cloudflare limite les tunnels rapides : on patiente
                    delay = max(delay, 900)
                self.log.warning(f"cloudflared s'est arrete (code {code}){' : ' + last[:200] if last else ''}"
                                 f", relance dans {delay} s")
            except Exception as e:
                self.log.warning(f"cloudflared impossible a lancer : {e}")
            with self.lock:
                self.url = None
            if self.stopping:
                break
            if time.time() - t0 > 120:
                delay = 5
            time.sleep(delay)
            delay = min(delay * 2, 300)

    def _heartbeat(self):
        while not self.stopping:
            time.sleep(60)
            with self.lock:
                url = self.url if self.url == self.ready_url else None
            if url:
                self._publish(url)

    def start(self):
        threading.Thread(target=self._loop, name="tunnel", daemon=True).start()
        threading.Thread(target=self._heartbeat, name="tunnel-vu-le", daemon=True).start()

    def stop(self):
        self.stopping = True
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except Exception:
                self.proc.kill()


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
