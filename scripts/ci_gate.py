#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Select an eligible iPhone simulator and verify that every XCTest passed."""
import argparse
import json
import re
import sys
from pathlib import Path
from uuid import UUID


def choose_destination(output, requested=None):
    available = False
    candidates = []
    for line in output.splitlines():
        if re.fullmatch(r'Available destinations for (?:the )?"TimeTrace" scheme:', line.strip()):
            available = True
            continue
        if "destinations for" in line.lower():
            available = False
            continue
        if not available or not re.fullmatch(r"\{[^{}]+\}", line.strip()):
            continue
        pairs = [
            (key.strip(), value.strip())
            for key, value in re.findall(r"([^,{}:]+):\s*([^,{}]+)", line)
        ]
        fields = dict(pairs)
        if len(fields) != len(pairs):
            continue
        if fields.get("platform") != "iOS Simulator":
            continue
        if not fields.get("name", "").startswith("iPhone"):
            continue
        try:
            device_id = str(UUID(fields["id"])).upper()
            version = tuple(int(part) for part in fields["OS"].split("."))
        except (KeyError, ValueError):
            continue
        # Normalize version tuple length for predictable ordering.
        if not 1 <= len(version) <= 3 or version[0] < 17 or min(version) < 0:
            continue
        version += (0,) * (3 - len(version))
        name = fields["name"]
        candidates.append((device_id, version, name))

    if requested:
        try:
            requested = str(UUID(requested)).upper()
        except ValueError as exc:
            raise ValueError("TIMETRACE_SIMULATOR_ID is not a UUID") from exc
        for candidate in candidates:
            if candidate[0] == requested:
                return candidate[0]
        raise ValueError("Requested simulator is not an eligible iPhone destination")

    if not candidates:
        raise ValueError("No eligible iPhone simulator (iOS 17+) for the selected Xcode")

    # Highest installed eligible runtime, then ordinary iPhone ahead of larger models.
    candidates.sort(key=lambda c: (
        c[1], "Max" not in c[2] and "Plus" not in c[2], c[2], c[0]
    ), reverse=True)
    return candidates[0][0]


TARGET = "TimeTraceTests"
BASELINE = Path(__file__).with_name("baseline-tests.txt")
IDENTITY = re.compile(r"TimeTraceTests/[A-Za-z_]\w*/test\w+")
SUITE = re.compile(r"\bclass\s+(\w+)\s*:\s*(?:XCTest\.)?XCTestCase\b")
METHOD = re.compile(r"\bfunc\s+(test\w+)\s*\(")


def declarations(source):
    """Remove Swift comments and literals without consuming later declarations.

    This project uses one XCTestCase per file. Skip nested comments, quoted
    strings, raw delimiters, multiline strings and interpolated expressions.
    Fail closed on unterminated lexical regions.
    """
    token = re.compile(r'//|/\*|#*(?:"""|")|[()]')

    def string_end(start):
        opener = start.group()
        hashes = opener.count("#")
        close = opener[hashes:] + "#" * hashes
        escape = "\\" + "#" * hashes
        i = start.end()
        while i < len(source):
            if source.startswith(close, i):
                return i + len(close)
            if source.startswith(escape, i):
                i += len(escape)
                if source.startswith("(", i):
                    i = region(i + 1, True)[0]
                else:
                    i += 1
            else:
                i += 1
        raise ValueError("Unterminated Swift literal")

    def region(i, interpolation=False):
        depth = int(interpolation)
        pieces = []
        while True:
            match = token.search(source, i)
            if not match:
                if depth:
                    raise ValueError("Unterminated interpolation")
                pieces.append(source[i:])
                return len(source), "".join(pieces)
            value = match.group()
            pieces.append(source[i:match.start()])
            i = match.end()
            if value in ("(", ")"):
                pieces.append(value)
                if interpolation:
                    depth += 1 if value == "(" else -1
                    if depth == 0:
                        return i, ""
                continue
            pieces.append(" ")
            if value == "//":
                i = source.find("\n", i)
                if i < 0:
                    i = len(source)
            elif value == "/*":
                nesting = 1
                while nesting:
                    other = block.search(source, i)
                    if not other:
                        raise ValueError("Unterminated Swift comment")
                    nesting += 1 if other.group() == "/*" else -1
                    i = other.end()
            else:
                i = string_end(match)
    block = re.compile(r"/\*|\*/")
    return region(0)[1]


def discover_tests(directory):
    """Recognize the project's one-XCTestCase-per-file convention."""
    tests = set()
    for path in sorted(directory.rglob("*.swift")):
        source = path.read_text(encoding="utf-8")
        source = declarations(source)
        suites = SUITE.findall(source)
        methods = METHOD.findall(source)
        if methods and len(suites) != 1:
            raise ValueError("Test methods require one XCTestCase class per file")
        for method in methods:
            identity = f"{TARGET}/{suites[0]}/{method}"
            if identity in tests:
                raise ValueError("Duplicate XCTest identity")
            tests.add(identity)
    if not tests:
        raise ValueError("Empty XCTest inventory")
    return tests


def expected_tests(directory, baseline=BASELINE):
    required = baseline.read_text(encoding="utf-8").splitlines()
    if (len(required) != 21 or len(set(required)) != 21
            or not all(IDENTITY.fullmatch(item) for item in required)):
        raise ValueError("Invalid baseline inventory")
    tests = discover_tests(directory)
    if not set(required).issubset(tests):
        raise ValueError("A baseline XCTest is missing or renamed")
    return tests


def read_evidence(path):
    return parse_evidence(path.read_bytes())


def parse_evidence(raw):
    def unique_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Repeated evidence key")
            result[key] = value
        return result

    def invalid_number(_):
        raise ValueError("Invalid JSON number")

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys,
                      parse_constant=invalid_number)


def verify_summary(summary, count):
    required = {"totalTestCount": count, "passedTests": count, "failedTests": 0,
                "skippedTests": 0, "expectedFailures": 0}
    if not isinstance(summary, dict) or summary.get("result") != "Passed":
        raise ValueError("Missing or unsuccessful summary")
    for key, expected in required.items():
        if type(summary.get(key)) is not int or summary[key] != expected:
            raise ValueError("Missing or inconsistent summary counts")
    if summary.get("testFailures") != []:
        raise ValueError("Invalid failure list")
    # All jobs select one destination and one configuration. Some Xcode
    # versions report only a subset of the aggregate fields here.
    if "devicesAndConfigurations" in summary:
        configs = summary["devicesAndConfigurations"]
        if not isinstance(configs, list) or len(configs) != 1 or not isinstance(configs[0], dict):
            raise ValueError("Ambiguous test configuration")
        dest = configs[0]
        for key, expected in required.items():
            if key in dest and (type(dest[key]) is not int or dest[key] != expected):
                raise ValueError("Inconsistent destination counts")
        if dest.get("result", "Passed") != "Passed" or dest.get("testFailures", []) != []:
            raise ValueError("Unsuccessful destination")


def verify_unit_url(node, suffix, *, required=False):
    # A matching suffix cannot establish the tool, project or full ancestry.
    if required or "nodeIdentifierURL" in node:
        if node.get("nodeIdentifierURL") != "test://com.apple.xcode/TimeTrace/" + suffix:
            raise ValueError("Conflicting or missing unit test URL")


def verify_method_urls(node, identity, *, primary=False):
    # Call only with a method independently bound to the unit inventory.
    # Container URLs and the UI contract do not have alternate spellings.
    if not IDENTITY.fullmatch(identity):
        raise ValueError("Invalid unit test identity")
    bare = "test://com.apple.xcode/TimeTrace/" + identity
    for field in ("nodeIdentifierURL", "testIdentifierURL"):
        if field in node or (primary and field == "nodeIdentifierURL"):
            if node.get(field) not in (bare, bare + "()"):
                raise ValueError("Conflicting or missing unit method URL")


def verify_plan(plan, name):
    # Some reports omit plan identifiers. A supplied one must agree with
    # the only reviewed plan. Unknown shapes require native schema review.
    if plan.get("name") != name or plan.get("nodeIdentifier", name) != name:
        raise ValueError("Missing or conflicting test plan")
    if "nodeIdentifierURL" in plan:
        uri = "test://com.apple.xcode/TimeTrace/" + name
        if plan["nodeIdentifierURL"] != uri:
            raise ValueError("Conflicting test plan URL")


def verify_results(result, expected):
    """Accept one run of the unit test bundle, with unambiguous suite ancestry."""
    if not expected or not all(IDENTITY.fullmatch(item) for item in expected):
        raise ValueError("Invalid expected identities")
    roots = result.get("testNodes") if isinstance(result, dict) else None
    if not isinstance(roots, list) or len(roots) != 1:
        raise ValueError("Expected one test plan")
    observed = set()

    def children(node, kind):
        if (not isinstance(node, dict) or node.get("nodeType") != kind
                or node.get("result") != "Passed"):
            raise ValueError("Malformed or unsuccessful test node")
        items = node.get("children", [])
        if not isinstance(items, list) or (kind != "Test Case" and not items):
            raise ValueError("Invalid child list")
        return items

    bundles = children(roots[0], "Test Plan")
    verify_plan(roots[0], "TimeTrace")
    if len(bundles) != 1:
        raise ValueError("Expected one unit test bundle")
    bundle = bundles[0]
    suites = children(bundle, "Unit test bundle")
    if bundle.get("name") not in (TARGET, TARGET + ".xctest"):
        raise ValueError("Unexpected test target")
    if bundle.get("nodeIdentifier", TARGET) != TARGET:
        raise ValueError("Conflicting unit test bundle identifier")
    verify_unit_url(bundle, TARGET)
    seen_suites = set()
    for suite in suites:
        cases = children(suite, "Test Suite")
        name = suite.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_]\w*", name) or name in seen_suites:
            raise ValueError("Missing, malformed or repeated suite")
        seen_suites.add(name)
        prefix = TARGET + "/" + name
        if suite.get("nodeIdentifier", name) not in (name, prefix):
            raise ValueError("Conflicting unit test suite identifier")
        verify_unit_url(suite, prefix)
        for case in cases:
            if children(case, "Test Case"):
                raise ValueError("Unexpected nested case or repetition")
            identifier = case.get("nodeIdentifier")
            if not isinstance(identifier, str):
                raise ValueError("Missing method identifier")
            parts = identifier.removesuffix("()").split("/")
            if len(parts) == 2:
                parts.insert(0, TARGET)
            identity = "/".join(parts)
            if (len(parts) != 3 or parts[:2] != [TARGET, name]
                    or identity not in expected or identity in observed):
                raise ValueError("Unexpected or duplicate test identity")
            if case.get("name") != parts[2] + "()":
                raise ValueError("Conflicting or missing case name")
            verify_method_urls(case, identity, primary=True)
            observed.add(identity)
    if observed != expected:
        raise ValueError("Incomplete test run")
    return len(observed)


def verify_unit_run(summary, result, expected):
    """Require all supplied unit aliases and totals to agree before reporting success."""
    verify_summary(summary, len(expected))
    count = verify_results(result, expected)
    dest = summary.get("devicesAndConfigurations", [{}])[0]
    for view in (summary, dest, result):
        if view.get("targetName", TARGET) != TARGET:
            raise ValueError("Conflicting unit target")
    for field in ("result", "totalTestCount", "passedTests", "failedTests",
                  "skippedTests", "expectedFailures", "testFailures"):
        if field in result and (type(result[field]) is not type(summary[field])
                                or result[field] != summary[field]):
            raise ValueError("Conflicting unit outcome")
    plan = result["testNodes"][0]
    bundle = plan["children"][0]
    for group in (plan, bundle, *bundle["children"]):
        if (group.get("targetName", TARGET) != TARGET or
                any(field in group for field in ("testIdentifierString", "testName", "testIdentifierURL"))):
            raise ValueError("Conflicting unit ancestry")
    for suite in bundle["children"]:
        for case in suite["children"]:
            relative = suite["name"] + "/" + case["name"][:-2]
            alias = case.get("testIdentifierString", relative)
            if (case.get("targetName", TARGET) != TARGET or case.get("testName", case["name"]) != case["name"]
                    or type(alias) is not str or alias.removesuffix("()") not in (relative, TARGET + "/" + relative)):
                raise ValueError("Conflicting unit alias")
    return count


def validate_run(summary_path, tree_path, directory):
    expected = expected_tests(directory)
    count = verify_unit_run(read_evidence(summary_path), read_evidence(tree_path), expected)
    # Construct an allowlisted report. Never copy strings from native tool output.
    return {"target": TARGET, "platform": "iOS Simulator", "passed": count,
            "tests": sorted(expected)}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    select = sub.add_parser("select")
    select.add_argument("destinations", type=Path)
    select.add_argument("--requested")
    verify = sub.add_parser("verify")
    verify.add_argument("--summary", type=Path, required=True)
    verify.add_argument("--tree", type=Path, required=True)
    verify.add_argument("--tests", type=Path, default=Path("Tests"))
    verify.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "select":
            print(choose_destination(args.destinations.read_text(encoding="utf-8"),
                                     args.requested))
        else:
            report = validate_run(args.summary, args.tree, args.tests)
            with args.report.open("x", encoding="utf-8") as output:
                json.dump(report, output, indent=2)
                output.write("\n")
            print(f"PASS: {report['passed']} individual XCTest results verified")
    except (ValueError, OSError, RecursionError) as exc:
        print(f"Validation gate: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
