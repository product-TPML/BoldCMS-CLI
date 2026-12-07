import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qt.client import CmsError
from qt.commands import pages

PAGE = {"id": 7, "slug": "pages/t", "title": "T", "content": "<p>héllo</p>", "status": "draft",
        "metadata": {"mime-type": "text/html"}, "source-path": "/pages/t"}


class FakeCms:
    def __init__(self):
        self.calls = []

    def get(self, path, **kw):
        self.calls.append(("GET", path, kw))
        return dict(PAGE)

    def put(self, path, json=None, **kw):
        self.calls.append(("PUT", path, json))
        return {"id": 7}

    def post(self, path, json=None, **kw):
        self.calls.append(("POST", path, json))
        return {"id": {"id": 8, "slug": "s", "status": "draft"}}  # real API wraps the page under "id"

    def delete(self, path, **kw):
        self.calls.append(("DELETE", path, None))


class A:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Pages(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(pages, "BACKUP_DIR", Path(self.tmp.name, "backups"))
        p.start()
        self.addCleanup(p.stop)
        self.cms = FakeCms()

    def test_push_backs_up_first_and_encodes(self):
        f = Path(self.tmp.name, "n.html")
        f.write_text("<b>ñ</b>", encoding="utf-8")
        r = pages.push(self.cms, A(id=7, file=str(f), status="publish"))
        self.assertTrue(Path(r["backup"]).exists())
        self.assertEqual(json.loads(Path(r["backup"]).read_text(encoding="utf-8"))["content"], "<p>héllo</p>")
        m, path, body = self.cms.calls[-1]
        self.assertEqual((m, path), ("PUT", "/api/static-pages/7"))
        self.assertEqual(base64.b64decode(body["content"]).decode("utf-8"), "<b>ñ</b>")
        self.assertEqual(body["status"], "publish")
        self.assertEqual(body["slug"], "pages/t")

    def test_publish_keeps_content_reencoded(self):
        pages.set_status("publish")(self.cms, A(id=7))
        body = self.cms.calls[-1][2]
        self.assertEqual(base64.b64decode(body["content"]).decode("utf-8"), "<p>héllo</p>")
        self.assertEqual(body["status"], "publish")

    def test_pull_out_and_backup(self):
        out = Path(self.tmp.name, "o.html")
        r = pages.pull(self.cms, A(id=7, out=str(out)))
        self.assertEqual(out.read_text(encoding="utf-8"), "<p>héllo</p>")
        self.assertTrue(Path(r["backup"]).exists())

    def test_crlf_round_trip_pull_out_then_push(self):
        crlf = "<p>a</p>\r\n<p>line two</p>\r\n"
        page = dict(PAGE, content=crlf)
        self.cms.get = lambda path, **kw: dict(page)
        out = Path(self.tmp.name, "crlf.html")
        pages.pull(self.cms, A(id=7, out=str(out)))
        self.assertEqual(out.read_bytes(), crlf.encode("utf-8"))   # no \r\r\n
        pages.push(self.cms, A(id=7, file=str(out), status=None))
        sent = base64.b64decode(self.cms.calls[-1][2]["content"]).decode("utf-8")
        self.assertEqual(sent, crlf)

    def test_create_preserves_crlf_and_missing_file_is_cmserror(self):
        f = Path(self.tmp.name, "c.html")
        f.write_bytes(b"a\r\nb")
        pages.create(self.cms, A(slug="s", title="t", file=str(f), mime="text/html", status="draft"))
        self.assertEqual(base64.b64decode(self.cms.calls[-1][2]["content"]), b"a\r\nb")
        with self.assertRaises(CmsError):
            pages.push(self.cms, A(id=7, file=str(Path(self.tmp.name, "missing.html")), status=None))
        f.write_bytes(b"\xff\xfe bad")
        with self.assertRaises(CmsError):
            pages.push(self.cms, A(id=7, file=str(f), status=None))

    def test_backups_in_same_second_do_not_collide(self):
        self.assertEqual(len({pages.backup(dict(PAGE)) for _ in range(5)}), 5)

    def test_create_payload_and_validation(self):
        f = Path(self.tmp.name, "n.txt")
        f.write_text("hi", encoding="utf-8")
        pages.create(self.cms, A(slug="pages/x", title="X", file=str(f), mime="text/plain", status="draft"))
        body = self.cms.calls[-1][2]
        self.assertEqual(body["content"], base64.b64encode(b"hi").decode())
        self.assertEqual(body["metadata"], {"mime-type": "text/plain"})
        with self.assertRaises(CmsError):
            pages.create(self.cms, A(slug="s", title="t", file=str(f), mime="image/png", status="draft"))

    def test_bad_status(self):
        with self.assertRaises(CmsError):
            pages.put_page(self.cms, PAGE, "x", "bogus")

    def test_delete_backs_up(self):
        r = pages.delete(self.cms, A(id=7))
        self.assertTrue(Path(r["backup"]).exists())
        self.assertEqual(self.cms.calls[-1][:2], ("DELETE", "/api/static-pages/7"))


if __name__ == "__main__":
    unittest.main()


class TestPutPageDropsNulls(unittest.TestCase):
    def test_null_fields_not_sent(self):
        from qt.commands import pages
        cms = FakeCms()
        pages.put_page(cms, {"id": 1, "slug": "s", "source-path": None, "deleted-at": None}, "<p>x</p>")
        body = cms.calls[-1][2]
        self.assertNotIn("source-path", body)
        self.assertNotIn("deleted-at", body)
        self.assertEqual(body["slug"], "s")
