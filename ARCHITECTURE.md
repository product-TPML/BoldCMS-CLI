# Architecture

`qt` is a command-line client for the Quintype CMS (Itsman-X) API. Run `python -m qt <group> <command>` from the repo root; see README.md.

- `qt/cli.py`: argparse entry point. Auto-loads every module in `qt/commands/`, each exposing `register(sub)`.
- `qt/client.py`: HTTP client (`Cms`): `.env[.profile]` loading, cached login cookie (`session.<profile>.json`), retry policy, live-write guard, backups. `ROOT` is the repo root, where env, session and backup files live.
- `qt/commands/`: one module per command group (stories, story edit, collections, menus, pages, media, search, lookups, activity).
- `qt/story_ops.py`, `qt/elements.py`: pure story and element builders, unit-testable with a fake client.
- `tests/`: unit tests against a fake client (`tests/fakes.py`); no network.

API behaviour is documented in the separate api-docs repo (`quintype-cms-api.md`); code comments that mention that file refer to it.
