"""Shared story helpers for the qt commands (payload building, workspace
listing, section lookup, the publish state machine). Pure functions of a Cms
object so they can be unit-tested with a fake. Doc: quintype-cms-api.md.
Every failure raises CmsError; nothing is defaulted silently."""
import html
import json
import re
import uuid

from .client import CmsError

FMT = "?format=itsman-x"
# Full UI field list: a shorter list makes /api/workspace return 500 (doc, Search).
WS_FIELDS = ("authors,author-name,author-id,content-type,q,headline,message,is-published,"
             "linked-story-id,slug,story-content-id,story-template,updated-at,id,status,"
             "publish-at,last-published-at,embargoed-till,is-embargoed,first-published-at")
STATUSES = ("all", "published", "draft", "open", "pending-approval", "approved",
            "rejected", "scheduled")
# Forward preference when walking to published; correction-publish first so a
# story that was live before goes out as a correction (doc: Editing a published story).
FORWARD = ("story-correction-publish", "story-publish", "story-approve", "story-submit")


def tmp_id(prefix):
    """Placeholder id, unique within a payload (uuid4), keeping the doc's prefix."""
    return f"{prefix}-{uuid.uuid4().hex}"


# --- reading -----------------------------------------------------------
def get_story_doc(cms, story_id):
    d = cms.get(f"/api/story/{story_id}{FMT}")
    if not isinstance(d, dict) or "story" not in d:
        raise CmsError(f"unexpected story response for {story_id}")
    return d


def ordered_body(story):
    """Ordered plain reconstruction: story.tree -> cards -> card.tree -> story-elements
    (doc: Ordered body reconstruction recipe). Hero image is returned separately."""
    cards, elements = story.get("cards") or {}, story.get("story-elements") or {}
    out = []
    for ci, node in enumerate(story.get("tree") or []):
        cid = node["content-id"]
        if cid not in cards:
            raise CmsError(f"card {cid} in story tree but not in cards")
        for ei, eid in enumerate(cards[cid].get("tree") or []):
            if eid not in elements:
                raise CmsError(f"element {eid} in card {cid} tree but not in story-elements")
            out.append(_describe(ci, ei, elements[eid], elements))
    return out


def _describe(ci, ei, el, elements):
    row = {"card-index": ci, "element-index": ei, "id": el.get("id"),
           "type": el.get("type"), "subtype": el.get("subtype")}
    t = el.get("type")
    if t == "image":
        img = el.get("image") or {}
        row.update(url=img.get("url"), caption=img.get("caption"))
    elif t == "composite":
        kids = []
        for k in el.get("tree") or []:
            if k not in elements:
                raise CmsError(f"child {k} of composite {el.get('id')} missing from story-elements")
            kids.append(_describe(ci, ei, elements[k], elements))
        row["children"] = kids
        row["metadata"] = el.get("metadata")
    elif t == "text":
        row["html"] = el.get("text")
        if el.get("metadata"):
            row["metadata"] = el["metadata"]
    else:
        row.update({k: el[k] for k in ("url", "embed-url", "file-name", "embed-js", "data", "metadata")
                    if k in el})
    return row


# --- payload building --------------------------------------------------
_TAG_RE = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>")
_ENTITY_RE = re.compile(r"&(?:[a-zA-Z][a-zA-Z0-9]*|#\d+|#[xX][0-9a-fA-F]+);")
_BLOCK_RE = re.compile(r"<\s*(p|div|ul|ol|h\d|blockquote|table|pre|figure|hr)\b", re.I)


def has_html(text):
    """True if the text contains any HTML tag (block or inline) or character entity."""
    return bool(_TAG_RE.search(text) or _ENTITY_RE.search(text))


def body_to_html(body):
    """HTML is kept as given (inline-only HTML is wrapped in <p> per blank-line paragraph);
    plain text (blank-line separated) becomes escaped <p> paragraphs."""
    if body is None or not body.strip():
        raise CmsError("body is empty")
    if _BLOCK_RE.search(body):
        return body
    paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if has_html(body):
        return "".join(f"<p>{p.replace(chr(10), '<br>')}</p>" for p in paras)
    return "".join(f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>" for p in paras)


def read_text_arg(value):
    """`@path` reads the text from a file."""
    if value and value.startswith("@"):
        try:
            with open(value[1:], encoding="utf-8") as f:
                return f.read()
        except OSError as e:
            raise CmsError(f"cannot read {value[1:]}: {e}") from e
    return value


def text_element(html_text, card_id):
    eid = tmp_id("new-story-element")
    return eid, {"id": eid, "client-id": tmp_id("client-story-element"), "type": "text",
                 "subtype": None, "text": html_text, "metadata": {}, "card-id": card_id}


def build_create_payload(headline, body_html=None, template="text", author=None,
                         sections=None, extra=None):
    """Create payload per doc 'Story create -> publish'. `extra` (from --from) is a partial
    story object whose keys override the defaults; if it brings its own tree/cards/story-elements
    those are used as-is and body_html must not also be given."""
    extra = dict(extra or {})
    own_body = any(k in extra for k in ("tree", "cards", "story-elements"))
    if own_body and body_html is not None:
        raise CmsError("give the body either via --body or inside --from (tree/cards/story-elements), not both")
    headline = headline or extra.get("headline")     # command-line headline wins over --from
    if not headline:
        raise CmsError("headline is required (--headline or in --from)")
    payload = {
        "story-content-id": "new", "story-template": template, "headline": headline,
        "subheadline": "", "push-notification-targets": [], "metadata": {}, "seo": {},
        "alternative": {}, "tags": [], "entities": {}, "private-fields": {"editor-notes": ""},
    }
    if not own_body:
        if body_html is None:
            raise CmsError("a body is required (--body or --from with cards)")
        card = tmp_id("new-card")
        eid, el = text_element(body_to_html(body_html), card)
        payload.update({
            "tree": [{"content-id": card, "client-id": tmp_id("client-card"), "content-type": "card"}],
            "cards": {card: {"id": card, "content-id": card, "client-id": tmp_id("client-card"),
                             "content-type": "card", "tree": [eid],
                             "metadata": {"social-share": {}, "attributes": {}}}},
            "story-elements": {eid: el}, "updated-cards": [card]})
    payload.update(extra)
    payload["headline"] = headline
    if "updated-cards" not in payload:
        payload["updated-cards"] = list((payload.get("cards") or {}).keys())
    payload["story-content-id"] = "new"
    if sections:
        payload["sections"] = sections
    if author and "authors" not in payload:
        payload.update({"authors": [{"id": author["id"], "name": author["name"]}],
                        "author-id": author["id"], "author-name": author["name"]})
    return payload


def my_author(cms):
    a = cms.get("/api/v1/authors/me")
    if not isinstance(a, dict) or "id" not in a or "name" not in a:
        raise CmsError("/api/v1/authors/me returned no author profile")
    return a


# --- sections / tags ----------------------------------------------------
def flatten_sections(tree, include_deleted=False):
    out = []

    def walk(nodes):
        for n in nodes:
            if include_deleted or not n.get("deleted-at"):
                out.append({"id": n["id"], "name": n.get("name"), "slug": n.get("slug"),
                            "parent-id": n.get("parent-id")})
            walk(n.get("children") or [])
    walk(tree)
    return out


def find_section(cms, slug_or_id):
    tree = cms.get("/api/section?include-deleted=true&format=tree")
    flat = flatten_sections(tree)
    key = str(slug_or_id)
    hits = [s for s in flat if s["slug"] == key or str(s["id"]) == key]
    if not hits:
        raise CmsError(f"no section with slug or id {key!r}")
    if len(hits) > 1:
        raise CmsError(f"section {key!r} is ambiguous: {[(h['id'], h['slug']) for h in hits]}")
    h = hits[0]
    return {"id": h["id"], "name": h["name"], "slug": h["slug"]}


def resolve_ids(cms, kind, value):
    """Comma-separated ids or names -> comma-separated id string (workspace filter format)."""
    ids = []
    for part in str(value).split(","):
        part = part.strip()
        if not part:
            continue
        if part.isdigit():
            ids.append(part)
        elif kind == "section":
            ids.append(str(find_section(cms, part)["id"]))
        elif kind == "tag":
            r = cms.get("/api/tag", params={"q": part, "limit": 20})
            m = [t for t in r.get("tags", []) if part.lower() in (t.get("name", "").lower(), t.get("slug", "").lower())]
            if len(m) != 1:
                raise CmsError(f"tag {part!r} matched {len(m)} tags exactly; use the numeric id")
            ids.append(str(m[0]["id"]))
        else:
            raise CmsError(f"{kind} must be a numeric id (got {part!r})")
    if not ids:
        raise CmsError(f"empty {kind} filter")
    return ",".join(ids)


# --- workspace -----------------------------------------------------------
def workspace_body(q=None, status="all", section_id=None, tag_id=None, author_id=None,
                   template=None, own_only=False, limit=20, offset=0):
    if status not in STATUSES:
        raise CmsError(f"status must be one of {', '.join(STATUSES)}")
    body = {"fields": WS_FIELDS, "aggregation": "dashboard", "search-type": "latest",
            "sort": "updated-at", "post-filter-status": status,
            "decay-field": "updated-at", "scale": "5000d", "decay": 0.5, "decay-offset": "0d",
            "limit": limit, "offset": offset, "highlighter": "workspace",
            "sources": [{"name": "publisher" if own_only else "all", "categories": []}]}
    if q:
        body["q"] = q
    if section_id:
        body["section-id"] = str(section_id)   # comma-separated strings, never arrays
    if tag_id:
        body["tag-id"] = str(tag_id)
    if author_id:
        body["author-id"] = str(author_id)
    if template:
        body["type"] = template                # the template filter key is "type"
    return body


def workspace(cms, **kw):
    r = cms.post("/api/workspace", json=workspace_body(**kw), write=False)
    if not isinstance(r, dict) or not isinstance(r.get("stories"), list):
        raise CmsError("workspace response has no 'stories' list")
    return r


def workspace_filtered(cms, q=None, status="all", section=None, tag=None, author=None,
                       template=None, limit=20, offset=0):
    return workspace(cms, q=q, status=status,
                     section_id=resolve_ids(cms, "section", section) if section else None,
                     tag_id=resolve_ids(cms, "tag", tag) if tag else None,
                     author_id=resolve_ids(cms, "author", author) if author else None,
                     template=template, limit=limit, offset=offset)


# --- writing -------------------------------------------------------------
def save_story(cms, story):
    """POST the full story object as the next version (status becomes draft)."""
    sid = story["id"]
    r = cms.post(f"/api/story/{sid}/story-version{FMT}", json=story)
    if not isinstance(r, dict) or "story" not in r:
        raise CmsError(f"save of {sid} returned no story")
    return r["story"]


def transitions(doc):
    return [t["action"] for t in doc.get("workflow-transitions") or []]


def transition(cms, story_id, action, publish_at=None):
    """Run one workflow action using the latest story-version-id; refuses actions the
    server is not offering."""
    doc = get_story_doc(cms, story_id)
    offered = transitions(doc)
    if action not in offered:
        raise CmsError(f"action {action!r} not offered for {story_id} "
                       f"(status {doc['story'].get('status')}); offered: {offered}")
    body = {"story-version-id": doc["story"]["story-version-id"], "action": action}
    if publish_at is not None:
        body["publish-at"] = publish_at
    r = cms.post(f"/api/story/{story_id}/status{FMT}", json=body)
    if not isinstance(r, dict) or "current-status" not in r:
        raise CmsError(f"status call for {story_id} returned no current-status")
    return r["current-status"]


def publish(cms, story_id, max_steps=6):
    """draft -> submit -> approve -> publish, re-reading the story before every step.
    Stories that were live before use story-correction-publish (offered once approved).
    Returns {"id","status","steps":[actions]}; raises if the server offers no forward action."""
    steps = []
    for _ in range(max_steps):
        doc = get_story_doc(cms, story_id)
        st = doc["story"].get("status")
        if st == "published":
            return {"id": story_id, "status": "published", "steps": steps}
        offered = transitions(doc)
        action = next((a for a in FORWARD if a in offered), None)
        if action is None:
            raise CmsError(f"no forward transition from status {st!r} for {story_id}; offered: {offered}")
        transition(cms, story_id, action)
        steps.append(action)
    doc = get_story_doc(cms, story_id)
    if doc["story"].get("status") != "published":
        raise CmsError(f"{story_id} not published after {max_steps} steps {steps}; "
                       f"status {doc['story'].get('status')!r}")
    return {"id": story_id, "status": "published", "steps": steps}


def activity_log(cms, story_id, page=50):
    events, offset = [], 0
    while True:
        d = cms.get(f"/api/story/{story_id}/activity-log", params={"limit": page, "offset": offset})
        if not isinstance(d, dict) or "events" not in d:
            raise CmsError(f"activity-log of {story_id} has no 'events'")
        events += d["events"]
        offset += page
        if not d["events"] or offset >= (d.get("page") or {}).get("total", 0):
            return events


def parse_json_arg(text, what):
    try:
        return json.loads(text)
    except ValueError as e:
        raise CmsError(f"{what} is not valid JSON: {e}") from e
