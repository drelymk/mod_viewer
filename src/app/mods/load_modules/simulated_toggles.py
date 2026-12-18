"""Toggle discovery that presses keys in a simulated XXMI frame loop."""

from core.ini.simulation import discover_toggles

from . import register


@register("toggle_discovery", "xxmi_simulation")
class SimulatedToggleDiscovery:
    """Find toggle cycles by pressing keys in a simulated XXMI frame loop."""

    def discover(self, sections, *, var_prefix=None, source=None,
                 canonical_vars=None, mod_globals=None):
        return discover_toggles(
            sections, var_prefix=var_prefix, source=source,
            canonical_vars=canonical_vars, mod_globals=mod_globals)
