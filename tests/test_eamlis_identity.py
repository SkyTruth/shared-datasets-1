"""Exact source keys survive renumbering, omissions, edits and reappearance."""
import copy
import pickle

import pytest

from ingestion.eamlis_monthly import identity as ids


@pytest.mark.parametrize("count", [0, 1, 40])
@pytest.mark.parametrize("clone", [copy.deepcopy, lambda ledger: pickle.loads(pickle.dumps(ledger))], ids=["deepcopy", "pickle"])
def test_cached_ledger_mapping_survives_copy_and_pickle(count, clone):
    ledger = ids.Ledger(tuple(("problem", f"P{n}", "A1", str(n + 1)) for n in range(count)), count + 1)
    cached = ledger.ids
    restored = clone(ledger)
    assert restored == ledger and restored is not ledger
    assert restored.ids == cached and restored.ids is restored.ids
    with pytest.raises(TypeError):
        restored.ids[("problem", "injected")] = "999"
    assert ledger.ids is cached


def area(key="AL000133", **changes):
    return {**dict.fromkeys(ids.PROBLEM_FIELDS), "AMLIS_KEY": key, "PROBLEM_KEY": None,
            "OBJECTID": 1, "PA_NAME": "Example area", **changes}


def problem(key="AL0001331", *, area_key="AL000133", **changes):
    return area(area_key, PROBLEM_KEY=key, NUMBER=1, PROB_TY_CD="PW", **changes)


def feature(properties, coordinates=(-87.7, 34.1)):
    return {"type": "Feature", "properties": properties,
            "geometry": {"type": "Point", "coordinates": list(coordinates)}}


@pytest.mark.parametrize("bad", [
    area(NUMBER=0), area(COMP_COST=0), area(STATUS0="unknown"),
    area(PROBLEM_KEY=" "), area(PROBLEM_KEY=123), area(AMLIS_KEY=" A1"),
    {"AMLIS_KEY": "AREA1", "NUMBER": 1}, {"AMLIS_KEY": "AREA1", "PROBLEM_KEY": None},
])
def test_missing_or_invalid_keys_never_use_number_geometry_or_truthiness(bad):
    with pytest.raises(ids.IdentityError):
        ids.classify(bad)
