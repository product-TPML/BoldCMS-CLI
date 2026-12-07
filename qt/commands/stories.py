"""qt stories list / qt story get|create|edit|section|publish|status|retract|template|log."""
import copy
import json

from .. import story_ops as ops
from ..client import CmsError
from . import story_edit as story_edit_cmds


# --- handlers --------------------------------------------------------------
def stories_list(cms, a):
    r = ops.workspace_filtered(cms, q=a.q, status=a.status, section=a.section, tag=a.tag,
                               author=a.author, template=a.template, limit=a.limit, offset=a.offset)
    return {"hits": r.get("hits"), "offset": a.offset, "limit": a.limit,
            "aggregations": r.get("aggregations"), "stories": r["stories"]}


def story_get(cms, a):
    doc = ops.get_story_doc(cms, a.id)
    if not a.body:
        return doc
    s = doc["story"]
    return {"id": s.get("id"), "headline": s.get("headline"), "subheadline": s.get("subheadline"),
            "status": s.get("status"), "story-template": s.get("story-template"),
            "slug": s.get("slug"), "hero-image": s.get("hero-image"),
            "body": ops.ordered_body(s), "workflow-transitions": doc.get("workflow-transitions")}


def story_create(cms, a):
    extra = None
    if a.from_file:
        try:
            with open(a.from_file, encoding="utf-8") as f:
                extra = json.load(f)
        except (OSError, ValueError) as e:
            raise CmsError(f"cannot read --from {a.from_file}: {e}") from e
        if not isinstance(extra, dict):
            raise CmsError("--from file must contain a JSON object")
    body = ops.read_text_arg(a.body) if a.body is not None else None
    sections = [ops.find_section(cms, a.section)] if a.section else None
    file_template = (extra or {}).pop("story-template", None)     # command-line flags win over --from
    template = a.template or file_template or "text"
    payload = ops.build_create_payload(a.headline, body, template=template,
                                       author=ops.my_author(cms), sections=sections, extra=extra)
    r = cms.post(f"/api/story/new/story-version{ops.FMT}", json=payload)
    s = (r or {}).get("story") if isinstance(r, dict) else None
    if not s or not s.get("id"):
        raise CmsError("create returned no story id")
    return {"id": s["id"], "status": s.get("status"), "version": s.get("version"),
            "slug": s.get("slug"), "story-template": s.get("story-template"),
            "note": "create response omits story-elements; run `qt story get <id> --body` to confirm"}


def _plain_text_ids(story):
    """Top-level plain text elements (type text, no subtype) in body order: [(card_id, element_id)]."""
    out = []
    for node in story.get("tree") or []:
        cid = node["content-id"]
        for eid in story["cards"][cid].get("tree") or []:
            el = story["story-elements"][eid]
            if el.get("type") == "text" and not el.get("subtype"):
                out.append((cid, eid))
    return out


def apply_edits(story, headline=None, subheadline=None, template=None, body=None,
                body_index=0, fields=None):
    """Mutate a story object (from GET) per the edit flags and return it."""
    changed = False
    story["updated-cards"] = []
    for key, val in (("headline", headline), ("subheadline", subheadline), ("story-template", template)):
        if val is not None:
            story[key] = val
            changed = True
    if body is not None:
        plain = _plain_text_ids(story)
        if not plain:
            raise CmsError("story has no plain text element to replace")
        if not 0 <= body_index < len(plain):
            raise CmsError(f"--body-index {body_index} out of range: story has {len(plain)} plain text elements")
        cid, eid = plain[body_index]
        story["story-elements"][eid]["text"] = ops.body_to_html(body)
        story["updated-cards"] = [cid]
        changed = True
    for k, v in (fields or {}).items():
        story[k] = v
        changed = True
    if not changed:
        raise CmsError("nothing to change: give at least one edit flag")
    return story


def _edit_and_maybe_publish(cms, story_id, publish, **edits):
    doc = ops.get_story_doc(cms, story_id)       # GET immediately before writing
    was = doc["story"].get("status")
    story = apply_edits(copy.deepcopy(doc["story"]), **edits)
    saved = ops.save_story(cms, story)
    out = {"id": story_id, "version": saved.get("version"), "status": saved.get("status"),
           "previous-status": was}
    if publish:
        out["publish"] = ops.publish(cms, story_id)
        out["status"] = out["publish"]["status"]
    else:
        out["note"] = "saved as a new draft version; the live version is unchanged until published"
    return out


def story_edit(cms, a):
    fields = {}
    for kv in a.field or []:
        if "=" not in kv:
            raise CmsError(f"--field expects KEY=JSON, got {kv!r}")
        k, v = kv.split("=", 1)
        fields[k] = ops.parse_json_arg(v, f"--field {k}")
    body = ops.read_text_arg(a.body) if a.body is not None else None
    return _edit_and_maybe_publish(cms, a.id, a.publish, headline=a.headline,
                                   subheadline=a.subheadline, template=a.template, body=body,
                                   body_index=a.body_index, fields=fields)


def story_section(cms, a):
    sec = ops.find_section(cms, a.slug)
    return _edit_and_maybe_publish(cms, a.id, a.publish, fields={"sections": [sec]})


def story_template(cms, a):
    """Change template. Republishes (correction-publish) only if the story is live, unless --no-publish."""
    doc = ops.get_story_doc(cms, a.id)
    live = doc["story"].get("status") == "published"
    return _edit_and_maybe_publish(cms, a.id, live and not a.no_publish, template=a.slug)


def story_publish(cms, a):
    return ops.publish(cms, a.id)


def parse_publish_at(value):
    """--publish-at is epoch MILLISECONDS; reject non-integers and epoch seconds."""
    if value is None:
        return None
    try:
        n = int(str(value).strip())
    except ValueError:
        raise CmsError(f"--publish-at must be an integer epoch in milliseconds, got {value!r}") from None
    if n < 10 ** 11:
        raise CmsError(f"--publish-at {n} looks like epoch seconds; give epoch milliseconds "
                       f"(e.g. {n * 1000})")
    return n


def story_status(cms, a):
    publish_at = parse_publish_at(a.publish_at)
    cur = ops.transition(cms, a.id, a.action, publish_at=publish_at)
    return {"id": a.id, "action": a.action, "current-status": cur}


def story_retract(cms, a):
    cur = ops.transition(cms, a.id, "story-retract")
    return {"id": a.id, "action": "story-retract", "current-status": cur}


def story_log(cms, a):
    return ops.activity_log(cms, a.id)


# --- parser ------------------------------------------------------------------
def register(sub):
    p = sub.add_parser("stories", help="list stories (workspace)")
    ss = p.add_subparsers(dest="cmd", required=True)
    l = ss.add_parser("list", help="POST /api/workspace listing")
    l.add_argument("--status", default="all", choices=ops.STATUSES)
    l.add_argument("--limit", type=int, default=20)
    l.add_argument("--offset", type=int, default=0)
    l.add_argument("--section", help="section slug or id (comma-separated ids)")
    l.add_argument("--tag", help="tag id, or exact tag name/slug")
    l.add_argument("--author", help="author id (comma-separated)")
    l.add_argument("--template", help="story template slug")
    l.add_argument("--q", help="free-text query")
    l.set_defaults(func=stories_list)

    p = sub.add_parser("story", help="read and change one story")
    s = p.add_subparsers(dest="cmd", required=True)
    g = s.add_parser("get", help="read a story")
    g.add_argument("id")
    g.add_argument("--body", action="store_true", help="ordered plain body reconstruction")
    g.set_defaults(func=story_get)

    c = s.add_parser("create", help="create a draft story")
    c.add_argument("--headline")
    c.add_argument("--body", help="HTML or plain text; @file reads from a file")
    c.add_argument("--template", help="template slug (default text)")
    c.add_argument("--section", help="section slug or id")
    c.add_argument("--from", dest="from_file", help="article.json: partial story object overriding defaults; "
                                                  "--headline/--template/--section on the command line win over the file")
    c.set_defaults(func=story_create)

    e = s.add_parser("edit", help="save changes as a new draft version")
    e.add_argument("id")
    e.add_argument("--headline")
    e.add_argument("--subheadline")
    e.add_argument("--template")
    e.add_argument("--body", help="replaces one plain text element (see --body-index); @file allowed")
    e.add_argument("--body-index", type=int, default=0,
                   help="which top-level plain text element to replace (0-based, default 0)")
    e.add_argument("--field", action="append", help="KEY=JSON story-level field, repeatable")
    e.add_argument("--publish", action="store_true", help="then submit/approve/publish")
    e.set_defaults(func=story_edit)

    x = s.add_parser("section", help="set the story's section")
    x.add_argument("id")
    x.add_argument("slug")
    x.add_argument("--publish", action="store_true")
    x.set_defaults(func=story_section)

    x = s.add_parser("publish", help="walk draft -> submit -> approve -> publish")
    x.add_argument("id")
    x.set_defaults(func=story_publish)

    x = s.add_parser("status", help="run one workflow action, e.g. story-submit")
    x.add_argument("id")
    x.add_argument("action")
    x.add_argument("--publish-at", help="epoch milliseconds (not seconds), for story-schedule")
    x.set_defaults(func=story_status)

    x = s.add_parser("retract", help="story-retract (published -> draft)")
    x.add_argument("id")
    x.set_defaults(func=story_retract)

    x = s.add_parser("template", help="change template; republishes if the story is live")
    x.add_argument("id")
    x.add_argument("slug")
    x.add_argument("--no-publish", action="store_true")
    x.set_defaults(func=story_template)

    x = s.add_parser("log", help="activity log, paged to the end")
    x.add_argument("id")
    x.set_defaults(func=story_log)
    story_edit_cmds.register_into(s)    # elements, element add|update|remove|move, hero, tags, authors, seo, sections
