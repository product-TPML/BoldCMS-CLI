"""qt collection / home / layouts (doc: "Collections", section 3c).

Edits to a published collection go live immediately, so every write saves a
backup of the collection to backups/ first and reports its path.
"""
import argparse

import requests

from ..client import CmsError, ROOT, write_backup

BACKUP_DIR = ROOT / "backups"
COLL_KEYS = ["name", "summary", "type", "story-content-ids", "metadata", "access", "price-amount",
             "price-currency", "collection-date", "items", "data-source", "template", "slug",
             "author-id", "publish-at", "status"]
RULE_FIELDS = "author-id,content-type,q,message,story-template,updated-at,id"
SORTS = ("updated-at", "published-at")
SOURCES = ("manual", "automated", "recommended")


# --- plumbing ---------------------------------------------------------------
def website_url(cms):
    d = cms.get("/api/publisher")
    url = ((d or {}).get("data") or {}).get("website-url")
    if not url:
        raise CmsError("/api/publisher returned no website-url")
    return url.rstrip("/")


def resolve_id(cms, ref):
    """Collection id from a numeric id or a slug (slug resolved via the FE API)."""
    if str(ref).isdigit():
        return int(ref)
    try:
        r = requests.get(f"{website_url(cms)}/api/v1/collections/{ref}",
                         params={"limit": 1}, timeout=30)
    except requests.RequestException as e:
        raise CmsError(f"resolving slug {ref!r}: {e}") from e
    try:
        body = r.json() if r.status_code == 200 else None
    except ValueError:
        body = None
    if not isinstance(body, dict) or "id" not in body:
        raise CmsError(f"collection slug {ref!r} not found (HTTP {r.status_code})")
    return body["id"]


def get_collection(cms, cid):
    c = cms.get(f"/api/story-collection/{cid}")
    if not isinstance(c, dict) or "items" not in c:
        raise CmsError(f"collection {cid}: unexpected response")
    return c


def backup(c):
    return write_backup(BACKUP_DIR, f"collection-{c['id']}", c)


def slim_items(items):
    return [{"id": i["id"], "type": i["type"],
             "associated-metadata": i.get("associated-metadata") or {}} for i in items]


def update_body(c):
    body = {k: c.get(k) for k in COLL_KEYS}
    body["items"] = slim_items(c["items"])
    body["id"] = c["id"]
    if c.get("data-source") == "automated":
        body["rules"] = c.get("rules") or {}
    return body


def save(cms, c):
    """Back up the stored collection, then PATCH the edited copy. Returns result + backup path."""
    orig = get_collection(cms, c["id"])
    bk = backup(orig)
    res = cms.patch(f"/api/story-collection/{c['id']}", json=update_body(c))
    return {"id": c["id"], "backup": bk, "result": res}


def edit(cms, ref, fn):
    cid = resolve_id(cms, ref)
    c = get_collection(cms, cid)
    fn(c)
    return save(cms, c)


def sid_items(c):
    return [i for i in c["items"] if i["type"] == "story"]


def set_story_ids(c):
    c["story-content-ids"] = [i["id"] for i in sid_items(c)]


# --- collection commands -----------------------------------------------------
def get(cms, args):
    return get_collection(cms, resolve_id(cms, args.ref))


def create(cms, args):
    if args.data_source not in SOURCES:
        raise CmsError(f"--data-source must be one of {SOURCES}")
    ids = list(args.story or [])
    body = {"name": args.name, "slug": args.slug, "type": "content",
            "data-source": args.data_source, "summary": args.summary, "template": args.template}
    body = {k: v for k, v in body.items() if v is not None}
    body.update({"items": [], "story-content-ids": []})  # keys are required; stories are pinned below
    created = cms.post("/api/story-collection", json=body)
    if ids:
        # the server ignores items sent on create (verified live), so pin afterwards
        try:
            return pin(cms, argparse.Namespace(ref=str(created["id"]), stories=ids))
        except CmsError as e:
            raise CmsError(f"collection {created['id']} (slug {args.slug!r}) WAS created and is "
                           f"live, but pinning the stories failed: {e}", e.status, e.body) from e
    return created


def delete(cms, args):
    cid = resolve_id(cms, args.ref)
    c = get_collection(cms, cid)
    bk = backup(c)
    res = cms.put(f"/api/story-collection/{cid}", json={"type": "content", "command": "delete"})
    return {"deleted": cid, "backup": bk, "result": res}


def valid_templates(cms):
    t = cms.get("/api/content-templates")["templates"]["story"]
    rows = t.values() if isinstance(t, dict) else t
    return {r["slug"] for r in rows}


def flat_sections(nodes):
    for n in nodes:
        yield n
        yield from flat_sections(n.get("children") or [])


def section_ids(cms, values):
    nodes = [n for n in flat_sections(cms.get("/api/section?format=tree")) if not n.get("deleted-at")]
    out = []
    for v in values:
        if str(v).isdigit() and any(str(n["id"]) == str(v) for n in nodes):
            out.append(str(v))
            continue
        hit = [n for n in nodes if v in (n["slug"], n["name"])]
        if len(hit) != 1:
            raise CmsError(f"section {v!r}: {len(hit)} matches; valid slugs: "
                           f"{sorted(n['slug'] for n in nodes)[:40]}...")
        out.append(str(hit[0]["id"]))
    return out


def tag_ids(cms, values):
    out = []
    for v in values:
        if str(v).isdigit():
            out.append(str(v))
            continue
        tags = cms.get("/api/tag", params={"q": v, "limit": 20}).get("tags", [])
        hit = [t for t in tags if v in (t["name"], t["slug"])]
        if len(hit) != 1:
            raise CmsError(f"tag {v!r}: {len(hit)} exact matches")
        out.append(str(hit[0]["id"]))
    return out


def build_rules(cid, sections=None, tags=None, templates=None, sort=None, existing=None):
    """Merge: options given replace the existing value, options not given keep it."""
    existing = existing or {}
    sort = sort or existing.get("sort") or "updated-at"
    if sort not in SORTS:
        raise CmsError(f"--sort must be one of {SORTS}")
    rules = {**existing, "fields": RULE_FIELDS, "content-type": "story", "sort": sort,
             "collection-id": cid}
    for key, vals in (("section-id", sections), ("tag-id", tags), ("story-template", templates)):
        if vals:
            rules[key] = ",".join(vals)
    return rules


def rules(cms, args):
    cid = resolve_id(cms, args.ref)
    if args.template:
        bad = set(args.template) - valid_templates(cms)
        if bad:
            raise CmsError(f"unknown story template(s) {sorted(bad)}")
    if args.sort is not None and args.sort not in SORTS:
        raise CmsError(f"--sort must be one of {SORTS}")
    sections = section_ids(cms, args.section) if args.section else None
    tags = tag_ids(cms, args.tag) if args.tag else None

    def fn(c):
        if c.get("data-source") != "automated":
            raise CmsError(f"collection {cid} is {c.get('data-source')!r}, not automated; "
                           "rules apply only to automated collections")
        existing = {} if args.clear else (c.get("rules") or {})
        c["rules"] = build_rules(cid, sections, tags, args.template, args.sort, existing)
    return edit(cms, cid, fn)


def pin(cms, args):
    def fn(c):
        have = {i["id"] for i in sid_items(c)}
        for s in args.stories:
            if s not in have:
                c["items"].append({"id": s, "type": "story", "associated-metadata": {}})
                have.add(s)
        set_story_ids(c)
    res = edit(cms, args.ref, fn)
    # the server silently drops stories that are not published: re-read and compare
    kept = {i["id"] for i in sid_items(get_collection(cms, res["id"]))}
    missing = [s for s in args.stories if s not in kept]
    if missing:
        raise CmsError(f"collection {res['id']}: the server did not keep {missing}. Only "
                       f"published stories stay pinned (is each one published?). Nothing else was "
                       f"changed; backup of the previous state: {res['backup']}")
    return res


def unpin(cms, args):
    def fn(c):
        have = {i["id"] for i in sid_items(c)}
        missing = [s for s in args.stories if s not in have]
        if missing:
            raise CmsError(f"not pinned/present: {missing}")
        c["items"] = [i for i in c["items"] if not (i["type"] == "story" and i["id"] in args.stories)]
        set_story_ids(c)
    return edit(cms, args.ref, fn)


def reorder(cms, args):
    def fn(c):
        cur = [i for i in sid_items(c)]
        if sorted(args.stories) != sorted(i["id"] for i in cur) or len(set(args.stories)) != len(args.stories):
            raise CmsError("reorder needs exactly the collection's current story ids, each once")
        by = {i["id"]: i for i in cur}
        new = iter(by[s] for s in args.stories)
        c["items"] = [next(new) if i["type"] == "story" else i for i in c["items"]]
        set_story_ids(c)
    return edit(cms, args.ref, fn)


# --- layouts / home ------------------------------------------------------------
def layouts_catalogue(cms):
    url = f"{website_url(cms)}/template-options.json"
    try:
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        return r.json()["collection-layouts"]
    except (requests.RequestException, ValueError, KeyError) as e:
        raise CmsError(f"could not read {url}: {e}") from e


def layouts(cms, args):
    cat = layouts_catalogue(cms)
    return [{"name": l["name"], "display": l.get("display"),
             "options": [o["name"] for o in l.get("options") or []]} for l in cat]


def parse_opts(pairs):
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise CmsError(f"--option expects KEY=VALUE, got {p!r}")
        k, v = p.split("=", 1)
        out[k] = v
    return out


def find_child(c, child):
    for n, i in enumerate(c["items"]):
        if i["type"] == "collection" and str(i["id"]) == str(child):
            return n
    raise CmsError(f"collection {child} is not an item of collection {c['id']}")


def home_layout(cms, args):
    opts = parse_opts(args.option)
    cat = {l["name"]: l for l in layouts_catalogue(cms)}
    if args.layout not in cat:
        raise CmsError(f"unknown layout {args.layout!r}; valid: {sorted(cat)}")
    allowed = {o["name"] for o in cat[args.layout].get("options") or []}
    bad = set(opts) - allowed
    if bad:
        raise CmsError(f"options {sorted(bad)} not valid for {args.layout}; valid: {sorted(allowed)}")

    def fn(c):
        i = c["items"][find_child(c, args.child)]
        i["associated-metadata"] = {**(i.get("associated-metadata") or {}),
                                    "layout": args.layout, **opts}
    return edit(cms, args.parent, fn)


def home_add(cms, args):
    cat = {l["name"]: l for l in layouts_catalogue(cms)}
    if args.layout not in cat:
        raise CmsError(f"unknown layout {args.layout!r}; valid: {sorted(cat)}")
    child = resolve_id(cms, args.child)    # id or slug
    get_collection(cms, child)             # the child must exist

    def fn(c):
        if any(i["type"] == "collection" and str(i["id"]) == str(child) for i in c["items"]):
            raise CmsError(f"collection {child} is already on the page")
        pos = args.position - 1 if args.position is not None else len(c["items"])
        if not 0 <= pos <= len(c["items"]):
            raise CmsError(f"--position must be 1..{len(c['items']) + 1}")
        c["items"].insert(pos, {"id": child, "type": "collection",
                                "associated-metadata": {"layout": args.layout}})
    return edit(cms, args.parent, fn)


def home_remove(cms, args):
    def fn(c):
        del c["items"][find_child(c, args.child)]
    return edit(cms, args.parent, fn)


def home_move(cms, args):
    def fn(c):
        n = find_child(c, args.child)
        if not 1 <= args.to <= len(c["items"]):
            raise CmsError(f"--to must be 1..{len(c['items'])}")
        c["items"].insert(args.to - 1, c["items"].pop(n))
    return edit(cms, args.parent, fn)


def register(sub):
    m = sub.add_parser("collection", help="collections").add_subparsers(dest="coll_cmd", required=True)
    p = m.add_parser("get")
    p.add_argument("ref", help="id or slug")
    p.set_defaults(func=get)
    p = m.add_parser("create", help="create a collection (published immediately)")
    p.add_argument("--name", required=True)
    p.add_argument("--slug", required=True)
    p.add_argument("--data-source", default="manual", choices=SOURCES)
    p.add_argument("--template", default=None)
    p.add_argument("--summary", default=None)
    p.add_argument("--story", nargs="*", help="story ids to start with")
    p.set_defaults(func=create)
    p = m.add_parser("delete", help="delete a collection (backup first)")
    p.add_argument("ref")
    p.set_defaults(func=delete)
    p = m.add_parser("rules", help="change the rules of an automated collection (merge: "
                       "options not given keep their current value; --clear resets first)")
    p.add_argument("ref")
    p.add_argument("--section", nargs="+", help="section ids, slugs or names (replaces the current sections)")
    p.add_argument("--tag", nargs="+", help="tag ids or exact names (replaces the current tags)")
    p.add_argument("--template", nargs="+", help="story template slugs (replaces the current ones)")
    p.add_argument("--sort", default=None, choices=SORTS, help="default: keep the current sort (updated-at if none)")
    p.add_argument("--clear", action="store_true",
                   help="drop all existing section/tag/template/sort rules first, then apply the options given")
    p.set_defaults(func=rules)
    for name, fn in (("pin", pin), ("unpin", unpin), ("reorder", reorder)):
        p = m.add_parser(name)
        p.add_argument("ref")
        p.add_argument("stories", nargs="+", help="story ids")
        p.set_defaults(func=fn)

    h = sub.add_parser("home", help="home page blocks").add_subparsers(dest="home_cmd", required=True)

    def common(p):
        p.add_argument("--parent", default="home", help="parent collection id or slug (default: home)")
    p = h.add_parser("layout")
    common(p)
    p.add_argument("child")
    p.add_argument("layout")
    p.add_argument("--option", action="append", help="KEY=VALUE, valid for the layout (repeatable)")
    p.set_defaults(func=home_layout)
    p = h.add_parser("add")
    common(p)
    p.add_argument("child", help="collection id or slug")
    p.add_argument("--layout", required=True)
    p.add_argument("--position", type=int, help="1-based; default: end")
    p.set_defaults(func=home_add)
    p = h.add_parser("remove")
    common(p)
    p.add_argument("child")
    p.set_defaults(func=home_remove)
    p = h.add_parser("move")
    common(p)
    p.add_argument("child")
    p.add_argument("--to", type=int, required=True, help="new 1-based position")
    p.set_defaults(func=home_move)

    p = sub.add_parser("layouts", help="list collection block layouts (FE /template-options.json)")
    p.set_defaults(func=layouts)
