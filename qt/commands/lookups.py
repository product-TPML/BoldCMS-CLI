"""qt sections|tags|entities|authors list, qt publisher."""
from .. import story_ops as ops


def sections_list(cms, a):
    tree = cms.get("/api/section?include-deleted=true&format=tree")
    return ops.flatten_sections(tree, include_deleted=a.include_deleted)


def tags_list(cms, a):
    return cms.get("/api/tag", params=_params(a, q=a.q))


def entities_list(cms, a):
    return cms.get("/api/entity", params=_params(a, q=a.q, type=a.type))


def authors_list(cms, a):
    return cms.get("/api/author", params=_params(a, q=a.q, fields="id,name,email"))


def publisher(cms, a):
    return cms.get("/api/publisher")


def _params(a, **extra):
    p = {"limit": a.limit, "offset": a.offset}
    p.update({k: v for k, v in extra.items() if v is not None})
    return p


def _paged(ss, name, func, q=True, extra=None):
    x = ss.add_parser(name, help=f"list {name}")
    sx = x.add_subparsers(dest="cmd", required=True)
    l = sx.add_parser("list")
    if q:
        l.add_argument("--q", help="filter text")
    else:
        l.set_defaults(q=None)
    l.add_argument("--limit", type=int, default=50)
    l.add_argument("--offset", type=int, default=0)
    for flag, h in (extra or {}).items():
        l.add_argument(flag, help=h)
    l.set_defaults(func=func)
    return l


def register(sub):
    x = sub.add_parser("sections", help="section tree, flattened")
    sx = x.add_subparsers(dest="cmd", required=True)
    l = sx.add_parser("list")
    l.add_argument("--include-deleted", action="store_true")
    l.set_defaults(func=sections_list)
    _paged(sub, "tags", tags_list)
    _paged(sub, "entities", entities_list, extra={"--type": "entity type(s), comma-separated"})
    _paged(sub, "authors", authors_list)
    p = sub.add_parser("publisher", help="GET /api/publisher")
    p.set_defaults(func=publisher)
