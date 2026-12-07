"""Story element payload builders and card/element lookups for `qt story element ...`.

Shapes follow quintype-cms-api.md ("Full article: all fields and elements": Story element
catalog, toolbar table, "Elements the toolbar does not show", "Adding an Also Read block").
Every failure raises CmsError; nothing is defaulted silently.
"""
import base64
import copy
import csv
import html
import io
import json
import os
import re
import time
from types import SimpleNamespace

from . import story_ops as ops
from .client import CmsError
from .commands import media

CDN = media.CDN

# kind -> (type, subtype); gallery kinds are composites whose metadata.type differs
KINDS = {
    "text": ("text", None), "title": ("title", None), "summary": ("text", "summary"),
    "jsembed": ("jsembed", None), "image": ("image", None), "also-read": ("text", "also-read"),
    "quote": ("text", "quote"), "blockquote": ("text", "blockquote"), "blurb": ("text", "blurb"),
    "bigfact": ("text", "bigfact"), "question": ("text", "question"), "answer": ("text", "answer"),
    "q-and-a": ("text", "q-and-a"), "cta": ("text", "cta"), "attachment": ("file", "attachment"),
    "table": ("data", "table"), "image-gallery": ("composite", "image-gallery"),
    "slideshow": ("composite", "image-gallery"), "lead": ("text", "lead"),
    "kicker": ("text", "kicker"), "faq": ("text", "faq"), "embed-story": ("text", "embed-story"),
    "youtube": ("youtube-video", None), "raw": (None, None),
}
# Every kind option (argparse dest names); an option given for a kind it does not apply to is an error.
KIND_OPTS = ("text", "code", "content", "attribution", "question", "answer", "cta_title", "cta_url",
             "target", "image_key", "url", "file", "caption", "alt", "csv", "images",
             "attachment_json", "faq", "json_file")
_T = ("text",)
APPLIES = {
    "text": _T, "title": _T, "summary": _T, "question": _T, "answer": _T, "lead": _T, "kicker": _T,
    "jsembed": ("code",),
    "image": ("image_key", "url", "file", "caption", "alt", "attribution"),
    "also-read": ("target",), "embed-story": ("target",),
    "quote": ("content", "attribution"), "blockquote": ("content", "attribution"),
    "bigfact": ("content", "attribution"), "blurb": ("content",),
    "q-and-a": ("question", "answer"), "cta": ("cta_title", "cta_url"),
    "attachment": ("attachment_json",), "table": ("csv",),
    "image-gallery": ("images", "caption", "alt", "attribution"),
    "slideshow": ("images", "caption", "alt", "attribution"),
    "faq": ("faq",), "youtube": ("url",), "raw": ("json_file",),
}
SIMPLE_TEXT = ("text", "summary", "question", "answer", "lead", "kicker", "title")


# --- reading the story structure -----------------------------------------
def card_ids(story):
    return [n["content-id"] for n in story.get("tree") or []]


def get_card(story, card_no):
    """1-based card number -> (card_id, card)."""
    ids = card_ids(story)
    if not isinstance(card_no, int) or not 1 <= card_no <= len(ids):
        raise CmsError(f"--card {card_no} out of range: story has {len(ids)} cards")
    cid = ids[card_no - 1]
    card = (story.get("cards") or {}).get(cid)
    if card is None:
        raise CmsError(f"card {cid} is in the story tree but not in cards")
    return cid, card


def card_version_id(card):
    v = card.get("content-version-id")
    if not v:
        raise CmsError(f"card {card.get('id')} has no content-version-id; re-run `qt story get` to check")
    return v


def kind_of(el):
    t, st = el.get("type"), el.get("subtype")
    if t == "composite" and st == "image-gallery":
        return "slideshow" if (el.get("metadata") or {}).get("type") == "slideshow" else "image-gallery"
    for k, v in KINDS.items():
        if k not in ("slideshow", "raw") and v == (t, st or None):
            return k
    return "raw"


def preview(el):
    t = el.get("type")
    if t == "image":
        txt = (el.get("image") or {}).get("caption") or (el.get("image") or {}).get("url") or ""
    elif t == "jsembed":
        txt = _b64_decode(el.get("embed-js"))
    elif t == "composite":
        txt = f"{len(el.get('tree') or [])} children"
    elif t == "data":
        txt = ((el.get("data") or {}).get("content") or "")
    elif t == "file":
        txt = el.get("file-name") or el.get("url") or ""
    elif t == "youtube-video":
        txt = el.get("url") or ""
    else:
        md = el.get("metadata") or {}
        txt = el.get("text") or md.get("linked-story-id") or md.get("content") or ""
    txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(txt))).strip()
    return txt[:70] + ("..." if len(txt) > 70 else "")


def list_elements(story):
    els = story.get("story-elements") or {}
    out = []
    for ci, cid in enumerate(card_ids(story), 1):
        card = (story.get("cards") or {}).get(cid)
        if card is None:
            raise CmsError(f"card {cid} is in the story tree but not in cards")
        rows = []
        for ei, eid in enumerate(card.get("tree") or [], 1):
            if eid not in els:
                raise CmsError(f"element {eid} in card {cid} tree but not in story-elements")
            e = els[eid]
            rows.append({"index": ei, "id": eid, "type": e.get("type"), "subtype": e.get("subtype"),
                         "kind": kind_of(e), "preview": preview(e)})
        out.append({"card": ci, "card-id": cid, "elements": rows})
    return out


def locate(story, ref, card_no=1):
    """Element ref (id, or 1-based index within --card) -> (card_id, card, position0, element_id)."""
    els = story.get("story-elements") or {}
    ref = str(ref)
    for cid in card_ids(story):
        card = story["cards"][cid]
        if ref in (card.get("tree") or []):
            return cid, card, card["tree"].index(ref), ref
    if ref in els:
        raise CmsError(f"element {ref} is not a top-level element of any card (composite child?)")
    if not ref.isdigit():
        raise CmsError(f"no element with id {ref!r}")
    cid, card = get_card(story, card_no)
    tree = card.get("tree") or []
    i = int(ref)
    if not 1 <= i <= len(tree):
        raise CmsError(f"element index {i} out of range: card {card_no} has {len(tree)} top-level elements")
    return cid, card, i - 1, tree[i - 1]


def insert_position(tree, position):
    """1-based position among top-level elements, default end -> 0-based insert index."""
    if position is None:
        return len(tree)
    if not 1 <= position <= len(tree) + 1:
        raise CmsError(f"--position {position} out of range: 1..{len(tree) + 1}")
    return position - 1


# --- helpers -----------------------------------------------------------------
def _b64_decode(s):
    try:
        return base64.b64decode(s or "").decode("utf-8", "replace")
    except ValueError:
        return ""


def _need(a, *names, kind):
    missing = [n for n in names if getattr(a, n, None) in (None, "")]
    if missing:
        raise CmsError(f"{kind}: missing required option(s) " + ", ".join("--" + m.replace("_", "-") for m in missing))


def _arg(a, name):
    v = getattr(a, name, None)
    return ops.read_text_arg(v) if isinstance(v, str) else v


def _h(s):
    """HTML (any tag or entity) as given; plain text is escaped."""
    return s if ops.has_html(s) else html.escape(s, quote=False)


def new_id():
    return ops.tmp_id("new-story-element")


def base_element(kind, card_id, cv_id, eid=None):
    t, st = KINDS[kind]
    eid = eid or new_id()
    return {"id": eid, "client-id": ops.tmp_id("client-story-element"), "type": t, "subtype": st,
            "metadata": {}, "card-id": card_id, "card-version-id": cv_id}


def _image_from_ref(a):
    key, url = getattr(a, "image_key", None), getattr(a, "url", None)
    if key and url:
        raise CmsError("give --image-key or --url, not both")
    if url and not key:
        if not url.startswith(CDN):
            raise CmsError(f"--url must start with {CDN} (or pass --image-key)")
        key = url[len(CDN):]
    if key:
        return {"key": key, "url": CDN + key, "metadata": {}}, {}
    return None, {}


def _upload_files(cms, paths, caption):
    infos = [media.prepare(p, caption) for p in paths]
    res = media.upload(cms, SimpleNamespace(files=list(paths), caption=caption))
    out = []
    for info, r in zip(infos, res):
        if not r.get("url", "").startswith(CDN):
            raise CmsError(f"upload of {info['path'].name} returned no CDN url")
        key = r["url"][len(CDN):]
        out.append(({"key": key, "url": r["url"],
                     "metadata": {"mime-type": info["mime"], "file-size": len(info["data"]),
                                  "width": info["width"], "height": info["height"]}},
                    {"file-size": len(info["data"]), "mime-type": info["mime"]}))
    return out


def check_options(kind, a):
    """Hard failure for an option that does not apply to this kind (never silently ignored)."""
    ok = APPLIES[kind]
    for n in KIND_OPTS:
        v = getattr(a, n, None)
        if v not in (None, []) and n not in ok:
            flag = "--json" if n == "json_file" else "--" + n.replace("_", "-")
            raise CmsError(f"option {flag} does not apply to a {kind} element")


def image_object(cms, a, existing=None):
    """-> (image dict, element metadata). Existing image fields are kept unless overridden."""
    ref, emeta = _image_from_ref(a)
    local = getattr(a, "file", None)
    if local and ref:
        raise CmsError("give --file or --image-key/--url, not both")
    if local:
        cap = getattr(a, "caption", None) or ((existing or {}).get("image") or {}).get("caption")
        if not cap:
            raise CmsError("image: --caption is required when uploading a --file")
        (ref, emeta), = _upload_files(cms, [local], cap)
    if ref is None:
        if existing is None:
            raise CmsError("image: give --image-key, --url or --file")
        img = dict(existing.get("image") or {})
        emeta = dict(existing.get("metadata") or {})
    else:
        img = dict((existing or {}).get("image") or {}) if existing else {
            "caption": "", "alt-text": None, "attribution": "", "hyperlink": None}
        img.update(key=ref["key"], url=ref["url"], metadata=ref["metadata"])
        if existing is None and not getattr(a, "caption", None):
            raise CmsError("image: --caption is required")
    for opt, field in (("caption", "caption"), ("alt", "alt-text"), ("attribution", "attribution")):
        v = getattr(a, opt, None)
        if v is not None:
            img[field] = v
    return img, emeta


def youtube_embed(url):
    m = re.match(r"https?://(?:www\.|m\.)?(?:youtube\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/)|youtu\.be/)([\w-]{6,})", url or "")
    if not m:
        raise CmsError(f"youtube: cannot find a video id in {url!r}")
    return f"https://www.youtube.com/embed/{m.group(1)}"


def _csv_text(path):
    try:
        with open(path, encoding="utf-8", newline="") as f:
            raw = f.read()
    except OSError as e:
        raise CmsError(f"cannot read --csv {path}: {e}") from e
    rows = list(csv.reader(io.StringIO(raw)))
    if not rows or not any(any(c.strip() for c in r) for r in rows):
        raise CmsError(f"--csv {path} has no rows")
    return raw


def _json_file(path, what):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        raise CmsError(f"cannot read {what} {path}: {e}") from e
    if not isinstance(d, dict):
        raise CmsError(f"{what} must contain a JSON object")
    return d


def prefill(el):
    """Option values recovered from an existing element, so `update` can change one field."""
    k, md = kind_of(el), el.get("metadata") or {}
    d = {}
    if k in SIMPLE_TEXT:
        d["text"] = el.get("text")
    elif k in ("quote", "blockquote", "bigfact"):
        d.update(content=md.get("content"), attribution=md.get("attribution"))
    elif k == "blurb":
        d["content"] = md.get("content")
    elif k == "q-and-a":
        d.update(question=md.get("question"), answer=md.get("answer"))
    elif k == "cta":
        d.update(cta_title=md.get("cta-title"), cta_url=md.get("cta-url"))
    elif k in ("also-read", "embed-story"):
        d["target"] = md.get("linked-story-id")
    elif k == "jsembed":
        d["code"] = _b64_decode(el.get("embed-js"))
    elif k == "table":
        d["csv_text"] = (el.get("data") or {}).get("content")
    elif k == "youtube":
        d["url"] = el.get("url")
    return {n: v for n, v in d.items() if v is not None}


def linked_story(cms, target):
    doc = ops.get_story_doc(cms, target)       # hard failure if the target does not exist
    s = doc["story"]
    cid = s.get("story-content-id")
    if not cid or not s.get("headline"):
        raise CmsError(f"target story {target} has no story-content-id/headline")
    return cid, s["headline"], s.get("slug")


# --- the builder --------------------------------------------------------------
def build_element(cms, kind, a, card_id, cv_id, existing=None):
    """-> (element, children). `a` is an argparse-like namespace of the kind options.
    With `existing`, unspecified options come from the existing element and its id is kept."""
    if kind not in KINDS:
        raise CmsError(f"unknown kind {kind!r}; kinds: {', '.join(KINDS)}")
    check_options(kind, a)
    a = SimpleNamespace(**vars(a))
    if existing is not None:
        for n, v in prefill(existing).items():
            if getattr(a, n, None) is None:
                setattr(a, n, v)
    el = base_element(kind, card_id, cv_id, existing["id"] if existing else None)
    if existing:
        for k in ("family-id", "client-id", "member-id", "uploaded-at"):
            if k in existing:
                el[k] = existing[k]
    if kind == "raw":
        return _raw(a, el, card_id, cv_id), []
    el, children = _build_kind(cms, kind, a, el, card_id, cv_id, existing)
    if existing is not None:
        # start from the existing element: only what the options set changes; fields we do
        # not model (table has-header, text metadata, ...) survive
        merged = copy.deepcopy(existing)
        for k, v in el.items():
            merged[k] = {**(existing.get("metadata") or {}), **v} if k == "metadata" else v
        el = merged
    return el, children


def _build_kind(cms, kind, a, el, card_id, cv_id, existing):
    children = []
    if kind in SIMPLE_TEXT:
        _need(a, "text", kind=kind)
        txt = _arg(a, "text")
        el["text"] = txt if kind in ("summary", "title") else ops.body_to_html(txt)
    elif kind == "jsembed":
        _need(a, "code", kind=kind)
        el["embed-js"] = base64.b64encode(_arg(a, "code").encode("utf-8")).decode("ascii")
    elif kind == "image":
        el["image"], emeta = image_object(cms, a, existing)
        el["metadata"] = emeta
    elif kind in ("also-read", "embed-story"):
        _need(a, "target", kind=kind)
        cid, headline, slug = linked_story(cms, a.target)
        el["metadata"] = {"linked-story-id": cid}
        # empty text saves as a draft but fails publish validation (422 presence), so fill both kinds
        el["text"] = headline
        el["metadata"]["linked-story"] = {"id": cid, "headline": headline, "slug": slug}
    elif kind in ("quote", "blockquote"):
        _need(a, "content", kind=kind)
        c, at = _arg(a, "content"), _arg(a, "attribution") or ""
        el["metadata"] = {"content": c, "attribution": at}
        el["text"] = (f'<div><blockquote>{_h(c)}</blockquote>'
                      f'<span class="attribution">{_h(at)}</span></div>')
    elif kind == "blurb":
        _need(a, "content", kind=kind)
        c = _arg(a, "content")
        el["metadata"] = {"content": c}
        el["text"] = f"<blockquote>{_h(c)}</blockquote>"
    elif kind == "bigfact":
        _need(a, "content", kind=kind)
        c, d = _arg(a, "content"), _arg(a, "attribution") or ""
        el["metadata"] = {"content": c, "attribution": d}
        el["text"] = (f'<div><div class="bigfact-title">{_h(c)}</div>'
                      f'<div class="bigfact-description">{_h(d)}</div></div>')
    elif kind == "q-and-a":
        _need(a, "question", "answer", kind=kind)
        q, an = _arg(a, "question"), _arg(a, "answer")
        el["metadata"] = {"question": q, "answer": an}
        el["text"] = f'<div><div class="question">{_h(q)}</div><div class="answer">{_h(an)}</div></div>'
    elif kind == "cta":
        _need(a, "cta_title", "cta_url", kind=kind)
        el["metadata"] = {"cta-title": a.cta_title, "cta-url": a.cta_url}
        el["text"] = (f'<a class="cta-anchor" href="{html.escape(a.cta_url, quote=True)}" target="" rel="">'
                      f'<span class="cta-text">{_h(a.cta_title)}</span></a>')
    elif kind == "attachment":
        if not getattr(a, "attachment_json", None):
            raise CmsError("attachment: --attachment-json FILE (an existing file object) is required")
        f = _json_file(a.attachment_json, "--attachment-json")
        miss = [k for k in ("file-name", "url", "s3-key", "content-type") if not f.get(k)]
        if miss or not isinstance((f.get("metadata") or {}).get("file-size"), int):
            raise CmsError(f"attachment file object needs {miss + ['metadata.file-size']}")
        el.update({k: f[k] for k in ("file-name", "url", "s3-key", "content-type")})
        el["metadata"] = {"file-size": f["metadata"]["file-size"]}
    elif kind == "table":
        if getattr(a, "csv", None):
            raw, name = _csv_text(a.csv), os.path.basename(a.csv)
        elif getattr(a, "csv_text", None):
            raw, name = a.csv_text, (existing.get("metadata") or {}).get("file-name", "table.csv")
        else:
            raise CmsError("table: --csv FILE is required")
        el["data"] = {"content": raw, "content-type": "csv"}
        el["metadata"] = {"file-name": name, "file-size": len(raw.encode("utf-8"))}
    elif kind in ("image-gallery", "slideshow"):
        imgs = getattr(a, "images", None)
        if not imgs:
            raise CmsError(f"{kind}: --images is required (local files or {CDN}... urls)")
        el["metadata"] = {"type": "slideshow" if kind == "slideshow" else "gallery"}
        children = _gallery_children(cms, a, imgs, el["id"], card_id, cv_id)
        el["tree"] = [c["id"] for c in children]
    elif kind == "faq":
        items = getattr(a, "faq", None)
        if not items:
            raise CmsError("faq: give at least one --faq 'QUESTION::ANSWER'")
        faqs = []
        for i, it in enumerate(items):
            if "::" not in it:
                raise CmsError(f"--faq expects QUESTION::ANSWER, got {it!r}")
            q, an = it.split("::", 1)
            if not q.strip() or not an.strip():
                raise CmsError(f"--faq {it!r}: question and answer must not be empty")
            faqs.append({"id": int(time.time() * 1000) + i, "question": ops.body_to_html(q),
                         "answer": ops.body_to_html(an)})
        el["text"], el["metadata"] = "", {"faqs": faqs}
    elif kind == "youtube":
        _need(a, "url", kind=kind)
        el["url"], el["embed-url"] = a.url, youtube_embed(a.url)
    return el, children


def _gallery_children(cms, a, imgs, gid, card_id, cv_id):
    if not getattr(a, "caption", None):
        raise CmsError("gallery: --caption is required (applied to every image)")
    files = [i for i in imgs if not re.match(r"https?://", i)]
    uploaded = iter(_upload_files(cms, files, a.caption) if files else [])
    out = []
    for i in imgs:
        if re.match(r"https?://", i):
            ref, _ = _image_from_ref(SimpleNamespace(image_key=None, url=i))
            img, emeta = {**ref, "caption": a.caption, "alt-text": None, "attribution": "",
                          "hyperlink": None}, {}
        else:
            ref, emeta = next(uploaded)
            img = {**ref, "caption": a.caption, "alt-text": None, "attribution": "", "hyperlink": None}
        if getattr(a, "alt", None) is not None:
            img["alt-text"] = a.alt
        if getattr(a, "attribution", None) is not None:
            img["attribution"] = a.attribution
        c = base_element("image", card_id, cv_id)
        c.update({"image": img, "metadata": emeta, "composite-element-id": gid})
        out.append(c)
    return out


def _raw(a, el, card_id, cv_id):
    if not getattr(a, "json_file", None):
        raise CmsError("raw: --json FILE (a complete element) is required")
    d = _json_file(a.json_file, "--json")
    if not d.get("type"):
        raise CmsError("raw element needs a 'type'")
    if d.get("type") == "composite" or d.get("tree"):
        raise CmsError("raw: composite elements need children in story-elements; use image-gallery/slideshow")
    d.setdefault("subtype", None)
    d.setdefault("metadata", {})
    d["id"] = el["id"]
    d.setdefault("client-id", el["client-id"])
    d["card-id"], d["card-version-id"] = card_id, cv_id
    return d
