"""Multiple Google accounts for the Antigravity CLI (``agy``), one profile each.

Everything this package does to an account goes through the official,
unmodified ``agy`` binary: it signs in, runs and reports quota through
``agy`` itself. See :mod:`agy_swap.profiles` for why, and for the exact
``agy`` behaviour it relies on.
"""

from importlib.metadata import version

__version__ = version("plana-agyswap")
