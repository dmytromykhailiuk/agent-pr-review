import os
import sys

# Test modules import the sibling `_base` helper by bare name; `tests/` is not on sys.path when running `python3 -m unittest tests.<module>` from the repo root.
_here = os.path.dirname(os.path.abspath(__file__))
if _here not in sys.path:
    sys.path.insert(0, _here)
