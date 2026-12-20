#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Qualify the exact integrated storage/privacy tree on standard public CI."""
import os
from pathlib import Path
import sys
import tempfile
import phase_a as gate_runner
import phase_b
import ios17_floor

def main():
    os.umask(0o077)
    source=Path.cwd()
    env=os.environ.copy()
    gate_runner.SOURCE=env['EXPECTED_SOURCE']
    gate_runner.TREE=env['EXPECTED_TREE']
    mode=sys.argv[1] if len(sys.argv)==2 else ''
    gate_runner.require(mode in ('current','floor','release'),'invalid phase B2 mode')
    if mode=='floor':
        try:
            ios17_floor.main()
        except gate_runner.QualificationError:
            for root in Path(env['RUNNER_TEMP']).glob('timetrace-ios17-floor-*'):
                if (root/'validation/private').is_dir():
                    phase_b.safe_failure(root,gate_runner.load_gate(source),source)
            raise
        return
    root=Path(tempfile.mkdtemp(prefix='timetrace-phase-b2-',dir=env['RUNNER_TEMP']))
    gate_runner.source_identity(source,env,root)
    gate=gate_runner.load_gate(source)
    selected_mode='debug-current' if mode=='current' else 'release'
    identifier,selected_env,runtime,xcode=gate_runner.choose_xcode(source,root,gate,selected_mode,env)
    try:
        if mode=='current':
            gate_runner.native_debug(source,root,gate,identifier,selected_env,selected_mode,runtime,xcode)
        else:
            gate_runner.native_release(source,root,identifier,selected_env,runtime,xcode)
    except gate_runner.QualificationError:
        if mode=='current':
            phase_b.safe_failure(root,gate,source)
        raise

if __name__=='__main__':
    try: main()
    except gate_runner.QualificationError as exc:
        print('PHASE_B2_QUALIFICATION_FAIL:',str(exc),file=sys.stderr,flush=True)
        sys.exit(1)
    except Exception:
        print('PHASE_B2_QUALIFICATION_FAIL: unexpected local harness/tool error',file=sys.stderr,flush=True)
        sys.exit(1)
