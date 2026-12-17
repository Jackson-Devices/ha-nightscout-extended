"""Pure decision logic. Evidence collection and review authority live outside the worker."""

from hashlib import sha256
from itertools import product
import json
import math
import re

PREDICATES = frozenset("RSCVIU")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate key")
        result[key] = value
    return result


def parse(raw):
    return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda _: require(False, "nonfinite number"))


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(obj):
    return sha256(encode(obj)).hexdigest()


def decision(flags):
    require(type(flags) is dict and flags.keys() == PREDICATES and all(type(x) is bool for x in flags.values()),
            "six Boolean predicates required")
    missing = sorted(k for k, v in flags.items() if not v)
    return ("HOLD", missing) if missing else ("ELIGIBLE", [])


def meaningful(value):
    return (isinstance(value, str) and len(value.strip()) >= 16 and len(set(value.lower().split())) >= 3
            and not re.search(r"\b(?:todo|tbd|placeholder|lorem ipsum)\b", value, re.I))


def keys(obj, expected):
    require(type(obj) is dict and set(obj) == set(expected.split()), "invalid fields, expected " + expected)


def scalar(x):
    return type(x) in (bool, int, str) or (type(x) is float and math.isfinite(x))


def expand(criteria):
    """The expected set comes from a reviewed Cartesian product, never observed rows."""
    require(type(criteria) is list and criteria, "empty criteria")
    result = {}
    for index, ac in enumerate(criteria, 1):
        keys(ac, "id claim oracle axes cases")
        label = f"AC-{index}"
        require(ac["id"] == label and meaningful(ac["claim"]) and meaningful(ac["oracle"]), f"{label} incomplete")
        axes = ac["axes"]
        require(type(axes) is dict and 0 < len(axes) <= 12, f"{label} missing axes")
        size = 1
        for name, domain in axes.items():
            require(re.fullmatch("[a-z][a-z0-9_]*", name) and type(domain) is list and domain
                    and all(map(scalar, domain)) and len(set(map(encode, domain))) == len(domain),
                    f"{label} duplicate or invalid dimension")
            size *= len(domain)
        require(size <= 10000 and type(ac["cases"]) is list and len(ac["cases"]) == size,
                f"{label} incomplete or oversized matrix")
        order = sorted(axes)
        remaining = {encode(dict(zip(order, row))) for row in product(*(axes[k] for k in order))}
        for case in ac["cases"]:
            keys(case, "test inputs expected")
            test, inputs = case["test"], encode(case["inputs"])
            require(isinstance(test, str) and re.fullmatch(r"test_[a-zA-Z0-9_]+", test) and test not in result,
                    f"{label} duplicate or invalid test")
            require(inputs in remaining and (case["expected"] is None or scalar(case["expected"])),
                    f"{label} duplicate, invalid or unexpected combination")
            remaining.remove(inputs)
            result[test] = case
        require(not remaining, f"{label} missing combinations")
    return result


def verdict(expected, observations):
    require(expected and type(observations) is list, "missing cases")
    seen = set()
    failures = []
    gaps = []
    for row in observations:
        keys(row, "test inputs status actual")
        test = row["test"]
        require(test in expected and test not in seen, "unexpected or duplicated case")
        seen.add(test)
        case = expected[test]
        require(encode(case["inputs"]) == encode(row["inputs"]), f"wrong inputs for {test}")
        if row["status"] != "executed":
            gaps.append(test)
        elif encode(row["actual"]) != encode(case["expected"]):
            failures.append(test)
    gaps.extend(expected.keys() - seen)
    if gaps:
        return "INCOMPLETE", sorted(gaps + failures)
    return ("FAIL", sorted(failures)) if failures else ("PASS", [])


def landed(pr, target, commits, present):
    """Only a post-merge observer can claim inclusion. A reverted change is not present."""
    return (pr.get("merged") is True and bool(pr.get("merged_at")) and pr["base"]["ref"] == target
            and pr["merge_commit_sha"] in commits and present is True)
