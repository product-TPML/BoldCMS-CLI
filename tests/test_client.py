import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

from qt.client import Cms, CmsError, is_sandbox, write_backup

PW = "S3cret-pw!"
COOKIE = "cookie-value-123"


def resp(status=200, body=None, text=None):
    r = mock.Mock()
    r.status_code = status
    r.ok = status < 400
    r.text = text if text is not None else json.dumps(body if body is not None else {})
    r.content = r.text.encode()
    r.json = lambda: json.loads(r.text)
    return r


def cms_with(base="https://dh-sandbox.quintype.com", session_file=None, **kw):
    c = Cms(base, "user", PW, session_file=session_file, **kw)
    c.allow_live_writes = False
    c.s.cookies.set("qt-auth", COOKIE)
    return c


@mock.patch("qt.client.time.sleep", lambda s: None)
class Retry(unittest.TestCase):
    def test_get_retried_after_network_error(self):
        c = cms_with()
        with mock.patch.object(c.s, "request",
                               side_effect=[requests.ReadTimeout("t"), resp(200, {"ok": 1})]) as req:
            self.assertEqual(c.get("/api/x"), {"ok": 1})
        self.assertEqual(req.call_count, 2)

    def test_read_only_post_retried(self):
        c = cms_with()
        c.allow_live_writes = False
        with mock.patch.object(c.s, "request",
                               side_effect=[requests.ConnectionError("c"), resp(200, {"ok": 1})]) as req:
            self.assertEqual(c.post("/api/workspace", json={}, write=False), {"ok": 1})
        self.assertEqual(req.call_count, 2)

    def test_writes_never_resent_after_network_error(self):
        for method in ("post", "put", "patch", "delete"):
            c = cms_with()
            with mock.patch.object(c.s, "request", side_effect=[requests.ReadTimeout("slow"),
                                                                 resp(200, {})]) as req:
                with self.assertRaises(CmsError) as cm:
                    getattr(c, method)("/api/story/new/story-version")
            self.assertEqual(req.call_count, 1, method)
            self.assertIn("uncertain", str(cm.exception))
            self.assertIn("Check", str(cm.exception))

    def test_get_gives_up_after_four_attempts(self):
        c = cms_with()
        with mock.patch.object(c.s, "request", side_effect=requests.ConnectionError("down")) as req:
            with self.assertRaises(CmsError):
                c.get("/api/x")
        self.assertEqual(req.call_count, 4)

    def test_5xx_retried_for_get_only(self):
        c = cms_with()
        with mock.patch.object(c.s, "request", side_effect=[resp(502, text="bad"), resp(200, {"a": 1})]) as req:
            self.assertEqual(c.get("/api/x"), {"a": 1})
        self.assertEqual(req.call_count, 2)
        with mock.patch.object(c.s, "request", side_effect=[resp(502, text="bad"), resp(200, {})]) as req:
            with self.assertRaises(CmsError):
                c.post("/api/x", json={})
        self.assertEqual(req.call_count, 1)

    def test_403_and_429_stop(self):
        for code in (403, 429):
            c = cms_with()
            with mock.patch.object(c.s, "request", return_value=resp(code, text="no")) as req:
                with self.assertRaises(CmsError) as cm:
                    c.get("/api/x")
            self.assertEqual((req.call_count, cm.exception.status), (1, code))


class LiveWriteGuard(unittest.TestCase):
    def test_writes_refused_before_any_request_on_live_host(self):
        c = cms_with("https://prajavani.quintype.com")
        with mock.patch.object(c.s, "request") as req:
            for m in ("post", "put", "patch", "delete"):
                with self.assertRaises(CmsError) as cm:
                    getattr(c, m)("/api/x")
                self.assertIn("refusing", str(cm.exception))
        req.assert_not_called()

    def test_reads_and_flagged_read_posts_allowed_on_live_host(self):
        c = cms_with("https://prajavani.quintype.com")
        with mock.patch.object(c.s, "request", return_value=resp(200, {"a": 1})) as req:
            c.get("/api/x")
            c.post("/api/workspace", json={}, write=False)
        self.assertEqual(req.call_count, 2)

    def test_override_env_flag_and_check_write(self):
        c = cms_with("https://prajavani.quintype.com")
        with self.assertRaises(CmsError):
            c.check_write("POST", "/api/media-library-elements")
        c.allow_live_writes = True
        c.check_write("POST", "/api/media-library-elements")
        self.assertTrue(is_sandbox("https://dh-sandbox.quintype.com"))
        self.assertFalse(is_sandbox("https://prajavani.quintype.com"))


class Relogin(unittest.TestCase):
    def test_single_relogin_on_401_then_retry(self):
        c = cms_with()

        def login():
            c.s.cookies.set("qt-auth", "fresh")
        with mock.patch.object(c, "login", side_effect=login) as lg, \
                mock.patch.object(c.s, "request", side_effect=[resp(401, text="x"), resp(200, {"ok": 1})]) as req:
            self.assertEqual(c.get("/api/x"), {"ok": 1})
        self.assertEqual((lg.call_count, req.call_count), (1, 2))

    def test_second_401_is_an_error_not_a_loop(self):
        c = cms_with()
        with mock.patch.object(c, "login", side_effect=lambda: c.s.cookies.set("qt-auth", "fresh")) as lg, \
                mock.patch.object(c.s, "request", return_value=resp(401, text="no")) as req:
            with self.assertRaises(CmsError) as cm:
                c.get("/api/x")
        self.assertEqual((lg.call_count, req.call_count, cm.exception.status), (1, 2, 401))

    def test_concurrent_401s_log_in_once(self):
        c = cms_with()
        barrier = threading.Barrier(4)
        logins = []

        def login():
            logins.append(1)
            time.sleep(0.05)
            c.s.cookies.set("qt-auth", "fresh")

        def request(method, url, **kw):
            if c.s.cookies.get("qt-auth") == COOKIE:
                barrier.wait(timeout=5)       # all four see the expired cookie together
                return resp(401, text="expired")
            return resp(200, {"ok": 1})
        errors = []

        def work():
            try:
                self.assertEqual(c.get("/api/x"), {"ok": 1})
            except Exception as e:   # noqa
                errors.append(e)
        with mock.patch.object(c, "login", side_effect=login), mock.patch.object(c.s, "request", side_effect=request):
            ts = [threading.Thread(target=work) for _ in range(4)]
            [t.start() for t in ts]
            [t.join() for t in ts]
        self.assertEqual(errors, [])
        self.assertEqual(len(logins), 1)


class SessionFile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.f = Path(self.tmp.name, "session.json")

    def test_login_saves_and_new_client_loads(self):
        c = Cms("https://dh-sandbox.quintype.com", "u", PW, session_file=self.f)

        def post(url, **kw):
            c.s.cookies.set("qt-auth", COOKIE)
            return resp(200, {})
        with mock.patch.object(c.s, "post", side_effect=post):
            c.login()
        self.assertEqual(json.loads(self.f.read_text(encoding="utf-8")),
                         {"base": "https://dh-sandbox.quintype.com", "qt-auth": COOKIE})
        self.assertNotIn(PW, self.f.read_text(encoding="utf-8"))
        again = Cms("https://dh-sandbox.quintype.com", "u", PW, session_file=self.f)
        self.assertEqual(again.s.cookies.get("qt-auth"), COOKIE)

    def test_session_for_another_base_or_corrupt_file_is_ignored(self):
        self.f.write_text(json.dumps({"base": "https://other.example", "qt-auth": "x"}), encoding="utf-8")
        self.assertIsNone(Cms("https://dh-sandbox.quintype.com", session_file=self.f).s.cookies.get("qt-auth"))
        self.f.write_text("{not json", encoding="utf-8")
        self.assertIsNone(Cms("https://dh-sandbox.quintype.com", session_file=self.f).s.cookies.get("qt-auth"))

    def test_logout_removes_file(self):
        self.f.write_text(json.dumps({"base": "https://dh-sandbox.quintype.com", "qt-auth": "x"}), encoding="utf-8")
        c = Cms("https://dh-sandbox.quintype.com", session_file=self.f)
        c.logout()
        self.assertFalse(self.f.exists())
        self.assertNotIn("qt-auth", c.s.cookies)

    def test_write_backup_never_overwrites(self):
        paths = {write_backup(Path(self.tmp.name, "bk"), "x-1", {"n": i}) for i in range(6)}
        self.assertEqual(len(paths), 6)


@mock.patch("qt.client.time.sleep", lambda s: None)
class NoCredentialsInErrors(unittest.TestCase):
    def check(self, text):
        self.assertNotIn(PW, text)
        self.assertNotIn(COOKIE, text)

    def test_login_failures(self):
        for r in (resp(401, text="denied"), resp(500, text="oops")):
            c = Cms("https://dh-sandbox.quintype.com", "user", PW)
            with mock.patch.object(c.s, "post", return_value=r):
                with self.assertRaises(CmsError) as cm:
                    c.login()
            self.check(str(cm.exception))

    def test_login_network_error_is_cmserror(self):
        c = Cms("https://dh-sandbox.quintype.com", "user", PW)
        with mock.patch.object(c.s, "post", side_effect=requests.ConnectionError("no route")):
            with self.assertRaises(CmsError) as cm:
                c.login()
        self.check(str(cm.exception))

    def test_request_errors(self):
        c = cms_with()
        with mock.patch.object(c.s, "request", side_effect=requests.ReadTimeout("slow")):
            with self.assertRaises(CmsError) as cm:
                c.post("/api/x", json={"password": PW})
        self.check(str(cm.exception))
        with mock.patch.object(c.s, "request", return_value=resp(422, text="bad input")):
            with self.assertRaises(CmsError) as cm:
                c.put("/api/x", json={"password": PW})
        self.check(str(cm.exception))


if __name__ == "__main__":
    unittest.main()
