"""`qt` command line. Command groups live in qt/commands/*.py; each module
exposes register(sub) which adds its subparsers, and each subparser sets
`func=handler(cms, args)` that returns a JSON-serialisable result."""
import argparse
import importlib
import json
import pkgutil
import sys

import requests

from . import commands
from .client import Cms, CmsError


def build_parser():
    p = argparse.ArgumentParser(prog="qt", description="Quintype CMS command line")
    p.add_argument("--env", default=None,
                   help="profile: reads .env.<profile> (default: .env, the sandbox)")
    p.add_argument("--json", action="store_true", help="print every result as compact one-line JSON (default: indented JSON; "
                        "plain-text results are printed as text)")
    sub = p.add_subparsers(dest="group", required=True)
    for m in pkgutil.iter_modules(commands.__path__):
        importlib.import_module(f"{commands.__name__}.{m.name}").register(sub)
    return p


def emit(result, compact=False):
    if result is None:
        return
    if compact:
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    elif isinstance(result, str):
        print(result)
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


def main(argv=None, cms=None):
    args = build_parser().parse_args(argv)
    try:
        cms = cms or Cms.from_env(args.env)
        emit(args.func(cms, args), compact=args.json)
        return 0
    except CmsError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, requests.RequestException) as e:
        detail = f"missing key {e}" if isinstance(e, KeyError) else str(e) or type(e).__name__
        print(f"error: {type(e).__name__}: {detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
