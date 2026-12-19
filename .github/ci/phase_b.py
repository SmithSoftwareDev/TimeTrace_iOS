#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Qualify the immutable storage candidate, never publish raw diagnostics."""
import os
from pathlib import Path
import re
import sys
import tempfile
import phase_a as gate_runner

def safe_failure(root, gate, source):
    private = root / 'validation/private'
    paths = {p.name for p in source.glob('TimeTrace/*.swift')} | {p.name for p in source.glob('Tests/*.swift')}
    issues = []
    categories = ('cannot find', 'cannot convert', 'ambiguous', 'actor-isolated',
                  'missing argument', 'extra argument', 'expected', 'cannot use',
                  'no exact matches', 'type of expression', 'does not conform',
                  'has no member', 'is inaccessible', 'must be', 'generic parameter')
    for line in gate_runner.read(private/'xcodebuild-test.log').splitlines():
        match = re.search(r'/([A-Za-z0-9_]+\.swift):(\d+):(\d+): error: (.*)', line)
        if match and match[1] in paths:
            category = next((x for x in categories if x in match[4].lower()), 'other')
            issue = {'file':match[1], 'line':int(match[2]), 'column':int(match[3]), 'category':category}
            if issue not in issues: issues.append(issue)
    if issues: gate_runner.emit('compiler_diagnostics_sanitized', {'issues':issues[:30]})
    summary = private/'test-summary.json'
    tree = private/'test-tree.json'
    if summary.is_file() and tree.is_file():
        try:
            expected = gate.expected_tests(source/'Tests')
            fixture = gate_runner.safe_fixture(gate.read_evidence(summary), gate.read_evidence(tree), expected)
            gate_runner.emit('failed_native_fixture', {'fixture':fixture})
        except Exception:
            gate_runner.emit('failed_fixture_unavailable', {})

def main():
    os.umask(0o077)
    source=Path.cwd()
    env=os.environ.copy()
    gate_runner.SOURCE=env['EXPECTED_SOURCE']
    gate_runner.TREE=env['EXPECTED_TREE']
    root=Path(tempfile.mkdtemp(prefix='timetrace-phase-b-',dir=env['RUNNER_TEMP']))
    gate_runner.source_identity(source,env,root)
    gate=gate_runner.load_gate(source)
    mode='debug-current'
    identifier, selected_env, runtime, xcode=gate_runner.choose_xcode(source,root,gate,mode,env)
    try:
        gate_runner.native_debug(source,root,gate,identifier,selected_env,mode,runtime,xcode)
    except gate_runner.QualificationError:
        safe_failure(root,gate,source)
        raise
if __name__=='__main__':
    try: main()
    except gate_runner.QualificationError as exc:
        print('PHASE_B_QUALIFICATION_FAIL:',str(exc),file=sys.stderr,flush=True)
        sys.exit(1)
    except Exception:
        print('PHASE_B_QUALIFICATION_FAIL: unexpected local harness/tool error',file=sys.stderr,flush=True)
        sys.exit(1)
