"""qt search <q> [--published] [--section --tag --author --template --status --limit]."""
from .. import story_ops as ops
from ..client import CmsError


def search(cms, a):
    filtered = any([a.section, a.tag, a.author, a.template, a.status])
    if filtered:
        status = a.status or "all"
        if a.published:
            if status not in ("all", "published"):
                raise CmsError(f"--published conflicts with --status {status}")
            status = "published"
        r = ops.workspace_filtered(cms, q=a.q, status=status, section=a.section, tag=a.tag,
                                   author=a.author, template=a.template, limit=a.limit)
        return {"source": "workspace", "hits": r.get("hits"), "stories": r["stories"]}
    path = "/api/search/published" if a.published else "/api/search"
    r = cms.get(path, params={"q": a.q, "limit": a.limit})
    if not isinstance(r, dict) or not isinstance(r.get("stories"), list):
        raise CmsError(f"{path} returned no 'stories' list")
    return {"source": path, "hits": r.get("hits"), "stories": r["stories"]}


def register(sub):
    p = sub.add_parser("search", help="full-text search")
    p.add_argument("q")
    p.add_argument("--published", action="store_true", help="published stories only")
    p.add_argument("--section", help="section slug or id")
    p.add_argument("--tag", help="tag id, or exact tag name/slug")
    p.add_argument("--author", help="author id")
    p.add_argument("--template")
    p.add_argument("--status", choices=ops.STATUSES)
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=search)
