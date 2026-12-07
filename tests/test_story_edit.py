import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qt import elements as el
from qt.client import CmsError
from qt.commands import story_edit as se
from tests.fakes import FakeCms

CDN = el.CDN


class A:
    """Namespace with every kind option defaulting to None."""
    def __init__(self, **kw):
        for n in se.KIND_OPTS:
            setattr(self, n, None)
        self.id, self.kind, self.card, self.position, self.publish, self.ref = "s1", "text", 1, None, False, None
        self.__dict__.update(kw)


def mk_story(status="draft"):
    return {"id": "s1", "story-content-id": "s1", "status": status, "version": 1, "headline": "H",
            "slug": "h-slug", "sections": [], "tags": [{"id": 1, "name": "Old"}],
            "authors": [{"id": 5, "name": "Ann"}], "author-id": 5, "author-name": "Ann", "seo": {},
            "tree": [{"content-id": "c1"}, {"content-id": "c2"}],
            "cards": {"c1": {"id": "c1", "content-id": "c1", "content-version-id": "cv1", "tree": ["e1", "e2", "e3"]},
                      "c2": {"id": "c2", "content-id": "c2", "content-version-id": "cv2", "tree": ["e4"]}},
            "story-elements": {
                "e1": {"id": "e1", "type": "text", "subtype": None, "text": "<p>one</p>", "metadata": {}},
                "e2": {"id": "e2", "type": "image", "subtype": None, "metadata": {"file-size": 1},
                       "image": {"key": "k/x.jpg", "url": CDN + "k/x.jpg", "caption": "cap", "alt-text": None,
                                 "attribution": "", "hyperlink": None, "metadata": {}}},
                "e3": {"id": "e3", "type": "text", "subtype": "quote", "text": "x",
                       "metadata": {"content": "Q", "attribution": "Who"}},
                "e4": {"id": "e4", "type": "text", "subtype": None, "text": "<p>four</p>", "metadata": {}}}}


def fake(status="draft"):
    c = FakeCms()
    state = {}      # the last saved version is served by later GETs (like the server)
    c.state = state
    c.on("GET", "/api/story/s1", lambda p, k: {"story": state.get("story") or mk_story(status),
                                               "workflow-transitions": []})
    c.on("GET", "/api/story/t1", {"story": {"id": "t1", "story-content-id": "t1-cid", "headline": "Target",
                                            "slug": "sec/target-1"}})
    def save(p, k):
        state["story"] = dict(k["json"], status="draft", version=2)
        return {"story": state["story"]}
    c.on("POST", "/api/story/s1/story-version", save)
    return c


def sent(c):
    w = c.writes()
    assert len(w) == 1, w
    return w[0][2]["json"]


def added(c, kind, **kw):
    r = se.element_add(c, A(kind=kind, **kw))
    s = sent(c)
    new = [i for i in s["cards"]["c1"]["tree"] if i not in ("e1", "e2", "e3")]
    return r, s, s["story-elements"][new[0]], new[0]


class AddKinds(unittest.TestCase):
    def common(self, s, e, eid):
        self.assertEqual(e["id"], eid)
        self.assertTrue(eid.startswith("new-story-element-"))
        self.assertEqual((e["card-id"], e["card-version-id"]), ("c1", "cv1"))
        self.assertIn("client-id", e)
        self.assertEqual(s["updated-cards"], ["c1"])
        self.assertEqual(s["cards"]["c1"]["tree"][-1], eid)

    def test_text(self):
        r, s, e, eid = added(fake(), "text", text="Hello & bye")
        self.common(s, e, eid)
        self.assertEqual((e["type"], e["subtype"], e["text"]), ("text", None, "<p>Hello &amp; bye</p>"))
        self.assertEqual(r["status"], "draft")
        self.assertIn("qt story get s1", r["note"])

    def test_summary_title_question_answer_lead_kicker(self):
        for k, t, st in (("summary", "text", "summary"), ("title", "title", None), ("question", "text", "question"),
                         ("answer", "text", "answer"), ("lead", "text", "lead"), ("kicker", "text", "kicker")):
            _, _, e, _ = added(fake(), k, text="<p>x</p>")
            self.assertEqual((e["type"], e["subtype"]), (t, st), k)
        _, _, e, _ = added(fake(), "summary", text="plain")
        self.assertEqual(e["text"], "plain")

    def test_jsembed_base64(self):
        _, _, e, _ = added(fake(), "jsembed", code="<script>1</script>")
        self.assertEqual((e["type"], e["subtype"]), ("jsembed", None))
        self.assertEqual(base64.b64decode(e["embed-js"]).decode(), "<script>1</script>")

    def test_image_key(self):
        _, _, e, _ = added(fake(), "image", image_key="k/new.png", caption="C", alt="A", attribution="At")
        self.assertEqual(e["type"], "image")
        self.assertEqual(e["image"], {"key": "k/new.png", "url": CDN + "k/new.png", "caption": "C",
                                      "alt-text": "A", "attribution": "At", "hyperlink": None, "metadata": {}})

    def test_image_url_and_errors(self):
        _, _, e, _ = added(fake(), "image", url=CDN + "k/u.png", caption="C")
        self.assertEqual(e["image"]["key"], "k/u.png")
        for kw in ({"url": "http://other/x.png", "caption": "C"}, {"caption": "C"}, {"image_key": "k"}):
            c = fake()
            with self.assertRaises(CmsError):
                se.element_add(c, A(kind="image", **kw))
            self.assertEqual(c.writes(), [])

    def test_image_file_upload_uses_media_helper(self):
        info = {"path": Path("p.png"), "data": b"1234", "width": 3, "height": 4, "mime": "image/png"}
        with mock.patch.object(el.media, "prepare", return_value=info) as pr, \
                mock.patch.object(el.media, "upload", return_value=[{"url": CDN + "up/p.png"}]) as up:
            _, _, e, _ = added(fake(), "image", file="p.png", caption="C")
        pr.assert_called_once()
        self.assertEqual(up.call_args[0][1].files, ["p.png"])
        self.assertEqual(e["image"]["key"], "up/p.png")
        self.assertEqual(e["image"]["metadata"], {"mime-type": "image/png", "file-size": 4, "width": 3, "height": 4})
        self.assertEqual(e["metadata"], {"file-size": 4, "mime-type": "image/png"})

    def test_also_read(self):
        c = fake()
        _, _, e, _ = added(c, "also-read", target="t1")
        self.assertEqual((e["type"], e["subtype"]), ("text", "also-read"))
        self.assertEqual(e["text"], "Target")
        self.assertEqual(e["metadata"]["linked-story-id"], "t1-cid")
        self.assertEqual(e["metadata"]["linked-story"], {"id": "t1-cid", "headline": "Target", "slug": "sec/target-1"})

    def test_also_read_missing_target(self):
        c = fake()
        c.on("GET", "/api/story/nope", lambda p, k: (_ for _ in ()).throw(CmsError("404")))
        with self.assertRaises(CmsError):
            se.element_add(c, A(kind="also-read", target="nope"))
        with self.assertRaises(CmsError):
            se.element_add(fake(), A(kind="also-read"))
        self.assertEqual(c.writes(), [])

    def test_embed_story(self):
        _, _, e, _ = added(fake(), "embed-story", target="t1")
        self.assertEqual(e["subtype"], "embed-story")
        self.assertTrue(e["text"])  # empty text fails publish validation
        self.assertEqual(e["metadata"]["linked-story-id"], "t1-cid")

    def test_quote_blockquote(self):
        for k in ("quote", "blockquote"):
            _, _, e, _ = added(fake(), k, content="Words", attribution="Me")
            self.assertEqual(e["subtype"], k)
            self.assertEqual(e["metadata"], {"content": "Words", "attribution": "Me"})
            self.assertEqual(e["text"], '<div><blockquote>Words</blockquote><span class="attribution">Me</span></div>')

    def test_blurb(self):
        _, _, e, _ = added(fake(), "blurb", content="B")
        self.assertEqual((e["subtype"], e["metadata"], e["text"]), ("blurb", {"content": "B"}, "<blockquote>B</blockquote>"))

    def test_bigfact(self):
        _, _, e, _ = added(fake(), "bigfact", content="T", attribution="D")
        self.assertEqual(e["subtype"], "bigfact")
        self.assertEqual(e["metadata"], {"content": "T", "attribution": "D"})
        self.assertEqual(e["text"], '<div><div class="bigfact-title">T</div><div class="bigfact-description">D</div></div>')

    def test_q_and_a(self):
        _, _, e, _ = added(fake(), "q-and-a", question="Q?", answer="A.")
        self.assertEqual(e["metadata"], {"question": "Q?", "answer": "A."})
        self.assertEqual(e["text"], '<div><div class="question">Q?</div><div class="answer">A.</div></div>')

    def test_cta(self):
        _, _, e, _ = added(fake(), "cta", cta_title="Go", cta_url="https://x.test/?a=1&b=2")
        self.assertEqual(e["metadata"], {"cta-title": "Go", "cta-url": "https://x.test/?a=1&b=2"})
        self.assertEqual(e["text"], '<a class="cta-anchor" href="https://x.test/?a=1&amp;b=2" target="" rel="">'
                                    '<span class="cta-text">Go</span></a>')

    def test_attachment(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "f.json")
            with open(f, "w") as fh:
                json.dump({"file-name": "a.pdf", "url": "https://u/a.pdf", "s3-key": "k/a.pdf",
                           "content-type": "application/pdf", "metadata": {"file-size": 9}}, fh)
            _, _, e, _ = added(fake(), "attachment", attachment_json=f)
            with open(f, "w") as fh:
                json.dump({"file-name": "a.pdf"}, fh)
            with self.assertRaises(CmsError):
                se.element_add(fake(), A(kind="attachment", attachment_json=f))
        self.assertEqual((e["type"], e["subtype"]), ("file", "attachment"))
        self.assertEqual((e["file-name"], e["url"], e["s3-key"], e["content-type"], e["metadata"]),
                         ("a.pdf", "https://u/a.pdf", "k/a.pdf", "application/pdf", {"file-size": 9}))

    def test_table(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "t.csv")
            with open(f, "w", newline="") as fh:
                fh.write("a,b\n1,2\n")
            _, _, e, _ = added(fake(), "table", csv=f)
        self.assertEqual((e["type"], e["subtype"]), ("data", "table"))
        self.assertEqual(e["data"], {"content": "a,b\n1,2\n", "content-type": "csv"})
        self.assertEqual(e["metadata"], {"file-name": "t.csv", "file-size": 8})

    def test_gallery_and_slideshow(self):
        for kind, mtype in (("image-gallery", "gallery"), ("slideshow", "slideshow")):
            _, s, e, eid = added(fake(), kind, images=[CDN + "k/1.png", CDN + "k/2.png"], caption="C")
            self.assertEqual((e["type"], e["subtype"], e["metadata"]), ("composite", "image-gallery", {"type": mtype}))
            self.assertEqual(len(e["tree"]), 2)
            for cid in e["tree"]:
                ch = s["story-elements"][cid]
                self.assertEqual((ch["type"], ch["composite-element-id"], ch["card-id"], ch["card-version-id"]),
                                 ("image", eid, "c1", "cv1"))
                self.assertNotIn(cid, s["cards"]["c1"]["tree"])
            self.assertEqual(s["story-elements"][e["tree"][1]]["image"]["key"], "k/2.png")
        with self.assertRaises(CmsError):
            se.element_add(fake(), A(kind="slideshow", caption="C"))

    def test_faq(self):
        _, _, e, _ = added(fake(), "faq", faq=["Why?::Because.", "Who?::Me."])
        self.assertEqual((e["subtype"], e["text"]), ("faq", ""))
        faqs = e["metadata"]["faqs"]
        self.assertEqual([f["question"] for f in faqs], ["<p>Why?</p>", "<p>Who?</p>"])
        self.assertIsInstance(faqs[0]["id"], int)
        with self.assertRaises(CmsError):
            se.element_add(fake(), A(kind="faq", faq=["no separator"]))

    def test_youtube(self):
        for u in ("https://www.youtube.com/watch?v=abcdefghijk", "https://youtu.be/abcdefghijk"):
            _, _, e, _ = added(fake(), "youtube", url=u)
            self.assertEqual((e["type"], e["subtype"], e["url"]), ("youtube-video", None, u))
            self.assertEqual(e["embed-url"], "https://www.youtube.com/embed/abcdefghijk")
        with self.assertRaises(CmsError):
            se.element_add(fake(), A(kind="youtube", url="https://example.com/x"))

    def test_raw(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "r.json")
            with open(f, "w") as fh:
                json.dump({"type": "polltype", "subtype": "opinion-poll"}, fh)
            _, _, e, eid = added(fake(), "raw", json_file=f)
        self.assertEqual((e["type"], e["subtype"], e["metadata"], e["card-version-id"]),
                         ("polltype", "opinion-poll", {}, "cv1"))

    def test_errors_write_nothing(self):
        for kw in ({"kind": "bogus"}, {"kind": "text"}, {"kind": "quote"}, {"kind": "cta", "cta_title": "x"},
                   {"kind": "q-and-a", "question": "q"}, {"kind": "table"}, {"kind": "raw"},
                   {"kind": "jsembed"}, {"kind": "text", "text": "x", "card": 3},
                   {"kind": "text", "text": "x", "position": 9}, {"kind": "text", "text": "x", "position": 0}):
            c = fake()
            with self.assertRaises(CmsError, msg=str(kw)):
                se.element_add(c, A(**kw))
            self.assertEqual(c.writes(), [], kw)


class Positions(unittest.TestCase):
    def test_insert_positions(self):
        for pos, expect in ((1, ["N", "e1", "e2", "e3"]), (2, ["e1", "N", "e2", "e3"]),
                            (4, ["e1", "e2", "e3", "N"]), (None, ["e1", "e2", "e3", "N"])):
            c = fake()
            r, s, e, eid = added(c, "text", text="x", position=pos)
            self.assertEqual([("N" if i == eid else i) for i in s["cards"]["c1"]["tree"]], expect)
            self.assertEqual(r["position"], expect.index("N") + 1)

    def test_second_card(self):
        c = fake()
        se.element_add(c, A(kind="text", text="x", card=2))
        s = sent(c)
        new = s["cards"]["c2"]["tree"][-1]
        self.assertEqual((s["story-elements"][new]["card-id"], s["story-elements"][new]["card-version-id"]), ("c2", "cv2"))
        self.assertEqual(s["updated-cards"], ["c2"])

    def test_publish_flag(self):
        c = fake()
        with mock.patch.object(se.ops, "publish", return_value={"id": "s1", "status": "published", "steps": []}) as p:
            r = se.element_add(c, A(kind="text", text="x", publish=True))
        p.assert_called_once()
        self.assertEqual(r["status"], "published")

    def test_get_precedes_write(self):
        c = fake()
        se.element_add(c, A(kind="text", text="x"))
        self.assertEqual([x[0] for x in c.calls], ["GET", "POST", "GET"])   # last GET: real id of the new element


class UpdateRemoveMove(unittest.TestCase):
    def test_update_text_by_index_keeps_id(self):
        c = fake()
        r = se.element_update(c, A(ref="1", text="New"))
        s = sent(c)
        self.assertEqual(s["story-elements"]["e1"]["text"], "<p>New</p>")
        self.assertEqual((s["story-elements"]["e1"]["card-id"], s["story-elements"]["e1"]["card-version-id"]), ("c1", "cv1"))
        self.assertEqual(s["updated-cards"], ["c1"])
        self.assertEqual(s["cards"]["c1"]["tree"], ["e1", "e2", "e3"])
        self.assertEqual(r["position"], 1)

    def test_update_by_id_in_other_card(self):
        c = fake()
        se.element_update(c, A(ref="e4", text="Z"))
        s = sent(c)
        self.assertEqual(s["updated-cards"], ["c2"])
        self.assertEqual(s["story-elements"]["e4"]["card-version-id"], "cv2")

    def test_update_image_merges_caption(self):
        c = fake()
        se.element_update(c, A(ref="2", caption="New cap"))
        e = sent(c)["story-elements"]["e2"]
        self.assertEqual(e["image"]["caption"], "New cap")
        self.assertEqual(e["image"]["key"], "k/x.jpg")

    def test_update_quote_changes_only_attribution(self):
        c = fake()
        se.element_update(c, A(ref="e3", attribution="Other"))
        e = sent(c)["story-elements"]["e3"]
        self.assertEqual(e["metadata"], {"content": "Q", "attribution": "Other"})
        self.assertIn("<blockquote>Q</blockquote>", e["text"])

    def test_update_errors(self):
        for kw in ({"ref": "1"}, {"ref": "9", "text": "x"}, {"ref": "0", "text": "x"},
                   {"ref": "nope", "text": "x"}, {"ref": "1", "text": "x", "card": 5}):
            c = fake()
            with self.assertRaises(CmsError, msg=str(kw)):
                se.element_update(c, A(**kw))
            self.assertEqual(c.writes(), [])

    def test_remove(self):
        c = fake()
        r = se.element_remove(c, A(ref="2"))
        s = sent(c)
        self.assertEqual(s["cards"]["c1"]["tree"], ["e1", "e3"])
        self.assertNotIn("e2", s["story-elements"])
        self.assertEqual(s["updated-cards"], ["c1"])
        self.assertEqual(r["removed"]["id"], "e2")

    def test_remove_gallery_drops_children(self):
        c = fake()
        story = mk_story()
        story["story-elements"]["g"] = {"id": "g", "type": "composite", "subtype": "image-gallery", "tree": ["g1"]}
        story["story-elements"]["g1"] = {"id": "g1", "type": "image", "composite-element-id": "g"}
        story["cards"]["c1"]["tree"].append("g")
        c.on("GET", "/api/story/s1", {"story": story})
        se.element_remove(c, A(ref="g"))
        s = sent(c)
        self.assertNotIn("g", s["story-elements"])
        self.assertNotIn("g1", s["story-elements"])

    def test_remove_bad_index(self):
        c = fake()
        with self.assertRaises(CmsError):
            se.element_remove(c, A(ref="7"))

    def test_move(self):
        c = fake()
        a = A(ref="3")
        a.to = 1
        r = se.element_move(c, a)
        s = sent(c)
        self.assertEqual(s["cards"]["c1"]["tree"], ["e3", "e1", "e2"])
        self.assertEqual((r["from"], r["to"]), (3, 1))
        self.assertEqual(s["updated-cards"], ["c1"])
        a.to = 4
        with self.assertRaises(CmsError):
            se.element_move(fake(), a)

    def test_elements_listing(self):
        c = fake()
        r = se.story_elements(c, A())
        self.assertEqual([x["card"] for x in r["cards"]], [1, 2])
        rows = r["cards"][0]["elements"]
        self.assertEqual([(x["index"], x["id"], x["kind"]) for x in rows], [(1, "e1", "text"), (2, "e2", "image"), (3, "e3", "quote")])
        self.assertEqual(rows[0]["preview"], "one")
        self.assertEqual(c.writes(), [])


class Setters(unittest.TestCase):
    def ns(self, **kw):
        d = dict(id="s1", publish=False, add=None, remove=None, set=None)
        d.update(kw)
        return A(**d)

    def test_tags(self):
        c = fake()
        c.on("GET", "/api/tag", lambda p, k: {"tags": [{"id": 7, "name": "Known", "slug": "known"}]} if k["params"]["q"] == "Known" else {"tags": []})
        r = se.story_tags(c, self.ns(add=["Known", "Brand New"], remove=["Old"], create_tag=True))
        s = sent(c)
        self.assertEqual(s["tags"], [{"id": 7, "name": "Known"}, {"name": "Brand New"}])
        self.assertEqual(s["updated-cards"], [])
        self.assertEqual(len(r["tags"]), 2)

    def test_tags_set_and_errors(self):
        c = fake()
        c.on("GET", "/api/tag", {"tags": []})
        se.story_tags(c, self.ns(set=["A", "B"], create_tag=True))
        self.assertEqual(sent(c)["tags"], [{"name": "A"}, {"name": "B"}])
        for kw in ({}, {"set": ["A"], "add": ["B"]}, {"remove": ["Missing"]}):
            c = fake()
            with self.assertRaises(CmsError):
                se.story_tags(c, self.ns(**kw))
            self.assertEqual(c.writes(), [])

    def test_authors(self):
        c = fake()
        c.on("GET", "/api/author", lambda p, k: [{"id": 9, "name": "Bob"}] if k["params"]["offset"] == 0 else [])
        se.story_authors(c, self.ns(add=["9", "11:Zed"]))
        s = sent(c)
        self.assertEqual(s["authors"], [{"id": 5, "name": "Ann"}, {"id": 9, "name": "Bob"}, {"id": 11, "name": "Zed"}])
        self.assertEqual((s["author-id"], s["author-name"]), (5, "Ann"))

    def test_authors_set_remove_errors(self):
        c = fake()
        se.story_authors(c, self.ns(set=["8:New"]))
        s = sent(c)
        self.assertEqual((s["authors"], s["author-id"], s["author-name"]), ([{"id": 8, "name": "New"}], 8, "New"))
        for kw in ({"remove": ["5"]}, {"remove": ["77"]}, {}, {"add": ["x"]}):
            c = fake()
            with self.assertRaises(CmsError):
                se.story_authors(c, self.ns(**kw))
            self.assertEqual(c.writes(), [])

    def test_author_unknown_id(self):
        c = fake()
        c.on("GET", "/api/author", lambda p, k: [{"id": 1, "name": "x"}] if k["params"]["offset"] == 0 else [])
        with self.assertRaises(CmsError):
            se.story_authors(c, self.ns(add=["999"]))

    def test_seo(self):
        c = fake()
        se.story_seo(c, A(meta_title="T", meta_description="D", meta_keywords="a, b ,c"))
        self.assertEqual(sent(c)["seo"], {"meta-title": "T", "meta-description": "D", "meta-keywords": ["a", "b", "c"]})
        with self.assertRaises(CmsError):
            se.story_seo(fake(), A(meta_title=None, meta_description=None, meta_keywords=None))

    def test_sections(self):
        c = fake()
        c.on("GET", "/api/section", [{"id": 3, "name": "Arch", "slug": "archives", "children": []},
                                      {"id": 4, "name": "Sp", "slug": "sports", "children": []}])
        se.story_sections(c, A(set=["archives", "sports"]))
        self.assertEqual([x["slug"] for x in sent(c)["sections"]], ["archives", "sports"])
        c = fake()
        c.on("GET", "/api/section", [])
        with self.assertRaises(CmsError):
            se.story_sections(c, A(set=["zzz"]))
        self.assertEqual(c.writes(), [])

    def test_hero_key_and_merge(self):
        c = fake()
        se.story_hero(c, A(file=None, key="k/h.jpg", caption="Cap", alt="Alt", attribution="At"))
        h = sent(c)["hero-image"]
        self.assertEqual((h["key"], h["url"], h["alt-text"], h["attribution"]), ("k/h.jpg", CDN + "k/h.jpg", "Alt", "At"))
        self.assertEqual(h["caption"], '<div class="paragraphs"><p>Cap</p></div>')
        with self.assertRaises(CmsError):
            se.story_hero(fake(), A(file=None, key=None, caption="x", alt=None, attribution=None))

    def test_hero_file_uses_media_helper(self):
        info = {"path": Path("h.png"), "data": b"12", "width": 5, "height": 6, "mime": "image/png"}
        c = fake()
        with mock.patch.object(el.media, "prepare", return_value=info), \
                mock.patch.object(el.media, "upload", return_value=[{"url": CDN + "up/h.png"}]):
            se.story_hero(c, A(file="h.png", key=None, caption="C", alt=None, attribution=None))
        h = sent(c)["hero-image"]
        self.assertEqual((h["key"], h["metadata"]["width"], h["metadata"]["mime-type"]), ("up/h.png", 5, "image/png"))
        with self.assertRaises(CmsError):
            se.story_hero(fake(), A(file="h.png", key=None, caption=None, alt=None, attribution=None))


class Cli(unittest.TestCase):
    def test_commands_registered_under_story(self):
        from qt import cli
        p = cli.build_parser()
        a = p.parse_args(["story", "element", "add", "s1", "quote", "--content", "x", "--position", "2"])
        self.assertIs(a.func, se.element_add)
        self.assertEqual((a.kind, a.position, a.card), ("quote", 2, 1))
        a = p.parse_args(["story", "element", "move", "s1", "3", "--to", "1"])
        self.assertIs(a.func, se.element_move)
        a = p.parse_args(["story", "tags", "s1", "--add", "a", "b", "--remove", "c"])
        self.assertEqual((a.add, a.remove), (["a", "b"], ["c"]))
        self.assertIs(p.parse_args(["story", "get", "s1"]).func.__name__, "story_get")


if __name__ == "__main__":
    unittest.main()
