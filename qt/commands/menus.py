"""qt menu list / sync (doc: "Menu management endpoints").

CSV columns: title,parent,item-type,link[,color]
  parent    = full path of the parent item ("Top > Sub"), blank for top level;
              the parent row must appear earlier in the CSV
  item-type = link | placeholder (the only confirmed types); link needs a URL
  color     = optional, defaults to #FFFFFF (the value seen in successful requests)
Items are matched to existing ones by path (titles joined with " > ").
"""
import csv

import requests

from ..client import CmsError, ROOT, write_backup

BACKUP_DIR = ROOT / "backups"
SEP = " > "
TYPES = ("link", "placeholder")
DEFAULT_COLOR = "#FFFFFF"


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    need = {"title", "parent", "item-type", "link"}
    if not rows:
        raise CmsError(f"{path}: no rows")
    missing = need - set(rows[0])
    if missing:
        raise CmsError(f"{path}: missing columns {sorted(missing)}")
    return parse_rows(rows)


def parse_rows(rows):
    out, seen = [], set()
    for n, r in enumerate(rows, start=2):
        title = (r.get("title") or "").strip()
        parent = (r.get("parent") or "").strip()
        typ = (r.get("item-type") or "").strip()
        link = (r.get("link") or "").strip()
        color = (r.get("color") or "").strip() or DEFAULT_COLOR
        if not title or "\n" in title or SEP.strip() in title:
            raise CmsError(f"row {n}: title empty or contains '>'")
        if typ not in TYPES:
            raise CmsError(f"row {n}: item-type must be one of {TYPES}, got {typ!r}")
        if typ == "link" and not link:
            raise CmsError(f"row {n}: link item needs a link")
        path = parent + SEP + title if parent else title
        if path in seen:
            raise CmsError(f"row {n}: duplicate path {path!r}")
        if parent and parent not in seen:
            raise CmsError(f"row {n}: parent {parent!r} must appear earlier in the CSV")
        seen.add(path)
        out.append({"path": path, "title": title, "parent": parent or None,
                    "item-type": typ, "link": link if typ == "link" else None, "color": color})
    return out


def resolve_group(cms, ref):
    groups = cms.get("/api/menu-group")
    for g in groups:
        if str(g["id"]) == str(ref) or g["slug"] == ref:
            return g
    raise CmsError(f"menu group {ref!r} not found; choices: {[g['slug'] for g in groups]}")


def existing_paths(items):
    """path -> item for the existing items; raises on ambiguous paths."""
    by_id = {i["id"]: i for i in items}
    cache = {}

    def path(i):
        if i["id"] not in cache:
            pid = i.get("parent-id")
            if pid is None:
                cache[i["id"]] = i["title"]
            else:
                if pid not in by_id:
                    raise CmsError(f"menu item {i['id']} has unknown parent {pid}")
                cache[i["id"]] = path(by_id[pid]) + SEP + i["title"]
        return cache[i["id"]]
    out = {}
    for i in items:
        p = path(i)
        if p in out:
            raise CmsError(f"existing menu has two items at path {p!r}; fix by hand first")
        out[p] = i
    return out


def _children_titles(items, parent_id):
    kids = [i for i in items if i.get("parent-id") == parent_id]
    return [k["title"] for k in sorted(kids, key=lambda k: k.get("rank") or 0)]


def build_plan(items, desired, prune=False, reorder=False):
    """Pure function. Returns {"ops": [...], "notes": [...]}.
    ops: {"op": "create"|"update"|"delete", ...}; executed in list order."""
    ex = existing_paths(items)
    by_id = {i["id"]: i for i in items}
    notes = []
    d_paths = {d["path"] for d in desired}

    # sibling groups whose final order would not match the CSV
    groups = {}
    for d in desired:
        groups.setdefault(d["parent"], []).append(d["title"])
    rebuild = set()
    for parent, want in groups.items():
        if parent is None:
            have = _children_titles(items, None)
        elif parent in ex:
            have = _children_titles(items, ex[parent]["id"])
        else:
            continue   # parent is new: all children are created in CSV order
        final = [t for t in have if (t in want) or not prune] + \
                [t for t in want if t not in have]
        if final != want:
            if reorder:
                rebuild.add(parent)
            else:
                notes.append(f"order under {parent or '<top>'} will not match the CSV "
                             f"(use --reorder to delete and recreate siblings)")

    rebuilt = set()
    rb, pr = {}, {}   # ids deleted for a rebuild (before creates) / for prune (after)

    def descendants(iid):
        return [i for i in items if iid in (i.get("ancestor-ids") or [])]

    steps = []
    for d in desired:
        p = d["path"]
        is_rebuilt = d["parent"] in rebuild or d["parent"] in rebuilt
        if is_rebuilt:
            rebuilt.add(p)
            if p in ex:
                rb[ex[p]["id"]] = p
                for sub in descendants(ex[p]["id"]):
                    rb[sub["id"]] = "(descendant) " + sub["title"]
            steps.append({"op": "create", "path": p, "spec": d})
        elif p in ex:
            old = ex[p]
            data = old.get("data") or {}
            if (old.get("item-type") != d["item-type"]
                    or (data.get("link") or None) != d["link"]
                    or (data.get("color") or "").lower() != d["color"].lower()):
                steps.append({"op": "update", "path": p, "id": old["id"], "spec": d})
        else:
            steps.append({"op": "create", "path": p, "spec": d})

    # descendants of a rebuilt item that the CSV does not list are deleted and never recreated
    ex_path = {i["id"]: p for p, i in ex.items()}
    unlisted = sorted(ex_path[i] for i in rb if ex_path[i] not in d_paths)
    if prune:
        for p, old in ex.items():
            if p not in d_paths and old["id"] not in rb:
                pr[old["id"]] = p
                for sub in descendants(old["id"]):
                    if sub["id"] not in rb:
                        pr.setdefault(sub["id"], "(descendant) " + sub["title"])

    def deletes(d):
        return [{"op": "delete", "id": i, "path": d[i]} for i in
                sorted(d, key=lambda i: -len(by_id[i].get("ancestor-ids") or []))]
    return {"ops": deletes(rb) + steps + deletes(pr), "notes": notes,
            "unlisted-descendants": [] if prune else unlisted}


def item_body(spec, group, parent_id, old=None):
    data = dict((old or {}).get("data") or {})
    data["color"] = spec["color"]
    if spec["item-type"] == "link":
        data["link"] = spec["link"]
    else:
        data.pop("link", None)
    return {"menu-item": {
        "title": spec["title"], "parent-id": parent_id, "item-type": spec["item-type"],
        "item-id": (old or {}).get("item-id"), "menu-group-slug": group["slug"],
        "menu-group-id": group["id"], "data": data}}


def fetch_items(cms, group):
    d = cms.get(f"/api/menu-groups/{group['id']}/menu-items")
    if not isinstance(d, dict) or "menu-items" not in d:
        raise CmsError("menu-items response has no 'menu-items'")
    return d["menu-items"]


def list_(cms, args):
    if not args.group:
        return [{"id": g["id"], "slug": g["slug"], "name": g["name"]}
                for g in cms.get("/api/menu-group")]
    group = resolve_group(cms, args.group)
    items = fetch_items(cms, group)
    ex = existing_paths(items)
    return [{"id": i["id"], "path": p, "item-type": i["item-type"],
             "link": (i.get("data") or {}).get("link")} for p, i in ex.items()]


def sync(cms, args):
    desired = read_csv(args.csv)
    group = resolve_group(cms, args.group)
    items = fetch_items(cms, group)
    plan = build_plan(items, desired, prune=args.prune, reorder=args.reorder)
    summary = {"group": group["slug"], "notes": plan["notes"],
               "plan": [f"{o['op']} {o['path']}" for o in plan["ops"]]}
    ex = existing_paths(items)
    unlisted = plan["unlisted-descendants"]
    if unlisted:
        msg = (f"--reorder would delete menu items that are not in the CSV and cannot be recreated: "
               f"{unlisted}. Add them to the CSV, or pass --prune to delete them deliberately")
        if args.dry_run:
            return {"dry-run": True, **summary, "refused": msg}
        raise CmsError(msg)
    if args.dry_run:
        return {"dry-run": True, **summary}
    bk = write_backup(BACKUP_DIR, f"menu-{group['slug']}", items)
    ids = {p: i["id"] for p, i in ex.items()}
    deleted = {o["id"] for o in plan["ops"] if o["op"] == "delete"}
    for p in [p for p, i in ex.items() if i["id"] in deleted]:
        ids.pop(p)
    applied = []
    for o in plan["ops"]:
        try:
            apply_op(cms, o, group, ex, ids)
        except (CmsError, requests.RequestException, KeyError, ValueError) as e:
            todo = [f"{x['op']} {x['path']}" for x in plan["ops"][len(applied):]]
            raise CmsError(
                f"menu sync stopped at '{o['op']} {o['path']}': {e}. Applied before the failure "
                f"({len(applied)} of {len(plan['ops'])}): {applied or 'nothing'}. Not applied "
                f"(the failed step may or may not have taken effect): {todo}. Backup of the menu "
                f"before sync: {bk}", getattr(e, "status", None), getattr(e, "body", None)) from e
        applied.append(f"{o['op']} {o['path']}")
    return {**summary, "backup": bk, "applied": len(plan["ops"])}


def apply_op(cms, o, group, ex, ids):
    if o["op"] == "delete":
        cms.delete(f"/api/menu-item/{o['id']}")
    elif o["op"] == "update":
        spec = o["spec"]
        parent_id = ids.get(spec["parent"]) if spec["parent"] else None
        cms.put(f"/api/menu-item/{o['id']}", json=item_body(spec, group, parent_id, ex[o["path"]]))
    else:
        spec = o["spec"]
        parent_id = None
        if spec["parent"]:
            parent_id = ids.get(spec["parent"])
            if parent_id is None:
                raise CmsError(f"parent {spec['parent']!r} has no id")
        res = cms.post("/api/menu-item", json=item_body(spec, group, parent_id))
        new = res.get("menu-item", res) if isinstance(res, dict) else None
        if not new or "id" not in new:
            raise CmsError(f"create {o['path']}: response has no id: {str(res)[:200]}")
        ids[o["path"]] = new["id"]


def register(sub):
    m = sub.add_parser("menu", help="menus").add_subparsers(dest="menu_cmd", required=True)
    p = m.add_parser("list", help="list menu groups, or the items of --group")
    p.add_argument("--group", help="menu group slug or id")
    p.set_defaults(func=list_)
    p = m.add_parser("sync", help="make a menu group match a CSV (title,parent,item-type,link[,color])")
    p.add_argument("csv")
    p.add_argument("--group", required=True)
    p.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    p.add_argument("--reorder", action="store_true",
                   help="delete and recreate sibling groups whose order differs from the CSV")
    p.add_argument("--prune", action="store_true", help="delete existing items not in the CSV")
    p.set_defaults(func=sync)
