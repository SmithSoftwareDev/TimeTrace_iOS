# SPDX-License-Identifier: AGPL-3.0-only
"""Synthetic xcresulttool data. Qualify the schema against Xcode in Phase A."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = (ROOT / "scripts/baseline-tests.txt").read_text(encoding="utf-8").splitlines()


def case(name, status="Passed", suite="LogTests"):
    identifier = f"{suite}/{name}()"
    return {"nodeType": "Test Case", "nodeIdentifier": identifier, "result": status,
            "name": name + "()",
            "nodeIdentifierURL": "test://com.apple.xcode/TimeTrace/TimeTraceTests/" + identifier}


def group(kind, name, children):
    return {"nodeType": kind, "name": name, "result": "Passed", "children": children}


def tree(*cases):
    suites = {}
    for item in cases:
        name = item["nodeIdentifier"].split("/")[0]
        suites.setdefault(name, []).append(item)
    nodes = [group("Test Suite", name, children) for name, children in suites.items()]
    bundle = group("Unit test bundle", "TimeTraceTests", nodes)
    return {"testNodes": [group("Test Plan", "TimeTrace", [bundle])]}


def baseline_tree():
    return tree(*(case(method, suite=suite)
                  for _, suite, method in (line.split("/") for line in BASELINE)))


def summary():
    return {"result": "Passed", "totalTestCount": 21, "passedTests": 21,
            "skippedTests": 0, "expectedFailures": 0, "failedTests": 0, "testFailures": []}
