import csv
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from qt.client import CmsError
from qt.commands import menus

GROUP = {"id": 9, "slug": "g", "name": "G"}


def item(i, title, parent=None, anc=(), typ="link", link=None, rank=0, color="#FFFFFF"):
    return {"id": i, "title": title, "parent-id": parent, "ancestor-ids": list(anc), "item-type": typ,
            "rank": rank, "item-id": None, "data": {"color": color, **({"link": link} if link else {})}}


def d(*rows):
    return menus.parse_rows([dict(zip(("title", "parent", "item-type", "link"), r)) for r in rows])


class FakeCms:
    def __init__(self, items):
        self.items, self.calls, self.next = items, [], 1000

    def get(self, path, **kw):
        self.calls.append(("GET", path))
        if path == "/api/menu-group":
            return [GROUP]
        return {"menu-items": self.items}

    def post(self, path, json=None, **kw):
        self.calls.append(("POST", path, json))
        self.next += 1
        return {"menu-item": {"id": self.next}}

    def put(self, path, json=None, **kw):
        self.calls.append(("PUT", path, json))

    def delete(self, path, **kw):
        self.calls.append(("DELETE", path))


class Args:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Parse(unittest.TestCase):
    def test_errors(self):
        for rows in ([("", "", "link", "u")], [("a", "", "bogus", "")], [("a", "", "link", "")],
                     [("a", "", "placeholder", ""), ("a", "", "placeholder", "")],
                     [("b", "a", "placeholder", "")]):
            with self.assertRaises(CmsError):
                d(*rows)

    def test_paths(self):
        r = d(("A", "", "placeholder", ""), ("B", "A", "link", "u"))
        self.assertEqual([x["path"] for x in r], ["A", "A > B"])
        self.assertIsNone(r[0]["link"])


class Plan(unittest.TestCase):
    def test_parents_before_children_and_updates(self):
        items = [item(1, "A", typ="placeholder", rank=1), item(2, "B", 1, [1], link="old", rank=2)]
        want = d(("A", "", "placeholder", ""), ("B", "A", "link", "new"), ("C", "A", "link", "c"))
        ops = menus.build_plan(items, want)["ops"]
        self.assertEqual([(o["op"], o["path"]) for o in ops], [("update", "A > B"), ("create", "A > C")])

    def test_new_parent_created_first(self):
        ops = menus.build_plan([], d(("A", "", "placeholder", ""), ("B", "A", "link", "u")))["ops"]
        self.assertEqual([o["path"] for o in ops], ["A", "A > B"])

    def test_no_change_no_ops(self):
        items = [item(1, "A", link="u")]
        self.assertEqual(menus.build_plan(items, d(("A", "", "link", "u")))["ops"], [])

    def test_prune_child_first_after_creates(self):
        items = [item(1, "X", typ="placeholder"), item(2, "Y", 1, [1], link="u"),
                 item(3, "Z", 2, [1, 2], link="u"), item(4, "K", link="u")]
        ops = menus.build_plan(items, d(("K", "", "link", "u"), ("N", "", "link", "n")), prune=True)["ops"]
        self.assertEqual([(o["op"], o.get("id") or o["path"]) for o in ops],
                         [("create", "N"), ("delete", 3), ("delete", 2), ("delete", 1)])

    def test_no_prune_keeps_extras(self):
        items = [item(1, "X", link="u")]
        self.assertEqual(menus.build_plan(items, d(("K", "", "link", "u")))["ops"][0]["op"], "create")
        self.assertEqual(len(menus.build_plan(items, d(("K", "", "link", "u")))["ops"]), 1)

    def test_order_mismatch_note_and_reorder(self):
        items = [item(1, "A", link="u", rank=1), item(2, "B", link="u", rank=2)]
        want = d(("B", "", "link", "u"), ("A", "", "link", "u"))
        plan = menus.build_plan(items, want)
        self.assertEqual(plan["ops"], [])
        self.assertTrue(plan["notes"])
        ops = menus.build_plan(items, want, reorder=True)["ops"]
        self.assertEqual([(o["op"], o.get("id") or o["path"]) for o in ops],
                         [("delete", 2), ("delete", 1), ("create", "B"), ("create", "A")])

    def test_reorder_rebuilds_subtree(self):
        items = [item(1, "A", typ="placeholder", rank=1), item(2, "B", typ="placeholder", rank=2),
                 item(3, "x", 1, [1], link="u")]
        want = d(("B", "", "placeholder", ""), ("A", "", "placeholder", ""), ("x", "A", "link", "u"))
        ops = menus.build_plan(items, want, reorder=True)["ops"]
        self.assertEqual([(o["op"], o.get("id") or o["path"]) for o in ops],
                         [("delete", 3), ("delete", 2), ("delete", 1),
                          ("create", "B"), ("create", "A"), ("create", "A > x")])


class ReorderUnlisted(unittest.TestCase):
    ITEMS = [item(1, "A", typ="placeholder", rank=1), item(2, "B", typ="placeholder", rank=2),
             item(3, "Kid", 2, [2], link="u")]
    WANT = [("B", "", "placeholder", ""), ("A", "", "placeholder", "")]   # Kid not listed

    def test_plan_reports_unlisted_descendants(self):
        plan = menus.build_plan(self.ITEMS, d(*self.WANT), reorder=True)
        self.assertEqual(plan["unlisted-descendants"], ["B > Kid"])
        self.assertIn(("delete", "(descendant) Kid"), [(o["op"], o["path"]) for o in plan["ops"]])

    def test_prune_makes_it_deliberate(self):
        plan = menus.build_plan(self.ITEMS, d(*self.WANT), reorder=True, prune=True)
        self.assertEqual(plan["unlisted-descendants"], [])

    def test_listed_descendants_are_fine(self):
        want = d(("B", "", "placeholder", ""), ("Kid", "B", "link", "u"), ("A", "", "placeholder", ""))
        self.assertEqual(menus.build_plan(self.ITEMS, want, reorder=True)["unlisted-descendants"], [])


class Sync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(menus, "BACKUP_DIR", Path(self.tmp.name, "b"))
        p.start()
        self.addCleanup(p.stop)
        self.csv = Path(self.tmp.name, "m.csv")
        with open(self.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["title", "parent", "item-type", "link"])
            w.writerow(["A", "", "placeholder", ""])
            w.writerow(["B", "A", "link", "https://x/y"])

    def test_dry_run_writes_nothing(self):
        cms = FakeCms([])
        r = menus.sync(cms, Args(csv=str(self.csv), group="g", dry_run=True, reorder=False, prune=False))
        self.assertEqual(r["plan"], ["create A", "create A > B"])
        self.assertTrue(all(c[0] == "GET" for c in cms.calls))
        self.assertFalse(Path(self.tmp.name, "b").exists())

    def test_apply_uses_new_parent_id_and_backs_up(self):
        cms = FakeCms([])
        r = menus.sync(cms, Args(csv=str(self.csv), group="g", dry_run=False, reorder=False, prune=False))
        posts = [c for c in cms.calls if c[0] == "POST"]
        self.assertIsNone(posts[0][2]["menu-item"]["parent-id"])
        self.assertEqual(posts[1][2]["menu-item"]["parent-id"], 1001)
        self.assertEqual(posts[1][2]["menu-item"]["data"], {"color": "#FFFFFF", "link": "https://x/y"})
        self.assertEqual(posts[1][2]["menu-item"]["menu-group-id"], 9)
        self.assertTrue(Path(r["backup"]).exists())

    def write_csv(self, rows):
        with open(self.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["title", "parent", "item-type", "link"])
            w.writerows(rows)

    def args(self, **kw):
        return Args(csv=str(self.csv), group="g", dry_run=False, reorder=False, prune=False, **kw)

    def test_reorder_refuses_unlisted_descendants_without_prune_and_writes_nothing(self):
        cms = FakeCms([item(1, "A", typ="placeholder", rank=1), item(2, "B", typ="placeholder", rank=2),
                       item(3, "Kid", 2, [2], link="u")])
        self.write_csv([("B", "", "placeholder", ""), ("A", "", "placeholder", "")])
        a = self.args()
        a.reorder = True
        with self.assertRaises(CmsError) as cm:
            menus.sync(cms, a)
        self.assertIn("B > Kid", str(cm.exception))
        self.assertFalse([c for c in cms.calls if c[0] != "GET"])
        a.dry_run = True
        r = menus.sync(cms, a)   # dry run shows the plan and the refusal
        self.assertIn("B > Kid", r["refused"])
        self.assertIn("delete (descendant) Kid", r["plan"])

    def test_partial_failure_reports_applied_and_backup(self):
        cms = FakeCms([])
        self.write_csv([("A", "", "placeholder", ""), ("B", "", "placeholder", ""), ("C", "", "placeholder", "")])
        orig = cms.post

        def flaky(path, json=None, **kw):
            if json["menu-item"]["title"] == "B":
                raise CmsError("POST /api/menu-item -> HTTP 500: boom", 500)
            return orig(path, json=json, **kw)
        cms.post = flaky
        with self.assertRaises(CmsError) as cm:
            menus.sync(cms, self.args())
        msg = str(cm.exception)
        self.assertIn("create A", msg)           # applied
        self.assertIn("create B", msg)           # failed step
        self.assertIn("create C", msg)           # not applied
        self.assertIn("Applied before the failure (1 of 3)", msg)
        bk = list(Path(self.tmp.name, "b").glob("menu-g-*.json"))
        self.assertEqual(len(bk), 1)
        self.assertIn(str(bk[0]), msg)
        self.assertEqual(cm.exception.status, 500)

    def test_backups_do_not_collide(self):
        self.assertEqual(len({menus.write_backup(Path(self.tmp.name, "b"), "menu-g", []) for _ in range(5)}), 5)


if __name__ == "__main__":
    unittest.main()
