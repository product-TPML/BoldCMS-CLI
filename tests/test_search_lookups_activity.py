import unittest

from qt import cli
from qt.client import CmsError
from qt.commands import activity, lookups, search
from tests.fakes import FakeCms
from tests.test_stories import Args


class SearchTests(unittest.TestCase):
    def a(self, **kw):
        d = dict(q="t", published=False, section=None, tag=None, author=None, template=None, status=None, limit=5)
        d.update(kw)
        return Args(**d)

    def test_plain_and_published(self):
        c = FakeCms().on("GET", "/api/search", {"hits": 1, "stories": [{"id": "a"}]})
        search.search(c, self.a())
        search.search(c, self.a(published=True))
        self.assertEqual([x[1] for x in c.calls], ["/api/search", "/api/search/published"])
        self.assertEqual(c.calls[0][2]["params"], {"q": "t", "limit": 5})

    def test_filters_use_workspace(self):
        c = FakeCms().on("POST", "/api/workspace", {"hits": 0, "stories": []})
        search.search(c, self.a(template="live-blog", published=True))
        b = c.calls[0][2]["json"]
        self.assertEqual((b["type"], b["post-filter-status"], b["q"]), ("live-blog", "published", "t"))

    def test_published_status_conflict(self):
        with self.assertRaises(CmsError):
            search.search(FakeCms(), self.a(published=True, status="draft"))


class LookupTests(unittest.TestCase):
    def test_sections_flatten_skips_deleted(self):
        tree = [{"id": 1, "slug": "a", "name": "A", "children": [
            {"id": 2, "slug": "b", "name": "B", "parent-id": 1, "children": [], "deleted-at": 5}]}]
        c = FakeCms().on("GET", "/api/section", tree)
        self.assertEqual([s["id"] for s in lookups.sections_list(c, Args(include_deleted=False))], [1])
        self.assertEqual(len(lookups.sections_list(c, Args(include_deleted=True))), 2)

    def test_params(self):
        c = FakeCms().on("GET", "/api/author", [])
        lookups.authors_list(c, Args(q="x", limit=5, offset=0))
        self.assertEqual(c.calls[0][2]["params"], {"limit": 5, "offset": 0, "q": "x", "fields": "id,name,email"})

    def test_all_commands_register(self):
        p = cli.build_parser()
        for argv in (["sections", "list"], ["tags", "list", "--q", "x"], ["entities", "list"],
                     ["authors", "list"], ["publisher"], ["stories", "list", "--status", "draft"],
                     ["story", "get", "x", "--body"], ["story", "log", "x"],
                     ["activity", "pull", "--since", "1"], ["search", "q", "--published"]):
            self.assertTrue(callable(p.parse_args(argv).func), argv)


class ActivityTests(unittest.TestCase):
    def ev(self, i, act, who, t, name="n"):
        return {"id": i, "action-name": act, "member-id": who, "member-name": name, "changed": t}

    def test_parse_time(self):
        self.assertEqual(activity.parse_time("1700000000000"), 1700000000000)
        self.assertEqual(activity.parse_time("2026-01-01T00:00:00Z"), 1767225600000)
        for bad in ("1700000000", "2026-01-01T00:00:00", "nope"):
            with self.assertRaises(CmsError):
                activity.parse_time(bad)

    def test_summarize_kinds_and_exclusion(self):
        logs = {"s": [self.ev(1, "story-publish", 1, 100, "Ann"), self.ev(2, "story-publish", 2, 200, "syndication"),
                      self.ev(3, "story-correction-publish", 1, 300, "Ann"), self.ev(4, "story-submit", 1, 150)],
                "t": [self.ev(5, "story-publish", 1, 10, "Ann"), self.ev(6, "story-publish", 1, 250, "Ann")]}
        events, users = activity.summarize(logs, {}, 50, 1000, exclude=["Syndication"])
        kinds = sorted((e["story_id"], e["kind"]) for e in events)
        # s: first publish by Ann at 100 (earliest in log), correction at 300; syndication dropped.
        # t: earliest publish at 10 is outside the window, so 250 is a republish.
        self.assertEqual(kinds, [("s", "correction"), ("s", "first"), ("t", "republish")])
        self.assertEqual(users[0]["member_id"], 1)
        self.assertEqual((users[0]["first"], users[0]["republish"], users[0]["correction"], users[0]["stories"]), (1, 1, 1, 2))

    def test_pull_pages_until_window(self):
        def ws(p, kw):
            off = kw["json"]["offset"]
            pages = {0: [{"id": "a", "updated-at": 900}, {"id": "b", "updated-at": 800}],
                     100: [{"id": "c", "updated-at": 100}]}
            return {"stories": pages.get(off, [])}
        c = FakeCms().on("POST", "/api/workspace", ws)
        c.on("GET", "/api/story/", lambda p, k: {"events": [], "page": {"total": 0}})
        c.base = "x"
        got = activity.list_published_since(c, 500)
        self.assertEqual([s["id"] for s in got], ["a", "b"])
        self.assertEqual(len(c.calls), 2)  # page 0 all in window -> fetch page 100, which crosses it


if __name__ == "__main__":
    unittest.main()
