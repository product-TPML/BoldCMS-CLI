import json
import os
import tempfile
import unittest

from qt import story_ops as ops
from qt.client import CmsError
from qt.commands import stories
from tests.fakes import FakeCms, story


class Args:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Machine:
    """Stateful fake of GET story / POST status for the publish state machine."""
    def __init__(self, status, offered_by_status, first_published=None):
        self.status, self.table, self.fp = status, offered_by_status, first_published
        self.actions = []

    def cms(self):
        c = FakeCms()
        c.on("GET", "/api/story/s1", lambda p, k: {
            "story": story(self.status, self.fp),
            "workflow-transitions": [{"action": a} for a in self.table.get(self.status, {})]})

        def post(p, k):
            a = k["json"]["action"]
            self.actions.append(a)
            self.status = self.table[self.status][a]
            return {"current-status": self.status}
        c.on("POST", "/api/story/s1/status", post)
        return c


FIRST = {"draft": {"story-submit": "pending-approval"},
         "pending-approval": {"story-approve": "approved", "story-reject": "rejected"},
         "approved": {"story-publish": "published", "story-reject": "rejected"}}
REPUB = {"draft": {"story-submit": "pending-approval", "story-retract": "draft"},
         "pending-approval": {"story-approve": "approved"},
         "approved": {"story-publish": "published", "story-correction-publish": "published"}}


class PublishTests(unittest.TestCase):
    def test_first_publish_walk(self):
        m = Machine("draft", FIRST)
        r = ops.publish(m.cms(), "s1")
        self.assertEqual(m.actions, ["story-submit", "story-approve", "story-publish"])
        self.assertEqual(r["status"], "published")

    def test_correction_publish_for_live_story(self):
        m = Machine("draft", REPUB, first_published=1)
        ops.publish(m.cms(), "s1")
        self.assertEqual(m.actions, ["story-submit", "story-approve", "story-correction-publish"])

    def test_already_published_is_noop(self):
        m = Machine("published", {})
        c = m.cms()
        self.assertEqual(ops.publish(c, "s1")["steps"], [])
        self.assertEqual(c.writes(), [])

    def test_no_forward_action_raises(self):
        m = Machine("rejected", {"rejected": {"story-retract": "draft"}})
        with self.assertRaises(CmsError):
            ops.publish(m.cms(), "s1")

    def test_status_uses_fresh_version_and_rejects_unoffered(self):
        m = Machine("draft", FIRST)
        c = m.cms()
        stories.story_status(c, Args(id="s1", action="story-submit", publish_at=None))
        self.assertEqual(c.writes()[0][2]["json"], {"story-version-id": "v1", "action": "story-submit"})
        with self.assertRaises(CmsError):
            stories.story_status(c, Args(id="s1", action="story-publish", publish_at=None))

    def test_schedule_publish_at(self):
        t = {"approved": {"story-schedule": "scheduled"}}
        c = Machine("approved", t).cms()
        stories.story_status(c, Args(id="s1", action="story-schedule", publish_at="1893456000000"))
        self.assertEqual(c.writes()[0][2]["json"]["publish-at"], 1893456000000)

    def test_retract(self):
        c = Machine("published", {"published": {"story-retract": "draft"}}).cms()
        self.assertEqual(stories.story_retract(c, Args(id="s1"))["current-status"], "draft")


class PayloadTests(unittest.TestCase):
    def test_body_to_html(self):
        self.assertEqual(ops.body_to_html("a & b\n\nc"), "<p>a &amp; b</p><p>c</p>")
        self.assertEqual(ops.body_to_html("<p>x</p>"), "<p>x</p>")
        with self.assertRaises(CmsError):
            ops.body_to_html("  ")

    def test_create_payload(self):
        p = ops.build_create_payload("Head", "text", author={"id": 5, "name": "A"},
                                     sections=[{"id": 1, "name": "N", "slug": "n"}])
        self.assertEqual(p["story-content-id"], "new")
        card = p["tree"][0]["content-id"]
        eid = p["cards"][card]["tree"][0]
        self.assertEqual(p["story-elements"][eid]["card-id"], card)
        self.assertEqual(p["updated-cards"], [card])
        self.assertEqual(p["author-id"], 5)
        self.assertEqual(p["sections"][0]["slug"], "n")

    def test_create_requires_body_and_headline(self):
        with self.assertRaises(CmsError):
            ops.build_create_payload("H", None)
        with self.assertRaises(CmsError):
            ops.build_create_payload(None, "b")

    def test_from_file_overrides_and_conflict(self):
        p = ops.build_create_payload(None, "b", extra={"headline": "FH", "seo": {"meta-title": "t"}})
        self.assertEqual((p["headline"], p["seo"]["meta-title"]), ("FH", "t"))
        cards = {"c": {"id": "c", "tree": []}}
        p = ops.build_create_payload("H", None, extra={"cards": cards, "tree": [], "story-elements": {}})
        self.assertEqual(p["updated-cards"], ["c"])
        with self.assertRaises(CmsError):
            ops.build_create_payload("H", "b", extra={"cards": cards})

    def test_create_command(self):
        c = FakeCms()
        c.on("GET", "/api/v1/authors/me", {"id": 9, "name": "Me"})
        c.on("GET", "/api/section", [{"id": 3, "name": "Arch", "slug": "archives", "children": []}])
        c.on("POST", "/api/story/new/story-version", {"story": {"id": "new1", "status": "draft", "version": 1}})
        r = stories.story_create(c, Args(headline="H", body="hi", template="listicle", section="archives",
                                         from_file=None))
        self.assertEqual(r["id"], "new1")
        sent = c.writes()[0][2]["json"]
        self.assertEqual(sent["story-template"], "listicle")
        self.assertEqual(sent["sections"], [{"id": 3, "name": "Arch", "slug": "archives"}])
        self.assertEqual(sent["authors"][0]["id"], 9)

    def test_create_from_file(self):
        c = FakeCms()
        c.on("GET", "/api/v1/authors/me", {"id": 9, "name": "Me"})
        c.on("POST", "/api/story/new/story-version", {"story": {"id": "n"}})
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"headline": "FH", "story-template": "video", "tags": [{"name": "new"}]}, f)
        try:
            stories.story_create(c, Args(headline=None, body="b", template=None, section=None, from_file=f.name))
        finally:
            os.unlink(f.name)
        sent = c.writes()[0][2]["json"]
        self.assertEqual((sent["headline"], sent["story-template"], sent["tags"]), ("FH", "video", [{"name": "new"}]))

    def test_unknown_section_raises(self):
        c = FakeCms().on("GET", "/api/section", [{"id": 3, "slug": "a", "name": "A", "children": []}])
        with self.assertRaises(CmsError):
            ops.find_section(c, "zzz")

    def test_nested_section_found(self):
        tree = [{"id": 1, "slug": "p", "name": "P", "children": [{"id": 2, "slug": "c", "name": "C", "parent-id": 1, "children": []}]}]
        self.assertEqual(ops.find_section(FakeCms().on("GET", "/api/section", tree), "c")["id"], 2)


class EditTests(unittest.TestCase):
    def cms(self, st="published"):
        c = FakeCms()
        c.on("GET", "/api/story/s1", {"story": story(st, 1), "workflow-transitions": []})
        c.on("POST", "/api/story/s1/story-version", lambda p, k: {"story": dict(k["json"], status="draft", version=2)})
        return c

    def test_headline_edit_sends_full_story(self):
        c = self.cms()
        r = stories._edit_and_maybe_publish(c, "s1", False, headline="New")
        sent = c.writes()[0][2]["json"]
        self.assertEqual(sent["headline"], "New")
        self.assertIn("story-elements", sent)
        self.assertEqual(sent["updated-cards"], [])
        self.assertEqual((r["status"], r["previous-status"]), ("draft", "published"))

    def test_body_edit_targets_plain_text_index_and_updated_cards(self):
        c = self.cms()
        stories.story_edit(c, Args(id="s1", headline=None, subheadline=None, template=None, body="Hello",
                                   body_index=1, field=None, publish=False))
        sent = c.writes()[0][2]["json"]
        self.assertEqual(sent["story-elements"]["e3"]["text"], "<p>Hello</p>")
        self.assertEqual(sent["story-elements"]["e1"]["text"], "<p>one</p>")
        self.assertEqual(sent["updated-cards"], ["c1"])

    def test_bad_body_index_and_empty_edit(self):
        c = self.cms()
        with self.assertRaises(CmsError):
            stories.story_edit(c, Args(id="s1", headline=None, subheadline=None, template=None, body="x",
                                       body_index=5, field=None, publish=False))
        with self.assertRaises(CmsError):
            stories.story_edit(c, Args(id="s1", headline=None, subheadline=None, template=None, body=None,
                                       body_index=0, field=None, publish=False))
        self.assertEqual(c.writes(), [])

    def test_field_json(self):
        c = self.cms()
        stories.story_edit(c, Args(id="s1", headline=None, subheadline=None, template=None, body=None,
                                   body_index=0, field=['seo={"meta-title":"t"}'], publish=False))
        self.assertEqual(c.writes()[0][2]["json"]["seo"], {"meta-title": "t"})
        with self.assertRaises(CmsError):
            stories.story_edit(c, Args(id="s1", headline=None, subheadline=None, template=None, body=None,
                                       body_index=0, field=["seo={bad"], publish=False))

    def test_edit_publish_uses_correction(self):
        m = Machine("draft", REPUB, first_published=1)
        c = m.cms()
        c.on("POST", "/api/story/s1/story-version", lambda p, k: {"story": dict(k["json"], version=2)})
        r = stories._edit_and_maybe_publish(c, "s1", True, headline="X")
        self.assertEqual(m.actions[-1], "story-correction-publish")
        self.assertEqual(r["status"], "published")

    def test_template_republishes_only_if_live(self):
        m = Machine("published", {"published": {}, "draft": REPUB["draft"], "pending-approval": REPUB["pending-approval"],
                                  "approved": REPUB["approved"]}, first_published=1)
        c = m.cms()
        # After the save, flip the machine to draft as the server does
        def save(p, k):
            m.status = "draft"
            return {"story": dict(k["json"], version=2)}
        c.on("POST", "/api/story/s1/story-version", save)
        r = stories.story_template(c, Args(id="s1", slug="listicle", no_publish=False))
        self.assertEqual(r["status"], "published")
        self.assertEqual(c.writes()[0][2]["json"]["story-template"], "listicle")
        # draft story: saved only
        c2 = FakeCms()
        c2.on("GET", "/api/story/s1", {"story": story("draft"), "workflow-transitions": []})
        c2.on("POST", "/api/story/s1/story-version", lambda p, k: {"story": dict(k["json"], version=2)})
        r = stories.story_template(c2, Args(id="s1", slug="listicle", no_publish=False))
        self.assertEqual(len(c2.writes()), 1)
        self.assertNotIn("publish", r)

    def test_section_command(self):
        c = self.cms("draft")
        c.on("GET", "/api/section", [{"id": 3, "name": "Arch", "slug": "archives", "children": []}])
        stories.story_section(c, Args(id="s1", slug="archives", publish=False))
        self.assertEqual(c.writes()[0][2]["json"]["sections"][0]["id"], 3)


class ReadTests(unittest.TestCase):
    def test_ordered_body(self):
        rows = ops.ordered_body(story())
        self.assertEqual([r["type"] for r in rows], ["text", "image", "text"])
        self.assertEqual(rows[1]["url"], "http://i/x.jpg")
        self.assertEqual((rows[2]["card-index"], rows[2]["element-index"]), (0, 2))

    def test_missing_element_raises(self):
        s = story()
        del s["story-elements"]["e2"]
        with self.assertRaises(CmsError):
            ops.ordered_body(s)

    def test_get_body(self):
        c = FakeCms().on("GET", "/api/story/s1", {"story": story(), "workflow-transitions": []})
        r = stories.story_get(c, Args(id="s1", body=True))
        self.assertEqual(len(r["body"]), 3)

    def test_log_pages_to_end(self):
        def log(path, kw):
            off = kw["params"]["offset"]
            return {"events": [{"id": i} for i in range(off, min(off + 50, 120))], "page": {"total": 120}}
        c = FakeCms().on("GET", "/api/story/s1/activity-log", log)
        self.assertEqual(len(stories.story_log(c, Args(id="s1"))), 120)
        self.assertEqual(len(c.calls), 3)


class WorkspaceTests(unittest.TestCase):
    def test_body_filters_are_strings(self):
        b = ops.workspace_body(q="x", status="published", section_id=5, tag_id="1,2", author_id=7,
                               template="live-blog", limit=10, offset=20)
        self.assertEqual((b["section-id"], b["tag-id"], b["author-id"], b["type"]), ("5", "1,2", "7", "live-blog"))
        self.assertEqual((b["limit"], b["offset"], b["post-filter-status"]), (10, 20, "published"))
        self.assertIn("first-published-at", b["fields"])

    def test_bad_status(self):
        with self.assertRaises(CmsError):
            ops.workspace_body(status="bogus")

    def test_list_is_write_false(self):
        c = FakeCms().on("POST", "/api/workspace", {"hits": 1, "stories": [{"id": "a"}]})
        r = stories.stories_list(c, Args(q=None, status="all", section=None, tag=None, author=None,
                                         template=None, limit=20, offset=0))
        self.assertEqual(r["stories"], [{"id": "a"}])
        self.assertIs(c.calls[0][2]["write"], False)

    def test_list_without_stories_raises(self):
        c = FakeCms().on("POST", "/api/workspace", {"hits": 0})
        with self.assertRaises(CmsError):
            ops.workspace(c)

    def test_section_slug_resolved(self):
        c = FakeCms().on("GET", "/api/section", [{"id": 3, "slug": "arch", "name": "A", "children": []}])
        c.on("POST", "/api/workspace", {"stories": []})
        ops.workspace_filtered(c, section="arch")
        self.assertEqual(c.calls[-1][2]["json"]["section-id"], "3")

    def test_author_must_be_numeric(self):
        with self.assertRaises(CmsError):
            ops.resolve_ids(FakeCms(), "author", "Bob")


if __name__ == "__main__":
    unittest.main()
