"""release.py: the connected release's page behaviour, from status.json `version`."""

import pytest

from custom_components.nightscout_extended.release import behaviour_for, parse_version


@pytest.mark.parametrize(("version", "factor", "insulin"), [
    ("14.1.0", 18.0, "floor"),
    ("14.2.4", 18.0, "floor"),
    ("14.2.5", 18.018018018, "floor"),
    ("15.0.3", 18.018018018, "floor"),
    ("15.0.4", 18.01559, "floor"),
    ("15.0.6", 18.01559, "floor"),
    ("15.0.7", 18.01559, "floor_with_allowance"),
    ("15.0.9", 18.01559, "floor_with_allowance"),
    ("15.0.10-dev", 18.01559, "floor_with_allowance"),
    ("16.0.0", 18.01559, "floor_with_allowance"),
    (None, 18.01559, "floor_with_allowance"),
    ("dev", 18.01559, "floor_with_allowance"),
])
def test_behaviour_by_release(version, factor, insulin):
    behaviour = behaviour_for(version)
    assert (behaviour.mgdl_per_mmol, behaviour.insulin_display) == (factor, insulin)


def test_versions_older_than_any_checked_image_are_not_verified():
    assert behaviour_for("13.0.1").verified is False
    assert behaviour_for("14.1.0").verified is True
    assert parse_version(" 15.0.9 ") == (15, 0, 9)
    assert parse_version(15) is None


def test_only_exact_official_releases_are_tested():
    from custom_components.nightscout_extended.release import TESTED_RELEASES

    assert len(TESTED_RELEASES) == 18
    assert all(behaviour_for(version).tested for version in TESTED_RELEASES)
    for version in ("15.0.10", "15.1.0", "16.0.0", "13.0.1", "14.0.0", "15.0.9-dev", " 15.0.9", "dev", None, 15):
        assert behaviour_for(version).tested is False, version


@pytest.mark.parametrize(("version", "floor"), [
    ("13.0.1", False), ("14.1.0", False), ("14.2.0", True), ("15.0.9", True), ("16.0.0", True), (None, True),
])
def test_treatment_bolus_floor_from_14_2_0(version, floor):
    # lib/plugins/treatmentnotify.js filterTreatments: 14.1.0 has no includeBolusesOver and counts every bolus.
    assert behaviour_for(version).treatment_bolus_floor is floor
