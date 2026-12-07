import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qt.client import CmsError
from qt.commands import media


def png(w, h):
    return (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h)
            + b"\x08\x06\x00\x00\x00" + b"\0\0\0\0")


def gif(w, h):
    return b"GIF89a" + struct.pack("<HH", w, h) + b"\0" * 10


def jpeg(w, h):
    return (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
            b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", h, w) + b"\x03\x01\x11\x00\x02\x11\x01\x03\x11\x01")


def webp_x(w, h):
    return (b"RIFF\0\0\0\0WEBPVP8X" + struct.pack("<I", 10) + b"\0\0\0\0"
            + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little"))


class FakeCms:
    def __init__(self, responses=None):
        self.calls, self.responses = [], responses or {}

    def _rec(self, method, path, **kw):
        self.calls.append((method, path, kw))
        return self.responses.get((method, path))

    def check_write(self, method, path, write=None):
        self.calls.append(("CHECK", path, {}))

    def get(self, path, **kw):
        return self._rec("GET", path, **kw)

    def post(self, path, json=None, **kw):
        return self._rec("POST", path, json=json, **kw)


class Args:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class ImageInfo(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(media.image_info(png(400, 240)), (400, 240, "image/png"))
        self.assertEqual(media.image_info(gif(7, 9)), (7, 9, "image/gif"))
        self.assertEqual(media.image_info(jpeg(640, 480)), (640, 480, "image/jpeg"))
        self.assertEqual(media.image_info(webp_x(300, 200)), (300, 200, "image/webp"))

    def test_unsupported(self):
        with self.assertRaises(CmsError):
            media.image_info(b"BM" + b"\0" * 50)


class Upload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.a = Path(self.tmp.name, "a.png")
        self.a.write_bytes(png(400, 240))
        self.b = Path(self.tmp.name, "b.gif")
        self.b.write_bytes(gif(10, 20))

    def sig(self, key):
        return {"action": "https://s3.example/", "key": key, "Content-Type": "image/png",
                "success_action_status": "201", "policy": "p", "AWSAccessKeyId": "k",
                "signature": "s", "acl": "public-read"}

    def test_bulk_one_registration(self):
        cms = FakeCms({("GET", "/sign"): None})
        keys = iter(["host/a_key.png", "host/b_key.gif"])
        cms.get = lambda path, **kw: (cms.calls.append(("GET", path, kw)), self.sig(next(keys)))[1]
        cms.responses[("POST", "/api/media-library-elements")] = [
            {"media-id": 1, "id": "x", "image-s3-key": "pub/a.png"},
            {"media-id": 2, "id": "y", "image-s3-key": "pub/b.gif"}]
        posts = []
        resp = mock.Mock(status_code=201)
        with mock.patch.object(media.requests, "post",
                               side_effect=lambda *a, **k: (posts.append((a, k)), resp)[1]):
            out = media.upload(cms, Args(files=[str(self.a), str(self.b)], caption="A <cap> & more"))
        self.assertEqual(len(posts), 2)
        order = [f[0] for f in posts[0][1]["files"]]
        self.assertEqual(order, media.S3_FIELDS + ["file"])
        regs = [c for c in cms.calls if c[0] == "POST"]
        self.assertEqual(len(regs), 1)
        m = regs[0][2]["json"]["media"]
        self.assertEqual(m[0]["temp-image-key"], "host/a_key.png")
        self.assertEqual(m[0]["image-metadata"], {"width": 400, "height": 240, "mime-type": "image/png",
                                                  "file-size": self.a.stat().st_size, "file-name": "a.png"})
        self.assertEqual(m[0]["title"], '<div class="paragraphs"><p>A &lt;cap&gt; &amp; more</p></div>')
        self.assertEqual(out[1]["url"], "https://images.assettype.com/pub/b.gif")

    def test_s3_failure_raises_before_registration(self):
        cms = FakeCms()
        cms.get = lambda path, **kw: self.sig("k")
        with mock.patch.object(media.requests, "post", return_value=mock.Mock(status_code=403, text="no")):
            with self.assertRaises(CmsError):
                media.upload(cms, Args(files=[str(self.a)], caption="c"))
        self.assertFalse([c for c in cms.calls if c[0] == "POST"])

    def test_validation(self):
        cms = FakeCms()
        with self.assertRaises(CmsError):
            media.upload(cms, Args(files=[str(self.a)], caption="  "))
        bad = Path(self.tmp.name, "x.png")
        bad.write_bytes(b"not an image")
        with self.assertRaises(CmsError):
            media.upload(cms, Args(files=[str(self.a), str(bad)], caption="c"))
        self.assertEqual([c for c in cms.calls if c[0] != "CHECK"], [])   # nothing signed before all files validated

    def test_live_site_refused_before_any_request_or_s3_upload(self):
        from qt.client import Cms
        cms = Cms("https://prajavani.quintype.com")
        cms.allow_live_writes = False
        with mock.patch.object(media.requests, "post") as s3post, \
                mock.patch.object(cms.s, "request") as req:
            with self.assertRaises(CmsError) as cm:
                media.upload(cms, Args(files=[str(self.a)], caption="c"))
        self.assertIn("refusing", str(cm.exception))
        s3post.assert_not_called()
        req.assert_not_called()   # not even GET /sign

    def test_search_flatten(self):
        cms = FakeCms({("GET", "/api/search/media/image"): {"providers": {"media-library": {"media": [
            {"count": 3, "image": {"url": "u1", "metadata": {"file-name": "f", "width": 1, "height": 2,
                                                              "mime-type": "image/png"}}},
            {"count": 1, "image": {"url": "u2", "metadata": {}}}]}}}})
        out = media.search(cms, Args(q="x", limit=1))
        self.assertEqual(out, [{"url": "u1", "file-name": "f", "width": 1, "height": 2,
                                "mime-type": "image/png", "used-in": 3}])
        self.assertEqual(cms.calls[0][2]["params"], {"q": "x", "operator": "or", "provider": "all"})


if __name__ == "__main__":
    unittest.main()
