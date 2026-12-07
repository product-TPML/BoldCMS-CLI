"""HTTP client for the Quintype CMS (Itsman-X) API.

Rules (see quintype-cms-api.md):
- every request carries `x-qt-client: Itsman-X` and the `qt-auth` cookie
- one re-login on 401, never a loop (serialised across threads); 5xx retried with backoff
  for GET only; a network error is retried only for reads (GET/HEAD, or a POST flagged
  write=False). A write that hit a network error is NEVER re-sent: its outcome is uncertain
- writes to a host that is not a sandbox are refused unless QT_ALLOW_LIVE_WRITES=1
- a failure raises CmsError; nothing is silently substituted
"""
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parent.parent


class CmsError(RuntimeError):
    def __init__(self, msg, status=None, body=None):
        super().__init__(msg)
        self.status, self.body = status, body


def env_path(profile=None):
    return ROOT / (f".env.{profile}" if profile else ".env")


def load_env(profile=None):
    env, p = {}, env_path(profile)
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith("QT_")})
    return env


def is_sandbox(base):
    return "sandbox" in (urlparse(base).hostname or "")


def write_backup(directory, stem, obj):
    """Write obj as JSON to <directory>/<stem>-<UTC time with ms>[-N].json without ever
    overwriting an existing file; returns the path as a string."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    now = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now)) + f"{int(now * 1000) % 1000:03d}"
    text = json.dumps(obj, indent=2, ensure_ascii=False)
    n = 0
    while True:
        p = directory / (f"{stem}-{stamp}" + (f"-{n}" if n else "") + ".json")
        try:
            with open(p, "x", encoding="utf-8") as f:
                f.write(text)
            return str(p)
        except FileExistsError:
            n += 1


class Cms:
    def __init__(self, base, username=None, password=None, session_file=None, timeout=60):
        self.base = base.rstrip("/")
        self.username, self.password = username, password
        self.timeout = timeout
        self.session_file = Path(session_file) if session_file else None
        self.s = requests.Session()
        self.s.headers["x-qt-client"] = "Itsman-X"
        self._login_lock = threading.Lock()
        self.allow_live_writes = os.environ.get("QT_ALLOW_LIVE_WRITES") == "1"
        self._load_session()

    @classmethod
    def from_env(cls, profile=None):
        env = load_env(profile)
        base = env.get("QT_CMS_BASE_URL")
        if not base:
            raise CmsError(f"QT_CMS_BASE_URL missing ({env_path(profile)})")
        name = profile or "default"
        return cls(base, env.get("QT_CMS_USERNAME"), env.get("QT_CMS_PASSWORD"),
                   session_file=ROOT / f"session.{name}.json")

    # --- session -------------------------------------------------------
    def _load_session(self):
        if self.session_file and self.session_file.exists():
            try:
                d = json.loads(self.session_file.read_text(encoding="utf-8"))
                if d.get("base") == self.base and d.get("qt-auth"):
                    self.s.cookies.set("qt-auth", d["qt-auth"])
            except (ValueError, OSError):
                pass

    def _save_session(self):
        if self.session_file and "qt-auth" in self.s.cookies:
            self.session_file.write_text(json.dumps(
                {"base": self.base, "qt-auth": self.s.cookies["qt-auth"]}), encoding="utf-8")

    def login(self):
        if not (self.username and self.password):
            raise CmsError("QT_CMS_USERNAME / QT_CMS_PASSWORD not set")
        try:
            r = self.s.post(f"{self.base}/api/member/login",
                            json={"username": self.username, "password": self.password},
                            timeout=self.timeout)
        except requests.RequestException as e:
            raise CmsError(f"login failed: {type(e).__name__}: {e}") from e
        if r.status_code == 401:
            raise CmsError("login failed: bad credentials", 401, r.text)
        if not r.ok:
            raise CmsError(f"login failed: HTTP {r.status_code}", r.status_code, r.text)
        if "qt-auth" not in self.s.cookies:
            raise CmsError("login returned no qt-auth cookie (SSO-only account?)")
        self._save_session()

    def logout(self):
        self.s.cookies.clear()
        if self.session_file and self.session_file.exists():
            self.session_file.unlink()

    # --- requests ------------------------------------------------------
    def check_write(self, method, path, write=None):
        """Raise CmsError if this request would be a write refused on this host. Needs no
        network; call it before any side effect that precedes the real request (uploads)."""
        if write is None:
            write = method.upper() not in ("GET", "HEAD")
        if write and not is_sandbox(self.base) and not self.allow_live_writes:
            raise CmsError(f"refusing {method} {path} on live site {self.base}: "
                           "set QT_ALLOW_LIVE_WRITES=1 to allow writes outside a sandbox")

    _guard = check_write

    def _relogin(self, stale_token):
        """Log in again unless another thread already replaced the stale cookie."""
        with self._login_lock:
            if self.s.cookies.get("qt-auth") != stale_token:
                return
            self.s.cookies.clear()
            self.login()

    def request(self, method, path, *, write=None, raw=False, **kw):
        """write=False marks a POST that only reads (e.g. /api/workspace)."""
        self.check_write(method, path, write)
        is_read = method.upper() in ("GET", "HEAD") or write is False
        url = path if path.startswith("http") else f"{self.base}{path}"
        relogged = False
        for attempt in range(4):
            if "qt-auth" not in self.s.cookies and not relogged and self.username:
                self._relogin(None)
                relogged = True
            token = self.s.cookies.get("qt-auth")
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
            except requests.RequestException as e:
                if not is_read:
                    raise CmsError(
                        f"{method} {path}: {type(e).__name__}: {e}. The outcome is uncertain: the "
                        "server may have applied this change. Check the current state before "
                        "retrying; it was NOT re-sent.") from e
                if attempt == 3:
                    raise CmsError(f"{method} {path}: {e}") from e
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 401 and not relogged:
                relogged = True
                self._relogin(token)
                continue
            if r.status_code >= 500 and attempt < 3 and is_read:
                time.sleep(2 ** attempt)
                continue
            if r.status_code in (403, 429):
                raise CmsError(f"{r.status_code} on {path}: stopping", r.status_code, r.text)
            if not r.ok:
                raise CmsError(f"{method} {path} -> HTTP {r.status_code}: {r.text[:300]}",
                               r.status_code, r.text)
            if raw:
                return r
            if not r.content:
                return None
            try:
                return r.json()
            except ValueError:
                return r.text
        raise CmsError(f"giving up on {path}")

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self.request("POST", path, json=json, **kw)

    def put(self, path, json=None, **kw):
        return self.request("PUT", path, json=json, **kw)

    def patch(self, path, json=None, **kw):
        return self.request("PATCH", path, json=json, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def whoami(self):
        return self.get("/api/auth/v1/users/me")["user"]
