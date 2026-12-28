# SPDX-License-Identifier: AGPL-3.0-only
"""UI-only acceptance contract. Reconcile against genuine xcresult before release."""
from pathlib import Path
import re

from ci_gate import discover_tests, verify_plan, verify_summary

TARGET = "TimeTraceUITests"
BASE = Path(__file__).resolve().parent
IDENTITY = re.compile(r"TimeTraceUITests/[A-Za-z_]\w*/test\w+")


def require(ok, issue):
    if not ok:
        raise ValueError(issue)


def expected_ui(directory=BASE.parent / "UITests", baseline=BASE / "ui-tests.txt"):
    required = baseline.read_text(encoding="utf-8").splitlines()
    require(len(set(required)) == len(required) == 11 and
            all(IDENTITY.fullmatch(item) for item in required), "Invalid UI baseline")
    source = {TARGET + "/" + identity.split("/", 1)[1] for identity in discover_tests(directory)}
    require(source == set(required), "UI methods differ from reviewed manifest")
    return source


def children(node, kind):
    require(isinstance(node, dict) and node.get("nodeType") == kind and
            node.get("result") == "Passed", "Unsuccessful or malformed UI node")
    items = node.get("children", [])
    require(isinstance(items, list) and bool(items) == (kind != "Test Case"),
            "Missing UI results or unexpected repetition")
    return items


def validate_url(node, suffix, projects, mandatory=False):
    if mandatory or "nodeIdentifierURL" in node:
        url = node.get("nodeIdentifierURL")
        require(isinstance(url, str) and url in {
            "test://com.apple.xcode/" + project + "/" + suffix
            for project in ("TimeTrace", "TimeTraceUI")
        }, "Conflicting UI identifier URL")
        projects.add(url.split("/")[3])
        require(len(projects) == 1, "Conflicting UI project identities")


def validate_ui(summary, tree, expected):
    require(bool(expected) and all(IDENTITY.fullmatch(x) for x in expected), "Invalid UI inventory")
    verify_summary(summary, len(expected))
    plans = tree.get("testNodes") if isinstance(tree, dict) else None
    require(isinstance(plans, list) and len(plans) == 1, "Expected one UI plan")
    bundles = children(plans[0], "Test Plan")
    require(len(bundles) == 1, "Expected one UI bundle")
    verify_plan(plans[0], "TimeTraceUI")
    projects = set()
    bundle = bundles[0]
    suites = children(bundle, "UI test bundle")
    require(bundle.get("name") in (TARGET, TARGET + ".xctest"), "Wrong UI target")
    require(bundle.get("nodeIdentifier", TARGET) == TARGET, "Wrong UI bundle ID")
    validate_url(bundle, TARGET, projects)
    seen, groups = set(), set()
    for group in suites:
        cases = children(group, "Test Suite")
        name = group.get("name")
        require(isinstance(name, str) and re.fullmatch(r"[A-Za-z_]\w*", name)
                and name not in groups, "Invalid or repeated UI suite")
        groups.add(name)
        prefix = TARGET + "/" + name
        require(group.get("nodeIdentifier", name) in (name, prefix), "Wrong UI suite ID")
        validate_url(group, prefix, projects)
        for case in cases:
            children(case, "Test Case")
            method = case.get("name")
            require(isinstance(method, str) and re.fullmatch(r"test\w+\(\)", method),
                    "Malformed UI method")
            full = prefix + "/" + method
            require(case.get("nodeIdentifier") in (name + "/" + method, full), "Wrong UI ancestry")
            validate_url(case, full, projects, mandatory=True)
            identity = full[:-2]
            require(identity in expected and identity not in seen, "Unknown or repeated UI test")
            seen.add(identity)
    require(seen == expected, "Incomplete UI execution")
    return sorted(seen)
