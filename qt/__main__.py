import sys

# Windows consoles default to a legacy code page and crash on Kannada text.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

from .cli import main
sys.exit(main())
