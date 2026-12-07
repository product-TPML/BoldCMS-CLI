# `qt`: command-line client for the Quintype CMS

`qt` wraps the CMS (Itsman-X) API documented in [`quintype-cms-api.md`](https://github.com/product-TPML/api-docs/blob/master/quintype-cms-api.md) (in the api-docs repo). It lives in `qt/` and is run from the repo root:

```
cd D:\api-docs
python -m qt <group> <command> [options]
python -m qt --help            # groups
python -m qt story --help      # commands in a group
```

Needs Python 3.9+ and `requests` (`pip install -r requirements.txt`). Output is UTF-8 on every platform, so Kannada text works on Windows consoles. Output is JSON (or plain text for a few commands). Every failure prints `error: ...` to stderr and exits 1 (CMS errors, missing or unreadable files, bad values, network errors); Ctrl-C exits 130 quietly. There are no fallbacks: a failed call is an error, never a substitute result.

## Setup

| File | Purpose |
|---|---|
| `.env` | Default profile (the **dh-sandbox**): `QT_CMS_BASE_URL`, `QT_CMS_USERNAME`, `QT_CMS_PASSWORD` |
| `.env.<profile>` | Another site, chosen with `--env <profile>` (e.g. `.env.prajavani` for production) |
| `session.<profile>.json` | Cached `qt-auth` cookie (plain text, gitignored). Created on login; one re-login on a 401 (also when several threads hit the 401 together: they log in once). |

All of these are gitignored; `.env.example` is the committed template. `QT_*` environment variables override the file. Page, collection and menu writes save a backup JSON to `backups/` (gitignored) before changing anything, and print its path. Backup names carry the UTC time to the millisecond (plus a counter if needed), so two backups never overwrite each other.

Global options (before the group): `--env PROFILE`, `--json`. `--json` prints every result as compact one-line JSON (a plain-text result becomes a JSON string); without it results are indented JSON, or plain text for a few commands.

## Safety rules

- **Writes are refused on any host whose name does not contain `sandbox`**, before any request is sent. This includes commands that upload files (`media upload`, `--file` and `--images` on image, gallery and hero commands): the check runs first, so nothing is signed or sent to S3 on a live host. Set `QT_ALLOW_LIVE_WRITES=1` to override, deliberately, for one command. Reads and read-only POSTs (workspace listing, search) are always allowed.
- **Retry policy.** Reads (GET, and the read-only POSTs) are retried up to 3 times on a network error, and GETs also on a 5xx. **Writes are never retried.** If a write hits a timeout or connection error its outcome is uncertain (the server may have applied it): the command stops with an error saying so, and you must check the current state (`story get`, `menu list`, `collection get`, ...) before running it again.
- Use `--env prajavani` for reads only unless you mean to change production.
- 403 and 429 responses stop the command; the CLI does not work around them.
- `menu sync --prune` and `--reorder` delete menu items; run with `--dry-run` first. `--reorder` refuses to run when it would delete items below a rebuilt item that the CSV does not list, unless `--prune` is given.

## Commands

IDs: story ids are UUIDs; page, collection, menu and author ids are integers. A "section" is a slug or id. Examples use the sandbox.

### Session and lookups

| Command | What it does |
|---|---|
| `login` / `logout` / `whoami` | Log in and cache the session; forget it; show the logged-in user |
| `publisher` | `GET /api/publisher` (site settings, `website-url`) |
| `sections list [--include-deleted]` | Section tree, flattened |
| `tags list [--q --limit --offset]` | Tags |
| `entities list [--q --limit --offset --type]` | Entities |
| `authors list [--q --limit --offset]` | Authors |
| `layouts` | Collection block layouts from the site's `/template-options.json` |

### Stories

| Command | What it does |
|---|---|
| `stories list [--status --limit --offset --section --tag --author --template --q]` | Workspace listing. `--status`: all, published, draft, open, pending-approval, approved, rejected, scheduled |
| `story get <id> [--body]` | One story; `--body` adds the ordered plain-body reconstruction |
| `story create [--headline --body --template --section --from FILE]` | New draft. `--body` is HTML or text (inline tags such as `<strong>` and `<a>` are kept as HTML), `@file` reads a file. `--from` is a partial story object (seo, tags, subheadline, or a full `tree`/`cards`/`story-elements`); `--headline`, `--template` and `--section` given on the command line win over the same keys in the `--from` file |
| `story edit <id> [--headline --subheadline --template --body --body-index N --field KEY=JSON --publish]` | Saves a new draft version; fields you do not pass keep their current value. Without `--publish` the live story is unchanged. An option that changes nothing, or that does not apply, is an error and nothing is saved. `--body` replaces one top-level text element (0-based `--body-index`). `--field` is repeatable |
| `story section <id> <slug> [--publish]` | Set the section |
| `story publish <id>` | Walk submit, approve, publish (correction-publish if already live) using whatever the server offers |
| `story status <id> <action> [--publish-at EPOCH_MS]` | One workflow transition (`--publish-at` must be epoch **milliseconds**; epoch seconds are rejected); refuses actions the server is not offering. Seen: `story-submit`, `story-approve`, `story-publish`, `story-correction-publish`, `story-reject`, `story-retract`, `story-schedule`, `story-schedule-modify`, `story-schedule-cancel` |
| `story retract <id>` | Back to draft |
| `story template <id> <slug> [--no-publish]` | Change template; republishes only if it was live |
| `story log <id>` | Activity log, paged to the end |

A story needs a section before `story-submit` (422 `sections presence` otherwise). A scheduled story can only be modified or cancelled, not retracted.

### Story editing

All of these GET the story right before writing, change it, and save a **new draft version**. Nothing is published unless `--publish` is given. Each prints a short JSON summary; re-read with `qt story get <id> --body`. Positions and card numbers are **1-based**. Any failure (unknown kind, bad index, missing option, target story not found) is an error and nothing is saved. Image `--file` uploads are the exception: the file is uploaded and registered in the media library before the story is saved, so a failing save can leave registered media behind.

| Command | What it does |
|---|---|
| `story elements <id>` | Cards and top-level elements in order: index (within the card), element id, type/subtype, kind, short preview |
| `story element add <id> <kind> [--card N --position P] [kind options] [--publish]` | Insert an element (card default 1, position default end). Sets `card-id` and `card-version-id`, adds the id to the card tree, puts the card in `updated-cards`. Gallery children are not in the card tree |
| `story element update <id> <index-or-id> [--card N] [kind options] [--publish]` | Change an element; its kind comes from the element. Options you leave out keep their current value (image caption/alt/attribution, quote attribution, ...). An option that does not belong to the element's kind is an error and nothing is saved. A gallery needs `--images` again |
| `story element remove <id> <index-or-id> [--card N] [--publish]` | Remove an element (and a gallery's children) |
| `story element move <id> <index-or-id> --to P [--card N] [--publish]` | Move within the card |
| `story hero <id> --file F \| --key K [--caption --alt --attribution --publish]` | Set the hero image (`--file` uploads via the media code path and needs `--caption`). With an existing hero, caption/alt/attribution alone edit it |
| `story tags <id> --add T... --remove T... \| --set T... [--create-tag] [--publish]` | Tags by name. Existing names resolve to `{id, name}`. An unknown name is an error unless `--create-tag` is given, which creates it on save. `--remove` takes a name or id |
| `story authors <id> --add A... --remove A... \| --set A... [--publish]` | `A` is an author id, or `ID:NAME` (plain ids are looked up in `/api/author`). The first author becomes `author-id`/`author-name`; the last one cannot be removed |
| `story seo <id> [--meta-title --meta-description --meta-keywords "a,b"] [--publish]` | The `seo` fields the doc lists |
| `story sections <id> --set SLUG... [--publish]` | Replace all sections (first is the URL prefix) |

Kinds for `element add` and the options each uses (`@file` reads a text option from a file):

| Kind | Options | Element sent |
|---|---|---|
| `text` | `--text` (HTML or plain text; inline HTML such as `<strong>` or `<a>` is accepted as is) | `text` |
| `summary` | `--text` | `text`/`summary`, plain string |
| `title` | `--text` | `title`, plain `text` |
| `question`, `answer`, `lead`, `kicker` | `--text` | `text`/subtype |
| `jsembed` | `--code` (raw HTML/JS) | `embed-js` = base64 |
| `image` | `--image-key K` or `--url https://images.assettype.com/K` or `--file F` (uploaded); `--caption` (required for new images), `--alt`, `--attribution` | `image: {key, url, caption, alt-text, attribution, hyperlink, metadata}` |
| `also-read` | `--target STORY_ID` (must exist) | `text` = target headline, `metadata.linked-story-id`, `metadata.linked-story` = `{id, headline, slug}` |
| `embed-story` | `--target STORY_ID` | `text: ""`, `metadata.linked-story-id` |
| `quote`, `blockquote` | `--content`, `--attribution` | `metadata {content, attribution}` + blockquote/attribution HTML |
| `blurb` | `--content` | `metadata {content}` + `<blockquote>` |
| `bigfact` | `--content` (title), `--attribution` (description) | `metadata {content, attribution}` + bigfact HTML |
| `q-and-a` | `--question`, `--answer` | `metadata {question, answer}` + question/answer HTML |
| `cta` | `--cta-title`, `--cta-url` | `metadata {cta-title, cta-url}` + `cta-anchor` link |
| `attachment` | `--attachment-json FILE` (an existing file object: `file-name`, `url`, `s3-key`, `content-type`, `metadata.file-size`) | `file`/`attachment`. No new file upload |
| `table` | `--csv FILE` | `data {content, content-type: csv}`, `metadata {file-name, file-size}` |
| `image-gallery`, `slideshow` | `--images F_OR_URL...`, `--caption` (all images), `--alt`, `--attribution` | `composite`/`image-gallery`, `metadata.type` gallery or slideshow, children are `image` elements with `composite-element-id` |
| `faq` | `--faq 'QUESTION::ANSWER'` (repeat) | `metadata.faqs` |
| `youtube` | `--url` (watch, youtu.be or embed URL) | `youtube-video` with `url` and `embed-url` |
| `raw` | `--json FILE` (a complete element; id, card ids are set for you) | as given. Use for `video-clip`, `opinion-poll`, tweets, etc. Composites are refused |

Not wrapped: adding or removing whole cards (the doc has no example of it); use `story edit --field` with a hand-built `tree`/`cards` if you must.

### Search and activity

| Command | What it does |
|---|---|
| `search <q> [--published --section --tag --author --template --status --limit]` | Plain `/api/search`; with any filter it uses the workspace endpoint |
| `activity pull --since T [--until T --exclude-user NAME_OR_ID --workers N]` | Who published what. `T` is ISO time with an offset (`2026-12-07T00:00:00+05:30`) or epoch ms. `--exclude-user` repeats (e.g. `syndication`). Read-only; at most 4 workers |

### Media

| Command | What it does |
|---|---|
| `media upload <files...> --caption TEXT` | Refused first on a live host; then signs, uploads each file to S3, then registers all in one call. Prints media id and image URL. PNG, JPEG, GIF, WEBP |
| `media search <q> [--limit]` | Search the media library |

### Static pages

| Command | What it does |
|---|---|
| `pages list [--limit]` | All pages (0 = all) |
| `pages pull <id> [--out FILE]` | Show or save the content; also writes a backup. Files are read and written byte for byte (UTF-8), so CRLF line endings survive a pull then push |
| `pages push <id> --file F [--status draft\|publish\|retract]` | Replace the content (sent base64, nulls dropped) |
| `pages publish <id>` / `pages retract <id>` | Change status |
| `pages create --slug S --title T --file F [--mime --status]` | New page (default draft, `text/html`) |
| `pages delete <id>` | Delete (backup first); verified live |

### Menus

| Command | What it does |
|---|---|
| `menu list [--group G]` | Menu groups, or the items of one group |
| `menu sync <csv> --group G [--dry-run --reorder --prune]` | Make the group match a CSV. Creates parents before children |

CSV columns: `title,parent,item-type,link[,color]`. `parent` is the parent's full path joined with ` > `. `item-type` is `link` or `placeholder`. Color defaults to `#FFFFFF`. Items are matched by title path. Without flags it only creates and updates; `--prune` deletes items not in the CSV (including section items), `--reorder` deletes and recreates sibling groups whose order differs (with their listed children; if that would delete children the CSV does not list it refuses, and `--dry-run` shows them, unless `--prune` is given). A backup of the group is written before the first change. If a step fails part-way the error lists what was applied, what was not, and the backup path; fix the cause, check `menu list`, then run the sync again.

### Collections and home

Edits to a collection go live immediately. `<ref>` is an id or a slug.

| Command | What it does |
|---|---|
| `collection get <id\|slug>` | Show a collection |
| `collection create --name N --slug S [--data-source manual\|automated\|recommended --template --summary --story IDS...]` | New collection. Only **published** stories stay pinned: if any `--story` is not kept, the command fails but says the collection was already created and gives its id |
| `collection delete <ref>` | Delete (backup first); verified live |
| `collection rules <ref> [--section ... --tag ... --template ... --sort updated-at\|published-at --clear]` | Change the rules of an automated collection (names are resolved to ids). It **merges**: an option you give replaces that rule, options you leave out keep their current value. `--clear` drops all existing section, tag, template and sort rules first |
| `collection pin <ref> <stories...>` / `unpin` / `reorder` | Add, remove or set the order of pinned stories. After a pin the collection is read back; a story the server dropped (only published stories stay) is an error that names it and gives the backup path |
| `home layout <child> <Layout> [--parent P --option KEY=VALUE]` | Set a block's layout on the home collection (`--parent` defaults to `home`); layout and options are validated against `layouts` |
| `home add <child> --layout L [--position N]` | Add a collection (`<child>` is an id or a slug) to the home page. Positions are **1-based**; default is the end |
| `home remove <child>` / `home move <child> --to N` | Remove or move a block |

## Recipes

```
# publish a story from a text file into a section
python -m qt story create --headline "Title" --body @body.html --section activities
python -m qt story publish <id>

# schedule, then cancel
python -m qt story status <id> story-schedule --publish-at 1799213865848
python -m qt story status <id> story-schedule-cancel

# safe page edit: pull (backs up) -> edit -> push
python -m qt pages pull 11098 --out page.html
python -m qt pages push 11098 --file page.html

# editor productivity for yesterday on prajavani (read-only)
python -m qt --env prajavani activity pull --since 2026-12-06T00:00:00+05:30 --until 2026-12-07T00:00:00+05:30 --exclude-user syndication
```

## Tests and status

Offline tests (fake client, no network): `python -m unittest discover tests`.

Live-verified on dh-sandbox (2026-12-07): every command above except `menu sync --reorder` and a real `--prune` (`pages delete` and `collection delete` were verified). Read commands also ran on prajavani. See the end of [`quintype-cms-api.md`](quintype-cms-api.md) for the server quirks found while building it. Story editing commands (`story element ...`, `hero`, `tags`, `authors`, `seo`, `sections`) were also run live; `attachment` was not. `--add`/`--remove`/`--set`/`--images` can be repeated. Not wrapped: `qt breaking` (request bodies not captured), story clone/restore/delete, realtime collaboration.

## Layout

```
qt/client.py        HTTP client: session, retries, live-write guard
qt/cli.py           argument parser; loads every module in qt/commands/
qt/story_ops.py     shared story helpers (payloads, publish state machine)
qt/elements.py      story element builders and card/element lookups
qt/commands/*.py    one module per group: register(sub) adds subcommands
tests/              unittest + a FakeCms
```

Add a command by adding a module to `qt/commands/` with `register(sub)`; handlers are `func(cms, args)` and return JSON-serialisable data.
