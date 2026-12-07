"""Regression tests for the verified qt defects (placeholder ids, inline HTML, element update,
create --from precedence, hero, element add id, --publish-at, tag creation)."""
import json
import os
import tempfile
import unittest

from qt import elements as el
from qt import story_ops as ops
from qt.client import CmsError
from qt.commands import stories
from qt.commands import story_edit as se
from tests.fakes import FakeCms
from tests.test_story_edit import A, CDN, fake, mk_story, sent


def story_with(extra_elements, tree_add):
    s = mk_story()
    s["story-elements"].update(extra_elements)
    s["cards"]["c1"]["tree"] += tree_add
    return s


def fake_with(story):
    c = fake()
    c.on("GET", "/api/story/s1", lambda p, k: {"story": c.state.get("story") or story,
                                               "workflow-transitions": []})
    return c


class PlaceholderIds(unittest.TestCase):
    def test_tmp_ids_unique_and_prefixed(self):
        ids = [ops.tmp_id("new-story-element") for _ in range(20000)]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertTrue(all(i.startswith("new-story-element-") for i in ids))
        self.assertTrue(ops.tmp_id("client-card").startswith("client-card-"))
        self.assertTrue(ops.tmp_id("new-card").startswith("new-card-"))

    def test_big_gallery_has_unique_ids(self):
        for _ in range(50):
            c = fake()
            imgs = [f"{CDN}k/{i}.png" for i in range(30)]
            se.element_add(c, A(kind="image-gallery", images=imgs, caption="C"))
            s = sent(c)
            g = [i for i in s["cards"]["c1"]["tree"] if i not in ("e1", "e2", "e3")][0]
            tree = s["story-elements"][g]["tree"]
            self.assertEqual(len(set(tree + [g])), 31)
            self.assertEqual(len(s["story-elements"]), 4 + 31 - 0)   # e1..e4 + gallery + 30 children


class InlineHtml(unittest.TestCase):
    def test_inline_tags_not_escaped(self):
        for t in ("Hello <strong>b</strong> and <a href=\"x\">l</a>", "a<br>b", "<em>x</em>",
                  "x <span class=\"s\">y</span>", "Tom &amp; Jerry"):
            out = ops.body_to_html(t)
            self.assertNotIn("&lt;", out, t)
            self.assertNotIn("&amp;amp;", out, t)
            self.assertTrue(out.startswith("<p>"), out)

    def test_plain_text_still_escaped_paragraphs(self):
        self.assertEqual(ops.body_to_html("a < b & c\n\nsecond\nline"),
                         "<p>a &lt; b &amp; c</p><p>second<br>line</p>")

    def test_block_html_untouched(self):
        self.assertEqual(ops.body_to_html("<div>x <b>y</b></div>"), "<div>x <b>y</b></div>")

    def test_callers_consistent(self):
        c = fake()
        se.element_add(c, A(kind="text", text="Hi <strong>b</strong>"))
        s = sent(c)
        new = [i for i in s["cards"]["c1"]["tree"] if i not in ("e1", "e2", "e3")][0]
        self.assertEqual(s["story-elements"][new]["text"], "<p>Hi <strong>b</strong></p>")
        c = fake()
        se.element_add(c, A(kind="faq", faq=["Why <b>x</b>?::Because <i>y</i>"]))
        s = sent(c)
        new = [i for i in s["cards"]["c1"]["tree"] if i not in ("e1", "e2", "e3")][0]
        f = s["story-elements"][new]["metadata"]["faqs"][0]
        self.assertEqual((f["question"], f["answer"]), ("<p>Why <b>x</b>?</p>", "<p>Because <i>y</i></p>"))
        c = fake()
        se.element_add(c, A(kind="blurb", content="Tom &amp; <i>J</i>"))
        s = sent(c)
        new = [i for i in s["cards"]["c1"]["tree"] if i not in ("e1", "e2", "e3")][0]
        self.assertEqual(s["story-elements"][new]["text"], "<blockquote>Tom &amp; <i>J</i></blockquote>")

    def test_create_and_edit_body(self):
        p = ops.build_create_payload("H", "x <em>y</em>")
        el_ = list(p["story-elements"].values())[0]
        self.assertEqual(el_["text"], "<p>x <em>y</em></p>")


class ElementUpdate(unittest.TestCase):
    def test_image_key_keeps_caption_alt_attribution(self):
        s = mk_story()
        s["story-elements"]["e2"]["image"].update({"alt-text": "ALT", "attribution": "AT", "hyperlink": "http://h"})
        c = fake_with(s)
        se.element_update(c, A(ref="2", image_key="k/new.jpg"))
        img = sent(c)["story-elements"]["e2"]["image"]
        self.assertEqual((img["key"], img["url"]), ("k/new.jpg", CDN + "k/new.jpg"))
        self.assertEqual((img["caption"], img["alt-text"], img["attribution"], img["hyperlink"]),
                         ("cap", "ALT", "AT", "http://h"))

    def test_image_alt_can_be_cleared(self):
        s = mk_story()
        s["story-elements"]["e2"]["image"]["alt-text"] = "ALT"
        c = fake_with(s)
        se.element_update(c, A(ref="2", alt=""))
        self.assertEqual(sent(c)["story-elements"]["e2"]["image"]["alt-text"], "")

    def test_table_keeps_has_header(self):
        s = story_with({"t": {"id": "t", "type": "data", "subtype": "table",
                              "data": {"content": "a,b\n", "content-type": "csv"},
                              "metadata": {"file-name": "t.csv", "file-size": 4, "has-header": True}}}, ["t"])
        c = fake_with(s)
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "n.csv")
            with open(f, "w", newline="") as fh:
                fh.write("x,y\n1,2\n")
            se.element_update(c, A(ref="t", csv=f))
        e = sent(c)["story-elements"]["t"]
        self.assertTrue(e["metadata"]["has-header"])
        self.assertEqual(e["data"]["content"], "x,y\n1,2\n")

    def test_unmodelled_fields_survive(self):
        s = mk_story()
        s["story-elements"]["e1"].update({"metadata": {"foo": 1}, "title": "T", "extra": [1], "family-id": "fam"})
        c = fake_with(s)
        se.element_update(c, A(ref="1", text="New"))
        e = sent(c)["story-elements"]["e1"]
        self.assertEqual((e["metadata"], e["title"], e["extra"], e["family-id"]), ({"foo": 1}, "T", [1], "fam"))
        self.assertEqual(e["text"], "<p>New</p>")

    def test_quote_update_keeps_other_fields(self):
        c = fake()
        se.element_update(c, A(ref="e3", content="Q2"))
        self.assertEqual(sent(c)["story-elements"]["e3"]["metadata"], {"content": "Q2", "attribution": "Who"})

    def test_option_not_applicable_raises_before_write(self):
        for kw, flag in (({"ref": "1", "caption": "x"}, "--caption"), ({"ref": "2", "text": "x"}, "--text"),
                         ({"ref": "e3", "alt": "x"}, "--alt")):
            c = fake()
            with self.assertRaises(CmsError) as cm:
                se.element_update(c, A(**kw))
            self.assertIn(flag, str(cm.exception))
            self.assertEqual(c.writes(), [])
        c = fake()
        with self.assertRaises(CmsError) as cm:
            se.element_update(c, A(ref="1", caption="x"))
        self.assertIn("text", str(cm.exception))

    def test_add_with_foreign_option_raises(self):
        c = fake()
        with self.assertRaises(CmsError):
            se.element_add(c, A(kind="text", text="x", caption="c"))
        self.assertEqual(c.writes(), [])

    def test_no_change_raises_no_write(self):
        st = mk_story()
        st["story-elements"]["e3"]["text"] = ('<div><blockquote>Q</blockquote>'
                                              '<span class="attribution">Who</span></div>')
        for kw in ({"ref": "1", "text": "one"}, {"ref": "2", "caption": "cap"},
                   {"ref": "e3", "attribution": "Who"}):
            c = fake_with(st)
            with self.assertRaises(CmsError, msg=str(kw)) as cm:
                se.element_update(c, A(**kw))
            self.assertIn("no change", str(cm.exception))
            self.assertEqual(c.writes(), [])


class CreateFrom(unittest.TestCase):
    def run_create(self, **kw):
        c = FakeCms()
        c.on("GET", "/api/v1/authors/me", {"id": 9, "name": "Me"})
        c.on("POST", "/api/story/new/story-version", {"story": {"id": "n"}})
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"headline": "File headline", "story-template": "video"}, f)
        try:
            args = dict(headline=None, body="b", template=None, section=None, from_file=f.name)
            args.update(kw)
            stories.story_create(c, type("Args", (), args))
        finally:
            os.unlink(f.name)
        return c.writes()[0][2]["json"]

    def test_flags_win(self):
        p = self.run_create(headline="Flag headline", template="listicle")
        self.assertEqual((p["headline"], p["story-template"]), ("Flag headline", "listicle"))

    def test_file_used_without_flags(self):
        p = self.run_create()
        self.assertEqual((p["headline"], p["story-template"]), ("File headline", "video"))

    def test_help_documents_rule(self):
        from qt import cli
        sub = [a for a in cli.build_parser()._subparsers._group_actions[0].choices["story"]._subparsers._group_actions[0].choices["create"]._actions
               if "--from" in a.option_strings][0]
        self.assertIn("win", sub.help)


class Hero(unittest.TestCase):
    def hero_story(self):
        s = mk_story()
        s["hero-image"] = {"key": "k/old.jpg", "url": CDN + "k/old.jpg", "temp-key": None, "caption": "<p>C</p>",
                           "alt-text": "ALT", "attribution": "AT", "hyperlink": None,
                           "metadata": {"width": 5, "height": 6}}
        return s

    def test_alt_empty_string_clears(self):
        c = fake_with(self.hero_story())
        se.story_hero(c, A(file=None, key=None, caption=None, alt="", attribution=None))
        h = sent(c)["hero-image"]
        self.assertEqual((h["alt-text"], h["caption"], h["key"]), ("", "<p>C</p>", "k/old.jpg"))

    def test_attribution_empty_string_clears(self):
        c = fake_with(self.hero_story())
        se.story_hero(c, A(file=None, key=None, caption=None, alt=None, attribution=""))
        self.assertEqual(sent(c)["hero-image"]["attribution"], "")

    def test_key_only_keeps_metadata_and_caption(self):
        c = fake_with(self.hero_story())
        se.story_hero(c, A(file=None, key="k/new.jpg", caption=None, alt=None, attribution=None))
        h = sent(c)["hero-image"]
        self.assertEqual((h["key"], h["url"]), ("k/new.jpg", CDN + "k/new.jpg"))
        self.assertEqual((h["caption"], h["alt-text"], h["attribution"], h["metadata"]),
                         ("<p>C</p>", "ALT", "AT", {"width": 5, "height": 6}))


class ElementAddId(unittest.TestCase):
    def test_reports_saved_id(self):
        c = fake()
        base = c.routes[-1][2]

        def save(p, k):          # server swaps placeholder ids for uuids
            story = k["json"]
            mapping = {i: "uuid-" + i[-6:] for i in story["story-elements"] if i.startswith("new-story-element")}
            story["cards"]["c1"]["tree"] = [mapping.get(i, i) for i in story["cards"]["c1"]["tree"]]
            story["story-elements"] = {mapping.get(i, i): dict(e, id=mapping.get(i, i))
                                       for i, e in story["story-elements"].items()}
            return base(p, {"json": story})
        c.on("POST", "/api/story/s1/story-version", save)
        r = se.element_add(c, A(kind="text", text="x", position=2))
        self.assertTrue(r["element"]["id"].startswith("uuid-"), r)
        self.assertEqual(r["position"], 2)
        self.assertEqual(c.state["story"]["cards"]["c1"]["tree"][1], r["element"]["id"])


class PublishAt(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(stories.parse_publish_at("1893456000000"), 1893456000000)
        self.assertIsNone(stories.parse_publish_at(None))
        for bad in ("1893456000", "abc", "1.5e12", "12", "-5"):
            with self.assertRaises(CmsError, msg=bad):
                stories.parse_publish_at(bad)

    def test_seconds_rejected_before_any_request(self):
        c = FakeCms()
        with self.assertRaises(CmsError) as cm:
            stories.story_status(c, type("Args", (), dict(id="s1", action="story-schedule",
                                                           publish_at="1893456000")))
        self.assertIn("seconds", str(cm.exception))
        self.assertEqual(c.calls, [])


class TagCreate(unittest.TestCase):
    def ns(self, **kw):
        d = dict(id="s1", publish=False, add=None, remove=None, set=None, create_tag=False)
        d.update(kw)
        return A(**d)

    def test_unknown_tag_needs_flag(self):
        for kw in ({"add": ["Nope"]}, {"set": ["Nope"]}):
            c = fake()
            c.on("GET", "/api/tag", {"tags": []})
            with self.assertRaises(CmsError) as cm:
                se.story_tags(c, self.ns(**kw))
            self.assertIn("--create-tag", str(cm.exception))
            self.assertEqual(c.writes(), [])

    def test_flag_creates(self):
        c = fake()
        c.on("GET", "/api/tag", {"tags": []})
        se.story_tags(c, self.ns(add=["Nope"], create_tag=True))
        self.assertIn({"name": "Nope"}, sent(c)["tags"])

    def test_existing_tag_needs_no_flag(self):
        c = fake()
        c.on("GET", "/api/tag", {"tags": [{"id": 7, "name": "Known", "slug": "known"}]})
        se.story_tags(c, self.ns(add=["Known"]))
        self.assertIn({"id": 7, "name": "Known"}, sent(c)["tags"])

    def test_cli_flag_names(self):
        from qt import cli
        p = cli.build_parser()
        self.assertTrue(p.parse_args(["story", "tags", "s1", "--add", "a", "--create-tag"]).create_tag)
        self.assertTrue(p.parse_args(["story", "tags", "s1", "--add", "a", "--create"]).create_tag)
        self.assertFalse(p.parse_args(["story", "tags", "s1", "--add", "a"]).create_tag)


if __name__ == "__main__":
    unittest.main()
