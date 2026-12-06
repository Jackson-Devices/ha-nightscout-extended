"""Expected server behaviour for the connected release, derived from that release's own source.

Home Assistant must match whichever release it is connected to; it is not asked to make an older server behave
like 15.0.9. Tests that also check the server itself (to know what HA should then show) take their expectation
from the release under test: the traced behaviour for 15.0.9 (gate) and 14.2.6 (trace), and for any other
release the side of each change its source is on (tests_parity/compatibility.py markers, read from the running
server's copied files). For the traced releases the marker rule is checked against the traced behaviour too.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .compatibility import markers_in
from .versions import GATE, TRACE


def expectation_for(version: str, traced: Mapping[str, Mapping[str, Any]], changes: Mapping[str, str],
                    native_lib: Path) -> dict[str, Any]:
    """`traced[release][key]` for GATE and TRACE; `changes[key]` is the D-number that decides `key`."""
    present = markers_in(native_lib.parent)
    unknown = sorted({change for change in changes.values() if change not in present})
    if unknown:
        raise AssertionError(f"no marker for {unknown}")
    derived = {key: traced[GATE if present[change] else TRACE][key] for key, change in changes.items()}
    if version in traced:
        if derived != dict(traced[version]):
            raise AssertionError(f"the markers of {version} predict {derived}, but its traced behaviour is "
                                 f"{dict(traced[version])}")
        return dict(traced[version])
    return derived
