"""Toggle discovery by simulating the 3DMigoto/XXMI frame loop.

``discover_toggles`` has the same contract as
``core.ini.toggles.extract_toggle_keys`` and adds ``mod_globals``: the initial
values of the other INIs' namespaced globals, keyed as returned by
``namespaced_initial_globals``.
"""

from .discovery import discover_toggles, namespaced_initial_globals

__all__ = ["discover_toggles", "namespaced_initial_globals"]
