"""qt pages ... (doc: "Static pages"). Content is base64(UTF-8) on writes only."""
import base64
from pathlib import Path

from ..client import CmsError, ROOT, write_backup

BACKUP_DIR = ROOT / "backups"
STATUSES = ("draft", "publish", "retract")
MIMES = ("text/html", "application/json", "application/xml", "text/plain")


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def backup(page):
    return write_backup(BACKUP_DIR, f"page-{page['id']}", page)


def read_file(path):
    """File content as UTF-8 text with line endings exactly as stored (no newline translation)."""
    try:
        return Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError as e:
        raise CmsError(f"{path}: not valid UTF-8 ({e})") from e
    except OSError as e:
        raise CmsError(f"{path}: {e.strerror or e}") from e


def fetch(cms, pid):
    page = cms.get(f"/api/static-pages/{pid}")
    if not isinstance(page, dict) or "id" not in page:
        raise CmsError(f"static page {pid}: unexpected response")
    return page


def put_page(cms, page, content, status=None):
    if status is not None and status not in STATUSES:
        raise CmsError(f"status must be one of {STATUSES}")
    # the server answers 500 when null fields (source-path, deleted-at) are echoed back
    body = {k: v for k, v in page.items() if v is not None}
    body["content"] = b64(content)
    if status:
        body["status"] = status
    return cms.put(f"/api/static-pages/{page['id']}", json=body)


def list_(cms, args):
    out, offset = [], 0
    while True:
        rows = cms.get("/api/static-pages", params={"limit": 20, "offset": offset})["static-pages"]
        out += rows
        if len(rows) < 20 or (args.limit and len(out) >= args.limit):
            break
        offset += 20
    if args.limit:
        out = out[:args.limit]
    return [{k: r.get(k) for k in ("id", "slug", "title", "status", "source-path")} for r in out]


def pull(cms, args):
    page = fetch(cms, args.id)
    res = {"id": page["id"], "backup": backup(page)}
    if args.out:
        Path(args.out).write_bytes((page.get("content") or "").encode("utf-8"))   # keeps \r\n
        res["out"] = args.out
    else:
        res["page"] = page
    return res


def push(cms, args):
    content = read_file(args.file)
    page = fetch(cms, args.id)
    bk = backup(page)
    r = put_page(cms, page, content, args.status)
    return {"id": page["id"], "backup": bk, "result": r}


def set_status(status):
    def run(cms, args):
        page = fetch(cms, args.id)
        bk = backup(page)
        return {"id": page["id"], "status": status, "backup": bk,
                "result": put_page(cms, page, page.get("content") or "", status)}
    return run


def create(cms, args):
    if args.mime not in MIMES:
        raise CmsError(f"--mime must be one of {MIMES}")
    if args.status not in STATUSES:
        raise CmsError(f"--status must be one of {STATUSES}")
    content = read_file(args.file)
    r = cms.post("/api/static-pages", json={
        "slug": args.slug, "title": args.title, "content": b64(content),
        "status": args.status, "metadata": {"mime-type": args.mime}})
    page = r.get("id") if isinstance(r, dict) else None
    if not isinstance(page, dict):
        raise CmsError(f"unexpected create response: {str(r)[:200]}")
    return page  # the API wraps the new page under "id"


def delete(cms, args):
    page = fetch(cms, args.id)
    bk = backup(page)
    cms.delete(f"/api/static-pages/{args.id}")
    return {"deleted": args.id, "backup": bk}


def register(sub):
    m = sub.add_parser("pages", help="static pages").add_subparsers(dest="pages_cmd", required=True)
    p = m.add_parser("list")
    p.add_argument("--limit", type=int, default=0, help="0 = all")
    p.set_defaults(func=list_)
    p = m.add_parser("pull", help="fetch a page (also saves a backup)")
    p.add_argument("id", type=int)
    p.add_argument("--out", help="write the page content to this file")
    p.set_defaults(func=pull)
    p = m.add_parser("push", help="replace a page's content from a file (backs up first)")
    p.add_argument("id", type=int)
    p.add_argument("--file", required=True)
    p.add_argument("--status", choices=STATUSES)
    p.set_defaults(func=push)
    for name in ("publish", "retract"):
        p = m.add_parser(name)
        p.add_argument("id", type=int)
        p.set_defaults(func=set_status("publish" if name == "publish" else "retract"))
    p = m.add_parser("create")
    p.add_argument("--slug", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--file", required=True)
    p.add_argument("--mime", default="text/html", choices=MIMES)
    p.add_argument("--status", default="draft", choices=STATUSES)
    p.set_defaults(func=create)
    p = m.add_parser("delete", help="delete a page (backup first)")
    p.add_argument("id", type=int)
    p.set_defaults(func=delete)
