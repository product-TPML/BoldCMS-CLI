"""qt activity pull --since <ISO|epoch ms> [--until ..] [--exclude-user NAME_OR_ID]. Read-only.

Recipe from quintype-cms-api.md 2a: list published stories by updated-at (newest first) until
older than the window, page each story's activity log to the end, keep publish and
correction-publish events inside the window. First publish = earliest story-publish over the
whole log, not just the window."""
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from .. import story_ops as ops
from ..client import CmsError

PUBLISH, CORRECTION = "story-publish", "story-correction-publish"
MAX_OFFSET = 10000  # the CMS silently returns no stories at offset >= 10,000
PAGE = 100


def parse_time(value):
    v = str(value).strip()
    if v.isdigit():
        n = int(v)
        if n < 10 ** 11:
            raise CmsError(f"{v!r} looks like epoch seconds; give epoch milliseconds or an ISO time")
        return n
    try:
        dt = datetime.fromisoformat(v)
    except ValueError as e:
        raise CmsError(f"cannot parse time {v!r}: {e}") from e
    if dt.tzinfo is None:
        raise CmsError(f"time {v!r} has no UTC offset; add e.g. +05:30 or Z")
    return int(dt.timestamp() * 1000)


def clean(name):
    return "".join(c for c in (name or "") if c not in "​‌‍⁠﻿").strip()


def list_published_since(cms, since_ms, log=None):
    stories, offset = [], 0
    while True:
        page = ops.workspace(cms, status="published", limit=PAGE, offset=offset)["stories"]
        if not page:
            return stories
        stories += [s for s in page if s.get("updated-at", 0) >= since_ms]
        if min(s.get("updated-at", 0) for s in page) < since_ms:
            return stories
        offset += PAGE
        if log:
            log(f"workspace offset {offset}: {len(stories)} stories")
        if offset >= MAX_OFFSET:
            raise CmsError(f"workspace listing hit the {MAX_OFFSET} offset cap; use a later --since")


def counted_events(logs, start_ms, end_ms):
    for sid, events in logs.items():
        pubs = [e for e in events if e["action-name"] == PUBLISH]
        first_id = min(pubs, key=lambda e: e["changed"])["id"] if pubs else None
        for e in events:
            act = e["action-name"]
            if act not in (PUBLISH, CORRECTION) or not (start_ms <= e["changed"] < end_ms):
                continue
            kind = "correction" if act == CORRECTION else "first" if e["id"] == first_id else "republish"
            yield sid, e, kind


def excluded(e, exclude):
    return str(e.get("member-id")) in exclude or clean(e.get("member-name")).lower() in exclude


def summarize(logs, meta, start_ms, end_ms, exclude=()):
    exclude = {x.strip().lower() for x in exclude}
    events, users = [], defaultdict(lambda: {"name": "", "first": 0, "republish": 0,
                                             "correction": 0, "stories": set()})
    for sid, e, kind in counted_events(logs, start_ms, end_ms):
        if excluded(e, exclude):
            continue
        m = meta.get(sid, {})
        events.append({"time_ms": e["changed"], "member_id": e["member-id"],
                       "name": clean(e.get("member-name")), "kind": kind, "story_id": sid,
                       "headline": clean(m.get("headline")), "slug": m.get("slug")})
        u = users[e["member-id"]]
        u["name"] = clean(e.get("member-name"))
        u["stories"].add(sid)
        u[kind] += 1
    events.sort(key=lambda r: -r["time_ms"])
    rows = [{"member_id": k, "name": u["name"], "first": u["first"], "republish": u["republish"],
             "correction": u["correction"], "stories": len(u["stories"])} for k, u in users.items()]
    rows.sort(key=lambda r: -(r["first"] + r["republish"] + r["correction"]))
    return events, rows


def pull(cms, a):
    start = parse_time(a.since)
    end = parse_time(a.until) if a.until else int(time.time() * 1000)
    if end <= start:
        raise CmsError("--until must be after --since")
    log = lambda m: print(m, file=sys.stderr)
    stories = list_published_since(cms, start, log)
    log(f"{len(stories)} stories to read")
    with ThreadPoolExecutor(max(1, min(a.workers, 4))) as ex:
        logs = dict(ex.map(lambda s: (s["id"], ops.activity_log(cms, s["id"])), stories))
    events, users = summarize(logs, {s["id"]: s for s in stories}, start, end, a.exclude_user or [])
    return {"window_ms": [start, end], "stories-read": len(stories), "users": users, "events": events}


def register(sub):
    p = sub.add_parser("activity", help="editorial activity from story activity logs")
    ss = p.add_subparsers(dest="cmd", required=True)
    x = ss.add_parser("pull", help="who published what since a time (read-only)")
    x.add_argument("--since", required=True, help="ISO time with offset, or epoch ms")
    x.add_argument("--until", help="ISO time with offset, or epoch ms (default now)")
    x.add_argument("--exclude-user", action="append",
                   help="member name or id to drop (e.g. syndication); repeatable")
    x.add_argument("--workers", type=int, default=4, help="parallel log readers (max 4)")
    x.set_defaults(func=pull)
