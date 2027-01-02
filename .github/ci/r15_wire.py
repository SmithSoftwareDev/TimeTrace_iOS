# SPDX-License-Identifier: AGPL-3.0-only
"""Reconstruct the only public R15 fields. Never serialize raw evidence or exceptions."""
import json
import r10
import r14
from r10_evidence import fe, require
import r15_history as history
from r15_results import COMMANDS, FIELDS

SETUP = ("host", "checkout", "scratch", *list(r10.FAILURES)[:list(r10.FAILURES).index("compilation")])
STAGES = SETUP + ("compilation", "product", "signature", "test_execution", "views", "destination", "no_cases",
                  "inventory", "results", "native_failure", "export", "history", "replay", "verified")
REASONS = {
    "compilation": {"nonzero", "settings_rejected", "setup_exhausted", "invocation_error", "signal"},
    "test_execution": {"launch", "test_budget", "invocation_error", "signal"},
    "no_cases": {"host_launch", "process_crash", "timeout"},
    "views": {"work_exhausted", "summary", "tests", "bundle"},
    "history": history.ISSUES, "native_failure": fe.REPORTS,
    "replay": {"primary", "source", "changed"}, "verified": {"none"},
}
PERFECT = (105, 0, 0, 0, 105, 0, 0)
CLEAN = ("passed", "failed")
PREFIX = "TimeTrace R15 "


def render(s):
    require(type(s) is dict and set(s) <= {
        "stage", "reason", "source", "scratch_cleanup", "simulator_cleanup", "command",
        "started", "setup_deadline", "hint", "stats", "cases", "forms", "role"})
    stage = s["stage"]
    require(type(stage) is str and stage in STAGES)
    index = STAGES.index(stage)
    before = lambda name: index < STAGES.index(name)
    reason, command = s["reason"], s["command"]
    require(type(reason) is str and type(command) is str)
    allowed = set(REASONS.get(stage, r10.FAILURES.get(stage, ())))
    if stage not in ("no_cases", "native_failure", "verified"):
        allowed.update(("timeout", "invalid"))
    require(reason in allowed)
    sim, tmp, source = s["simulator_cleanup"], s["scratch_cleanup"], s["source"]
    require(all(type(v) is str for v in (sim, tmp, source)))
    require(source in (("unchecked",) if before("toolchain") else CLEAN))
    require(tmp in (("not_started",) if before("scratch") else
                    ("not_started", *CLEAN) if stage == "scratch" else CLEAN))
    require(sim in (("not_started",) if before("creation") else
                    (("not_started",) if reason == "setup_exhausted" else ("unconfirmed",))
                    if stage == "creation" else CLEAN))
    record = dict(scope="unit_debug_105", expected=105, stage=stage, reason=reason, command=command,
                  source=source, simulator_cleanup=sim, scratch_cleanup=tmp)
    if before("test_execution"):
        require(command == "not_run" and "hint" not in s)
    else:
        require(type(s["hint"]) is str and s["hint"] in r14.HINTS)
        record.update(signature="adhoc", static_hint=s["hint"])
        if stage == "test_execution":
            require((reason in ("launch", "test_budget") and command == "not_run") or
                    (reason in ("timeout", "signal", "invocation_error") and command == reason))
        else:
            require(command in COMMANDS)
    if stage in ("export", "history", "replay", "verified"):
        require(command == "exit_0")
    if stage == "no_cases":
        require(command in ("exit_65", "nonzero"))
    require(("cases" in s) == (stage == "native_failure"))
    require(("forms" in s) == (stage == "verified"))
    require(("role" in s) == (stage == "history" and reason in history.ISSUES))
    if "role" in s:
        require(type(s["role"]) is str and s["role"] in (*history.ROLE, "history"))
        record["role"] = s["role"]
    if before("inventory"):
        require("stats" not in s)
    elif stage != "inventory" or "stats" in s:
        stats = s["stats"]
        require(type(stats) is tuple and len(stats) == len(FIELDS)
                and all(type(x) is int and 0 <= x <= 210 for x in stats))
        total, missing, extra, dup, good, bad, skipped = stats
        require(total == 105 - missing + extra + dup == good + bad + skipped and missing <= 105
                and (total == 0 or total > dup))
        if stage != "inventory":
            require(extra == dup == 0 and (command != "exit_0" or missing == skipped == 0))
        if stage in ("export", "history", "replay", "verified"):
            require(stats == PERFECT)
        record["leaves"] = dict(zip(FIELDS, stats))
        if stage == "native_failure":
            names = s["cases"]
            require(command in ("nonzero", "exit_65") and bad > 0 and type(names) is list)
            require(len(names) == min(fe.MAX_NAMES, bad) and names == sorted(set(names))
                    and all(type(name) is str and name in fe.contract()[1] for name in names))
            record["failed_cases"] = names
    if stage == "verified":
        forms = s["forms"]
        require(type(forms) is list and len(forms) == 2 and all(type(x) is str and x in history.FORMS
                                                               for x in forms))
        record.update(timing_count=21, peak_count=4, titles=forms)
    if stage == "verified":
        evidence = "verified"
    elif stage == "native_failure":
        evidence = "verified_failure"
    elif before("views"):
        evidence = "not_run"
    else:
        evidence = "rejected"
    ready = stage == "verified" and source == sim == tmp == "passed"
    record.update(qualification="accepted" if ready else "withheld", evidence=evidence)
    line = PREFIX + json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
    require(line.isascii() and len(line) < 1280)
    return line, ready


def receive(line):
    require(type(line) is str and line.startswith(PREFIX) and line.isascii()
            and line.isprintable() and len(line) < 1280)
    item = r10.parse_evidence(line[len(PREFIX):].encode("ascii"))
    state = {k: item[k] for k in ("source", "stage", "reason", "command", "simulator_cleanup", "scratch_cleanup")}
    for k, public in (("cases", "failed_cases"), ("forms", "titles"), ("role", "role"), ("hint", "static_hint")):
        if public in item:
            state[k] = item[public]
    if "leaves" in item:
        state["stats"] = tuple(item["leaves"][k] for k in FIELDS)
    reconstructed, accepted = render(state)
    require(line == reconstructed)
    return accepted
