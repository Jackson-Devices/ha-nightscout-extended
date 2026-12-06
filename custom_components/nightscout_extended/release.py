"""How the connected Nightscout release's own page shows values the integration recomputes.

Home Assistant must show what the user's own Nightscout shows, whichever release it runs. Most values are served
ready-made and passed through. Where the integration or card recomputes something the page computes in the
browser, it must use that release's code. Each behaviour below was read from the official release images
(tests_parity/versions.py pins them; docs/parity/nightscout-versions.md, D-1 and D-3) and is checked per release
by the parity suite.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

# lib/constants.json MMOL_TO_MGDL (mgdlToMMOL in lib/units.js, used by the page and by simplealarms).
_FACTORS = (
    ((14, 2, 5), 18.0),           # 14.1.0 to 14.2.4
    ((15, 0, 4), 18.018018018),   # 14.2.5 to 15.0.3
)
_LATEST_FACTOR = 18.01559         # 15.0.4 onwards
# lib/sandbox.js roundInsulinForDisplayFormat: Math.floor(x / 0.01) * 0.01 before 15.0.7, then
# Math.floor(x * 100 + 1e-9) / 100 (D-3).
_INSULIN_ALLOWANCE_FROM = (15, 0, 7)
# The oldest release whose behaviour was read from an image; older versions follow it unverified.
OLDEST_VERIFIED = (14, 1, 0)


@dataclass(frozen=True)
class ReleaseBehaviour:
    version: tuple[int, int, int] | None
    mgdl_per_mmol: float
    insulin_display: str  # "floor" (before 15.0.7) or "floor_with_allowance"

    @property
    def verified(self) -> bool:
        """False for a version older than any release image the behaviour was read from."""
        return self.version is None or self.version >= OLDEST_VERIFIED


def parse_version(value: object) -> tuple[int, int, int] | None:
    """The leading major.minor.patch of status.json `version` (e.g. "15.0.9" or "15.0.10-dev")."""
    if not isinstance(value, str):
        return None
    match = re.match(r"\s*(\d+)\.(\d+)\.(\d+)", value)
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


def behaviour_for(version: object) -> ReleaseBehaviour:
    """The connected release's page behaviour; an unknown version gets the newest release's."""
    parsed = parse_version(version)
    factor = _LATEST_FACTOR
    if parsed is not None:
        for before, value in _FACTORS:
            if parsed < before:
                factor = value
                break
    allowance = parsed is None or parsed >= _INSULIN_ALLOWANCE_FROM
    return ReleaseBehaviour(parsed, factor, "floor_with_allowance" if allowance else "floor")
