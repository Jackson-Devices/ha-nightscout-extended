"""Resolve the production client modules without loading Home Assistant setup."""

from pathlib import Path

__path__ = [str(Path(__file__).resolve().parents[2] / "custom_components" / "nightscout_extended")]
