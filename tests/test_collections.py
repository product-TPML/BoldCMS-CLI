import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qt.client import CmsError
from qt.commands import collections as C

HOME = {"id": 1, "slug": "home", "name": "Home", "type": "content", "data-source": "manual",
        "template": "default", "status": "published", "summary": None, "metadata": {},
        "items": [
            {"id": 10, "type": "collection", "associated-metadata": {"layout": "TopNews1"},
             "collection": {"big": "readonly"}},
            {"id": 20, "type": "collection", "associated-metadata": {"layout": "SixStories"}}],
        "story-content-ids": []}
AUTO = {"id": 2, "slug": "auto", "type": "content", "data-source": "automated", "rules": {},
        "items": [{"id": "s1", "type": "story", "associated-metadata": {}, "story": {"x": 1}},
                  {"id": "s2", "type": "story", "associated-metadata": {}}],
        "story-content-ids": ["s1", "s2"]}
CAT = [{"name": "TopNews1", "options": [{"name": "adUnitId"}]}, {"name": "SixStories", "options": []}]


class FakeCms:
    def __init__(self, colls):
        self.colls = {c["id"]: copy.deepcopy(c) for c in colls}
        self.calls = []
        self.published = None   # None: keep every pinned story; else a set of ids the server keeps

    def get(self, path, **kw):
        self.calls.append(("GET", path))
        if path.startswith("/api/story-collection/"):
            return copy.deepcopy(self.colls[int(path.rsplit("/", 1)[1])])
        if path == "/api/tag":
            return {"tags": [{"id": 5, "name": "Pol", "slug": "pol"}]}
        if path == "/api/content-templates":
            return {"templates": {"story": {"listicle": {"slug": "listicle"}}}}
        if path.startswith("/api/section"):
            return [{"id": 95, "name": "Archives", "slug": "archives", "deleted-at": None, "children": []}]
        raise AssertionError(path)

    def patch(self, path, json=None, **kw):
        self.calls.append(("PATCH", path, json))
        c = self.colls[int(path.rsplit("/", 1)[1])]
        # model the server: only published stories stay in items
        c["items"] = [i for i in json["items"] if i["type"] != "story"
                      or self.published is None or i["id"] in self.published]
        c["story-content-ids"] = json["story-content-ids"]
        return {"ok": True}

    def post(self, path, json=None, **kw):
        self.calls.append(("POST", path, json))
        self.colls.setdefault(99, {"id": 99, "items": [], "story-content-ids": [], "data-source": "manual"})
        return {"id": 99}

    def put(self, path, json=None, **kw):
        self.calls.append(("PUT", path, json))


class A:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for p in (mock.patch.object(C, "BACKUP_DIR", Path(self.tmp.name, "bk")),
                  mock.patch.object(C, "layouts_catalogue", lambda cms: CAT)):
            p.start()
            self.addCleanup(p.stop)
        self.cms = FakeCms([HOME, AUTO])

    def patch_call(self):
        return [c for c in self.cms.calls if c[0] == "PATCH"][-1]

    def assert_backup_before_write(self, res):
        self.assertTrue(Path(res["backup"]).exists())
        kinds = [c[0] for c in self.cms.calls]
        self.assertLess(kinds.index("GET"), kinds.index("PATCH"))


class Home(Base):
    def test_layout_backup_and_body(self):
        r = C.home_layout(self.cms, A(parent="1", child="10", layout="SixStories", option=None))
        self.assert_backup_before_write(r)
        self.assertEqual(json.loads(Path(r["backup"]).read_text())["items"][0]["collection"], {"big": "readonly"})
        body = self.patch_call()[2]
        self.assertEqual(body["items"][0], {"id": 10, "type": "collection",
                                            "associated-metadata": {"layout": "SixStories"}})
        self.assertNotIn("collection", body["items"][0])
        self.assertEqual(body["id"], 1)
        self.assertNotIn("rules", body)

    def test_layout_validation(self):
        with self.assertRaises(CmsError):
            C.home_layout(self.cms, A(parent="1", child="10", layout="Nope", option=None))
        with self.assertRaises(CmsError):
            C.home_layout(self.cms, A(parent="1", child="10", layout="TopNews1", option=["bad=1"]))
        self.assertFalse([c for c in self.cms.calls if c[0] == "PATCH"])

    def test_layout_option_kept(self):
        C.home_layout(self.cms, A(parent="1", child="10", layout="TopNews1", option=["adUnitId=z"]))
        self.assertEqual(self.patch_call()[2]["items"][0]["associated-metadata"],
                         {"layout": "TopNews1", "adUnitId": "z"})

    def test_add_remove_move(self):
        self.cms.colls[30] = {"id": 30, "items": []}
        C.home_add(self.cms, A(parent="1", child="30", layout="SixStories", position=2))
        self.assertEqual([i["id"] for i in self.patch_call()[2]["items"]], [10, 30, 20])
        C.home_remove(self.cms, A(parent="1", child="10"))
        self.assertEqual([i["id"] for i in self.patch_call()[2]["items"]], [30, 20])
        C.home_move(self.cms, A(parent="1", child="20", to=1))   # the fake keeps state between calls
        self.assertEqual([i["id"] for i in self.patch_call()[2]["items"]], [20, 30])
        with self.assertRaises(CmsError):
            C.home_remove(self.cms, A(parent="1", child="999"))


class Rules(Base):
    def test_rules_payload(self):
        r = C.rules(self.cms, A(ref="2", section=["archives"], tag=["Pol"], template=["listicle"], sort="published-at", clear=False))
        self.assert_backup_before_write(r)
        rules = self.patch_call()[2]["rules"]
        self.assertEqual(rules["section-id"], "95")
        self.assertEqual(rules["tag-id"], "5")
        self.assertEqual(rules["story-template"], "listicle")
        self.assertEqual((rules["sort"], rules["collection-id"], rules["content-type"]),
                         ("published-at", 2, "story"))

    def test_rejects(self):
        with self.assertRaises(CmsError):
            C.rules(self.cms, A(ref="1", section=None, tag=None, template=None, sort="updated-at", clear=False))  # manual
        with self.assertRaises(CmsError):
            C.rules(self.cms, A(ref="2", section=None, tag=None, template=["nope"], sort="updated-at", clear=False))
        with self.assertRaises(CmsError):
            C.rules(self.cms, A(ref="2", section=None, tag=None, template=None, sort="x", clear=False))
        self.assertFalse([c for c in self.cms.calls if c[0] == "PATCH"])


class RulesMerge(Base):
    def setUp(self):
        super().setUp()
        self.cms.colls[2]["rules"] = {"fields": "f", "content-type": "story", "sort": "published-at",
                                       "collection-id": 2, "section-id": "95", "tag-id": "5",
                                       "story-template": "listicle"}

    def test_sort_alone_keeps_other_rules(self):
        C.rules(self.cms, A(ref="2", section=None, tag=None, template=None, sort="updated-at", clear=False))
        r = self.patch_call()[2]["rules"]
        self.assertEqual((r["section-id"], r["tag-id"], r["story-template"], r["sort"]),
                         ("95", "5", "listicle", "updated-at"))

    def test_no_sort_given_keeps_sort(self):
        C.rules(self.cms, A(ref="2", section=None, tag=["Pol"], template=None, sort=None, clear=False))
        r = self.patch_call()[2]["rules"]
        self.assertEqual((r["sort"], r["section-id"]), ("published-at", "95"))

    def test_clear_resets(self):
        C.rules(self.cms, A(ref="2", section=None, tag=None, template=None, sort=None, clear=True))
        r = self.patch_call()[2]["rules"]
        self.assertEqual(r, {"fields": C.RULE_FIELDS, "content-type": "story", "sort": "updated-at",
                             "collection-id": 2})

    def test_cli_parser_has_clear_and_no_default_sort(self):
        from qt import cli
        a = cli.build_parser().parse_args(["collection", "rules", "2", "--sort", "published-at"])
        self.assertFalse(a.clear)
        self.assertIsNone(cli.build_parser().parse_args(["collection", "rules", "2"]).sort)


class PinVerify(Base):
    def test_dropped_unpublished_story_is_an_error_with_backup(self):
        self.cms.published = {"s1", "s2", "pub"}
        with self.assertRaises(CmsError) as cm:
            C.pin(self.cms, A(ref="2", stories=["draft1", "pub"]))
        msg = str(cm.exception)
        self.assertIn("draft1", msg)
        self.assertNotIn("'pub'", msg)
        self.assertIn("published", msg)
        self.assertIn("backup", msg)
        self.assertTrue(list(Path(self.tmp.name, "bk").glob("collection-2-*.json")))

    def test_create_story_pin_failure_says_collection_exists(self):
        self.cms.published = set()
        with self.assertRaises(CmsError) as cm:
            C.create(self.cms, A(name="N", slug="n", data_source="manual", template=None,
                                 summary=None, story=["a"]))
        self.assertIn("collection 99", str(cm.exception))
        self.assertIn("WAS created", str(cm.exception))


class HomeAddRef(Base):
    def test_add_by_slug_resolves_id(self):
        self.cms.colls[7] = {"id": 7, "items": [], "story-content-ids": [], "data-source": "manual"}
        with mock.patch.object(C, "resolve_id", side_effect=lambda cms, ref: 7 if ref == "my-slug" else int(ref)):
            C.home_add(self.cms, A(parent="1", child="my-slug", layout="SixStories", position=None))
        self.assertIn({"id": 7, "type": "collection", "associated-metadata": {"layout": "SixStories"}},
                      self.patch_call()[2]["items"])

    def test_add_non_numeric_unknown_is_cmserror_not_valueerror(self):
        with mock.patch.object(C.requests, "get", return_value=mock.Mock(status_code=404, json=lambda: {})), \
                mock.patch.object(C, "website_url", lambda cms: "https://x"):
            with self.assertRaises(CmsError):
                C.home_add(self.cms, A(parent="1", child="nope", layout="SixStories", position=None))


class Pins(Base):
    def test_pin_unpin_reorder(self):
        r = C.pin(self.cms, A(ref="2", stories=["s3", "s1"]))
        self.assert_backup_before_write(r)
        b = self.patch_call()[2]
        self.assertEqual(b["story-content-ids"], ["s1", "s2", "s3"])
        self.assertEqual(b["rules"], {})
        C.unpin(self.cms, A(ref="2", stories=["s1"]))
        self.assertEqual(self.patch_call()[2]["story-content-ids"], ["s2", "s3"])
        C.reorder(self.cms, A(ref="2", stories=["s3", "s2"]))
        self.assertEqual([i["id"] for i in self.patch_call()[2]["items"]], ["s3", "s2"])
        with self.assertRaises(CmsError):
            C.reorder(self.cms, A(ref="2", stories=["s2"]))
        with self.assertRaises(CmsError):
            C.unpin(self.cms, A(ref="2", stories=["zzz"]))


class CreateDelete(Base):
    def test_create_body_then_pins(self):
        # the server ignores items sent on create, so stories are pinned in a second step
        self.cms.colls[99] = {"id": 99, "items": [], "story-content-ids": [], "data-source": "manual"}
        C.create(self.cms, A(name="N", slug="n", data_source="manual", template=None, summary=None, story=["a"]))
        body = [c for c in self.cms.calls if c[0] == "POST"][0][2]
        self.assertEqual(body["items"], [])
        self.assertNotIn("template", body)
        patch = [c for c in self.cms.calls if c[0] == "PATCH"][0]
        self.assertEqual(patch[2]["items"], [{"id": "a", "type": "story", "associated-metadata": {}}])

    def test_backups_in_same_second_do_not_collide(self):
        c = self.cms.colls[2]
        paths = {C.backup(c) for _ in range(5)}
        self.assertEqual(len(paths), 5)

    def test_delete_backs_up(self):
        r = C.delete(self.cms, A(ref="2"))
        self.assertTrue(Path(r["backup"]).exists())
        self.assertEqual(self.cms.calls[-1][1:], ("/api/story-collection/2", {"type": "content", "command": "delete"}))


if __name__ == "__main__":
    unittest.main()
