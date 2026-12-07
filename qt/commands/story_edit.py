"""qt story elements | element add|update|remove|move | hero | tags | authors | seo | sections.

Every command GETs the story immediately before writing, changes it in memory and saves a NEW
DRAFT VERSION through ops.save_story. Nothing is published unless --publish is given.

These commands live under the existing `story` group: stories.register() builds the `story`
subparser and calls register_into() below (two modules cannot both add the `story` parser).
"""
import copy

from .. import elements as el
from .. import story_ops as ops
from ..client import CmsError
from . import media

KIND_OPTS = el.KIND_OPTS


def register(sub):
    """Loaded by qt.cli like every command module; the commands attach under `story` via
    register_into(), called from stories.register(), so there is nothing to add here."""


def _save(cms, story_id, mutate, publish, finish=None):
    """GET, mutate a deep copy (returns a dict of extra output), save a draft version."""
    doc = ops.get_story_doc(cms, story_id)           # GET immediately before writing
    story = copy.deepcopy(doc["story"])
    story["updated-cards"] = []
    info = mutate(story) or {}
    saved = ops.save_story(cms, story)
    out = {"id": story_id, "version": saved.get("version"), "status": saved.get("status"),
           "previous-status": doc["story"].get("status")}
    out.update(info)
    if finish:
        finish(out)            # after the save, before any publish
    if publish:
        out["publish"] = ops.publish(cms, story_id)
        out["status"] = out["publish"]["status"]
    else:
        out["note"] = (f"saved as a new draft version; the live version is unchanged until published. "
                       f"Re-read with `qt story get {story_id} --body`")
    return out


def _any_opt(a):
    return any(getattr(a, n, None) not in (None, []) for n in KIND_OPTS)


# --- elements ----------------------------------------------------------------
def story_elements(cms, a):
    story = ops.get_story_doc(cms, a.id)["story"]
    return {"id": a.id, "status": story.get("status"), "cards": el.list_elements(story)}


def element_add(cms, a):
    if a.kind not in el.KINDS:
        raise CmsError(f"unknown kind {a.kind!r}; kinds: {', '.join(el.KINDS)}")

    def mutate(story):
        cid, card = el.get_card(story, a.card)
        tree = card.setdefault("tree", [])
        at = el.insert_position(tree, a.position)
        cv = el.card_version_id(card)
        e, kids = el.build_element(cms, a.kind, a, cid, cv)
        els = story.setdefault("story-elements", {})
        els[e["id"]] = e
        for k in kids:
            els[k["id"]] = k
        tree.insert(at, e["id"])
        story["updated-cards"] = [cid]
        return {"card": a.card, "position": at + 1, "element": _summary(e)}

    def finish(out):
        # the server replaces the placeholder id on save: report the saved element's real id
        story = ops.get_story_doc(cms, a.id)["story"]
        _, card = el.get_card(story, a.card)
        tree, pos = card.get("tree") or [], out["position"]
        want = out["element"]
        got = story.get("story-elements", {}).get(tree[pos - 1]) if pos <= len(tree) else None
        if got is None or (got.get("type"), got.get("subtype")) != (want["type"], want["subtype"]):
            raise CmsError(f"saved, but could not find the new element at card {a.card} "
                           f"position {pos}; run `qt story elements {a.id}`")
        out["element"]["id"] = got["id"]
    return _save(cms, a.id, mutate, a.publish, finish)


def element_update(cms, a):
    if not _any_opt(a):
        raise CmsError("nothing to change: give at least one kind option")

    def mutate(story):
        cid, card, pos, eid = el.locate(story, a.ref, a.card)
        els = story["story-elements"]
        old = els[eid]
        kind = el.kind_of(old)
        new, kids = el.build_element(cms, kind, a, cid, el.card_version_id(card), existing=old)
        scaffold = ("card-version-id", "card-id", "client-id")
        strip = lambda e: {k: v for k, v in e.items() if k not in scaffold}
        if strip(new) == strip(old):
            raise CmsError("no change: the options match the element's current values")
        for k in old.get("tree") or []:       # a replaced gallery drops its old children
            els.pop(k, None)
        els[eid] = new
        for k in kids:
            els[k["id"]] = k
        story["updated-cards"] = [cid]
        return {"card": el.card_ids(story).index(cid) + 1, "position": pos + 1, "element": _summary(new)}
    return _save(cms, a.id, mutate, a.publish)


def element_remove(cms, a):
    def mutate(story):
        cid, card, pos, eid = el.locate(story, a.ref, a.card)
        els = story["story-elements"]
        gone = els.pop(eid)
        for k in gone.get("tree") or []:
            els.pop(k, None)
        card["tree"].pop(pos)
        story["updated-cards"] = [cid]
        return {"removed": _summary(gone), "position": pos + 1}
    return _save(cms, a.id, mutate, a.publish)


def element_move(cms, a):
    def mutate(story):
        cid, card, pos, eid = el.locate(story, a.ref, a.card)
        n = len(card["tree"])
        if not 1 <= a.to <= n:
            raise CmsError(f"--to {a.to} out of range: 1..{n}")
        card["tree"].insert(a.to - 1, card["tree"].pop(pos))
        story["updated-cards"] = [cid]
        return {"element": eid, "from": pos + 1, "to": a.to}
    return _save(cms, a.id, mutate, a.publish)


def _summary(e):
    return {"id": e["id"], "type": e.get("type"), "subtype": e.get("subtype")}


# --- story-level setters -------------------------------------------------------
def story_hero(cms, a):
    def mutate(story):
        old = story.get("hero-image")
        if a.file and a.key:
            raise CmsError("give --file or --key, not both")
        if a.file:
            if not a.caption:
                raise CmsError("hero: --caption is required when uploading a --file")
            (ref, _), = el._upload_files(cms, [a.file], a.caption)
        elif a.key:
            ref = {"key": a.key, "url": el.CDN + a.key, "metadata": None}   # metadata: keep the old
        elif old and (a.caption or a.alt is not None or a.attribution is not None):
            ref = None
        else:
            raise CmsError("hero: give --file or --key (or a story with a hero image and caption/alt/attribution)")
        if ref is not None:
            # start from the existing hero so caption/alt/attribution/metadata survive a new key
            hero = dict(old) if old else {"temp-key": None, "caption": None, "alt-text": None,
                                          "attribution": None, "hyperlink": None, "metadata": {}}
            hero.update(key=ref["key"], url=ref["url"])
            if ref["metadata"] is not None:
                hero["metadata"] = ref["metadata"]
        else:
            hero = dict(old)
        if a.caption:
            hero["caption"] = media.caption_html(a.caption)
        if a.alt is not None:
            hero["alt-text"] = a.alt
        if a.attribution is not None:
            hero["attribution"] = a.attribution
        story["hero-image"] = hero
        return {"hero-image": {"key": hero["key"], "url": hero["url"]}}
    return _save(cms, a.id, mutate, a.publish)


def _resolve_tag(cms, name, create=False):
    r = cms.get("/api/tag", params={"q": name, "limit": 20})
    hits = [t for t in (r or {}).get("tags", [])
            if name.casefold() in (str(t.get("name", "")).casefold(), str(t.get("slug", "")).casefold())]
    if len(hits) > 1:
        raise CmsError(f"tag {name!r} matches {len(hits)} existing tags; ids {[t['id'] for t in hits]}")
    if hits:
        return {"id": hits[0]["id"], "name": hits[0]["name"]}
    if not create:
        raise CmsError(f"tag {name!r} does not exist; pass --create-tag to create it")
    return {"name": name}


def _same_tag(t, ref):
    return str(t.get("id")) == ref or str(t.get("name", "")).casefold() == ref.casefold()


def story_tags(cms, a):
    if a.set is not None and (a.add or a.remove):
        raise CmsError("--set cannot be combined with --add/--remove")
    if a.set is None and not a.add and not a.remove:
        raise CmsError("nothing to change: give --add, --remove or --set")

    def mutate(story):
        tags = list(story.get("tags") or [])
        if a.set is not None:
            tags = [_resolve_tag(cms, n, getattr(a, "create_tag", False)) for n in a.set]
        for ref in a.remove or []:
            keep = [t for t in tags if not _same_tag(t, ref)]
            if len(keep) == len(tags):
                raise CmsError(f"tag {ref!r} is not on the story")
            tags = keep
        for n in a.add or []:
            if any(_same_tag(t, n) for t in tags):
                continue
            tags.append(_resolve_tag(cms, n, getattr(a, "create_tag", False)))
        story["tags"] = tags
        return {"tags": [{k: t[k] for k in ("id", "name") if k in t} for t in tags]}
    return _save(cms, a.id, mutate, a.publish)


def _author_lookup(cms, ref, known):
    aid, _, name = ref.partition(":")
    if not aid.isdigit():
        raise CmsError(f"author must be ID or ID:NAME, got {ref!r}")
    aid = int(aid)
    if name:
        return {"id": aid, "name": name}
    if aid in known:
        return known[aid]
    offset = 0
    while True:
        page = cms.get("/api/author", params={"limit": 200, "offset": offset, "fields": "id,name"})
        if not isinstance(page, list):
            raise CmsError("/api/author returned an unexpected body")
        for au in page:
            if au.get("id") == aid:
                return {"id": aid, "name": au["name"]}
        if not page:
            raise CmsError(f"no author with id {aid} (or pass ID:NAME)")
        offset += len(page)


def story_authors(cms, a):
    if a.set is not None and (a.add or a.remove):
        raise CmsError("--set cannot be combined with --add/--remove")
    if a.set is None and not a.add and not a.remove:
        raise CmsError("nothing to change: give --add, --remove or --set")

    def mutate(story):
        cur = list(story.get("authors") or [])
        known = {x["id"]: x for x in cur}
        if a.set is not None:
            cur = [_author_lookup(cms, r, known) for r in a.set]
        for r in a.remove or []:
            if not r.isdigit() or int(r) not in {x["id"] for x in cur}:
                raise CmsError(f"author {r!r} is not on the story")
            cur = [x for x in cur if x["id"] != int(r)]
        for r in a.add or []:
            new = _author_lookup(cms, r, known)
            if all(x["id"] != new["id"] for x in cur):
                cur.append(new)
        if not cur:
            raise CmsError("a story must keep at least one author")
        story["authors"] = cur
        story["author-id"], story["author-name"] = cur[0]["id"], cur[0]["name"]
        return {"authors": [{"id": x["id"], "name": x["name"]} for x in cur]}
    return _save(cms, a.id, mutate, a.publish)


def story_seo(cms, a):
    if a.meta_title is None and a.meta_description is None and a.meta_keywords is None:
        raise CmsError("nothing to change: give --meta-title, --meta-description or --meta-keywords")

    def mutate(story):
        seo = dict(story.get("seo") or {})
        if a.meta_title is not None:
            seo["meta-title"] = a.meta_title
        if a.meta_description is not None:
            seo["meta-description"] = a.meta_description
        if a.meta_keywords is not None:
            seo["meta-keywords"] = [k.strip() for k in a.meta_keywords.split(",") if k.strip()]
        story["seo"] = seo
        return {"seo": seo}
    return _save(cms, a.id, mutate, a.publish)


def story_sections(cms, a):
    secs = [ops.find_section(cms, s) for s in a.set]      # validate before writing

    def mutate(story):
        story["sections"] = secs
        return {"sections": [s["slug"] for s in secs]}
    return _save(cms, a.id, mutate, a.publish)


# --- parser --------------------------------------------------------------------
def _kind_options(p):
    p.add_argument("--text", help="text/summary/title/question/answer/lead/kicker body (@file ok)")
    p.add_argument("--code", help="jsembed raw HTML/JS (@file ok); sent base64")
    p.add_argument("--content", help="quote/blockquote/blurb text, bigfact title")
    p.add_argument("--attribution", help="quote/blockquote attribution, bigfact description, image attribution")
    p.add_argument("--question", help="q-and-a question (HTML)")
    p.add_argument("--answer", help="q-and-a answer (HTML)")
    p.add_argument("--cta-title", dest="cta_title")
    p.add_argument("--cta-url", dest="cta_url")
    p.add_argument("--target", help="also-read / embed-story: target story id")
    p.add_argument("--image-key", dest="image_key", help="image: key already in the media library")
    p.add_argument("--url", help="image: images.assettype.com URL; youtube: video URL")
    p.add_argument("--file", help="image: local file to upload")
    p.add_argument("--caption", help="image/gallery caption (required for new images)")
    p.add_argument("--alt", help="image alt text")
    p.add_argument("--csv", help="table: CSV file")
    p.add_argument("--images", nargs="+", action="extend", help="image-gallery/slideshow: local files or CDN urls")
    p.add_argument("--attachment-json", dest="attachment_json",
                   help="attachment: JSON file with an existing file object "
                        "(file-name, url, s3-key, content-type, metadata.file-size)")
    p.add_argument("--faq", action="append", help="faq: 'QUESTION::ANSWER', repeatable")
    p.add_argument("--json", dest="json_file", help="raw: JSON file holding a complete element")
    p.add_argument("--publish", action="store_true", help="then submit/approve/publish")


def register_into(s):
    """Add the editing commands to the `story` subparsers action `s` (called by stories.register)."""
    x = s.add_parser("elements", help="list cards and top-level elements")
    x.add_argument("id")
    x.set_defaults(func=story_elements)

    e = s.add_parser("element", help="add / update / remove / move one element (new draft version)")
    es = e.add_subparsers(dest="element_cmd", required=True)
    x = es.add_parser("add", help="add an element; kinds: " + ", ".join(el.KINDS))
    x.add_argument("id")
    x.add_argument("kind", help=", ".join(el.KINDS))
    x.add_argument("--card", type=int, default=1, help="1-based card number (default 1)")
    x.add_argument("--position", type=int, help="1-based among the card's top-level elements (default end)")
    _kind_options(x)
    x.set_defaults(func=element_add)

    x = es.add_parser("update", help="change an element; kind is taken from the element")
    x.add_argument("id")
    x.add_argument("ref", help="element id, or 1-based index within --card")
    x.add_argument("--card", type=int, default=1)
    _kind_options(x)
    x.set_defaults(func=element_update)

    x = es.add_parser("remove", help="remove an element")
    x.add_argument("id")
    x.add_argument("ref")
    x.add_argument("--card", type=int, default=1)
    x.add_argument("--publish", action="store_true")
    x.set_defaults(func=element_remove)

    x = es.add_parser("move", help="move an element within its card")
    x.add_argument("id")
    x.add_argument("ref")
    x.add_argument("--to", type=int, required=True, help="1-based target position")
    x.add_argument("--card", type=int, default=1)
    x.add_argument("--publish", action="store_true")
    x.set_defaults(func=element_move)

    x = s.add_parser("hero", help="set the hero image")
    x.add_argument("id")
    x.add_argument("--file")
    x.add_argument("--key", help="key of an image already in the media library")
    x.add_argument("--caption")
    x.add_argument("--alt")
    x.add_argument("--attribution")
    x.add_argument("--publish", action="store_true")
    x.set_defaults(func=story_hero)

    x = s.add_parser("tags", help="add/remove/set tags by name; unknown names are an error "
                                  "unless --create-tag is given")
    x.add_argument("id")
    x.add_argument("--add", nargs="+", action="extend")
    x.add_argument("--remove", nargs="+", action="extend", help="tag name or id")
    x.add_argument("--set", nargs="+", action="extend")
    x.add_argument("--create-tag", "--create", dest="create_tag", action="store_true",
                   help="create tags that do not exist yet (otherwise an unknown name is an error)")
    x.add_argument("--publish", action="store_true")
    x.set_defaults(func=story_tags)

    x = s.add_parser("authors", help="add/remove/set authors by id (ID or ID:NAME)")
    x.add_argument("id")
    x.add_argument("--add", nargs="+", action="extend")
    x.add_argument("--remove", nargs="+", action="extend")
    x.add_argument("--set", nargs="+", action="extend")
    x.add_argument("--publish", action="store_true")
    x.set_defaults(func=story_authors)

    x = s.add_parser("seo", help="set SEO fields")
    x.add_argument("id")
    x.add_argument("--meta-title", dest="meta_title")
    x.add_argument("--meta-description", dest="meta_description")
    x.add_argument("--meta-keywords", dest="meta_keywords", help="comma-separated")
    x.add_argument("--publish", action="store_true")
    x.set_defaults(func=story_seo)

    x = s.add_parser("sections", help="set all sections (first one is the URL prefix)")
    x.add_argument("id")
    x.add_argument("--set", nargs="+", action="extend", required=True, metavar="SLUG")
    x.add_argument("--publish", action="store_true")
    x.set_defaults(func=story_sections)
