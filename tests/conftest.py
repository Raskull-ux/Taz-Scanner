# The repo ships calendar.py, which hides Python's own calendar module. Keep the
# repo folder off the import path so pandas and the stdlib import cleanly.
import os
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:] = [p for p in sys.path if os.path.abspath(p or ".") != _REPO]
sys.modules.pop("calendar", None)
