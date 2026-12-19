#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Isolated CI harness: test exact source and emit only allowlisted evidence."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import unquote, urlsplit

SOURCE = '92bb4bfe87b3daa6a9c4d895269b83ed20be92dd'
TREE = '42e00e0329f4abccddd172fa1c320c7bc12d0ab3'
MODES = ('debug-oldest', 'debug-current', 'release', 'controls')
SUMMARY_KEYS = ('totalTestCount', 'passedTests', 'failedTests', 'skippedTests', 'expectedFailures')
RESULTS = {'Passed', 'Failed', 'Skipped', 'Expected Failure', 'Not Run'}
NODE_TYPES = {'Test Plan', 'Unit test bundle', 'Test Suite', 'Test Case', 'Test Case Run', 'Test Failure', 'Test Activity'}

class QualificationError(Exception):
    pass

def require(condition, message):
    if not condition:
        raise QualificationError(message)

def call(argv, cwd, env, logfile, timeout=360):
    try:
        with logfile.open('xb') as output:
            return subprocess.run(argv, cwd=cwd, env=env, stdout=output,
                                  stderr=subprocess.STDOUT, check=False, timeout=timeout).returncode
    except subprocess.TimeoutExpired:
        return 124


def read(path):
    return path.read_text(encoding='utf-8', errors='replace') if path.is_file() else ''


def emit(kind, payload):
    encoded = json.dumps({'kind': kind, **payload}, sort_keys=True, separators=(',', ':'), ensure_ascii=True)
    print('PHASE_A_EVIDENCE', hashlib.sha256(encoded.encode()).hexdigest(), encoded, flush=True)


def load_gate(source):
    spec = importlib.util.spec_from_file_location('approved_ci_gate', source / 'scripts/ci_gate.py')
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    return gate


def source_identity(source, env, root):
    values = []
    for index, args in enumerate((['git', 'rev-parse', 'HEAD'], ['git', 'rev-parse', 'HEAD^{tree}'], ['git', 'status', '--porcelain'])):
        logfile = root / f'git-{index}.log'
        require(call(args, source, env, logfile) == 0, 'source identity command failed')
        values.append(read(logfile).strip())
    require(values == [SOURCE, TREE, ''], 'approved source identity or cleanliness mismatch')
    emit('source_identity', {'source': SOURCE, 'tree': TREE, 'clean': True})


def version_tuple(value):
    parts = value.split('.')
    if not 1 <= len(parts) <= 3 or not all(p.isdigit() for p in parts):
        raise ValueError('invalid version')
    return tuple(map(int, parts)) + (0,) * (3-len(parts))


def eligible_destinations(output, gate):
    """Only collect devices individually accepted by the approved selector."""
    candidates = {}
    available = False
    for line in output.splitlines():
        line = line.strip()
        if re.fullmatch(r'Available destinations for (?:the )?"TimeTrace" scheme:', line):
            available = True
            continue
        if 'destinations for' in line.lower():
            available = False
        if not available or not re.fullmatch(r'\{[^{}]+\}', line):
            continue
        pairs = [(k.strip(), v.strip()) for k, v in re.findall(r'([^,{}:]+):\s*([^,{}]+)', line)]
        fields = dict(pairs)
        if len(fields) != len(pairs) or fields.get('platform') != 'iOS Simulator' or not fields.get('name','').startswith('iPhone'):
            continue
        try:
            accepted = gate.choose_destination(output, fields['id'])
            version = version_tuple(fields['OS'])
        except (KeyError, ValueError):
            continue
        if accepted in candidates:
            require(candidates[accepted] == version, 'contradictory simulator inventory')
        candidates[accepted] = version
    return candidates


def choose_xcode(source, root, gate, mode, base_env):
    locations = [None]
    for app in sorted(Path('/Applications').glob('Xcode*.app'), reverse=True):
        if re.fullmatch(r'Xcode[A-Za-z0-9._-]*\.app', app.name) and (app/'Contents/Developer').is_dir():
            locations.append(str(app/'Contents/Developer'))
    seen = set()
    accepted = []
    versions = set()
    for index, location in enumerate(locations):
        env = base_env.copy()
        if location:
            env['DEVELOPER_DIR'] = location
        select_log = root / f'xcode-path-{index}.log'
        if call(['xcode-select','-p'], source, env, select_log, timeout=20) != 0:
            continue
        selected = location or read(select_log).strip()
        if selected in seen:
            continue
        seen.add(selected)
        version_log = root / f'xcode-version-{index}.log'
        if call(['xcodebuild','-version'], source, env, version_log, timeout=30) != 0:
            continue
        match = re.search(r'^Xcode ([0-9]+(?:\.[0-9]+){0,2})$', read(version_log), re.M)
        if not match or version_tuple(match.group(1))[0] < 16:
            continue
        version = version_tuple(match.group(1))
        destination_log = root / f'destinations-{index}.log'
        if call(['xcodebuild','-project','TimeTrace.xcodeproj','-scheme','TimeTrace','-showdestinations'], source, env, destination_log, timeout=60) != 0:
            continue
        output = read(destination_log)
        candidates = eligible_destinations(output, gate)
        if not candidates:
            continue
        versions.update(candidates.values())
        current = gate.choose_destination(output)
        for identifier, runtime in candidates.items():
            accepted.append((runtime, version, identifier == current, identifier, env))
    require(accepted, 'no approved validator-eligible simulator')
    if mode == 'debug-oldest':
        oldest = min(x[0] for x in accepted)
        chosen = max((x for x in accepted if x[0] == oldest), key=lambda x:(x[1], x[2], x[3]))
    else:
        chosen = max(accepted, key=lambda x:(x[0], x[1], x[2], x[3]))
    runtime, xcode, _, identifier, env = chosen
    def fmt(v): return '.'.join(str(i) for i in v)
    emit('simulator_selection', {'mode': mode, 'runtime': fmt(runtime), 'xcode': fmt(xcode),
                                  'eligible_runtimes': [fmt(v) for v in sorted(versions)],
                                  'deployment_floor_available': any(v[0] == 17 for v in versions)})
    return identifier, env, fmt(runtime), fmt(xcode)


def safe_fixture(summary, tree, expected):
    """Retain genuine structure/counts and recognized identities, never raw messages/paths/URLs."""
    require(isinstance(summary,dict), 'invalid native summary')
    summary_out = {k: summary[k] for k in SUMMARY_KEYS if type(summary.get(k)) is int}
    summary_out['result'] = summary.get('result') if summary.get('result') in RESULTS else 'OTHER'
    failures = summary.get('testFailures')
    summary_out['failure_list_count'] = len(failures) if isinstance(failures,list) else None
    known_identifiers = {value for item in expected for value in (item,item+'()',item.split('/',1)[1],item.split('/',1)[1]+'()')}
    known_names = {'TimeTraceTests','TimeTraceTests.xctest'} | {part for item in expected for part in item.split('/')[1:]} | {item.split('/')[-1]+'()' for item in expected}
    def node(value):
        if not isinstance(value,dict):
            return {'nodeType':'OTHER','result':'OTHER'}
        stripped = {'nodeType':value.get('nodeType') if value.get('nodeType') in NODE_TYPES else 'OTHER',
                    'result':value.get('result') if value.get('result') in RESULTS else 'OTHER'}
        for key, allowed in (('name',known_names),('nodeIdentifier',known_identifiers)):
            if isinstance(value.get(key),str) and value[key] in allowed: stripped[key]=value[key]
        if 'nodeIdentifierURL' in value:
            stripped['identifier_url_present'] = isinstance(value['nodeIdentifierURL'],str)
        kids=value.get('children',[])
        if isinstance(kids,list) and kids: stripped['children']=[node(x) for x in kids]
        return stripped
    nodes=tree.get('testNodes') if isinstance(tree,dict) else None
    require(isinstance(nodes,list),'invalid native test tree')
    return {'summary':summary_out,'testNodes':[node(x) for x in nodes]}


def reject(fn, message):
    try:
        fn()
    except ValueError:
        return
    raise QualificationError(message)


def native_debug(source, root, gate, identifier, env, mode, runtime, xcode):
    env=env.copy(); env.update(TIMETRACE_SIMULATOR_ID=identifier,TIMETRACE_OUTPUT_DIR=str(root/'validation'))
    code=call(['bash','scripts/validate-ios.sh'],source,env,root/'validator.log',timeout=720)
    result = root/'validation'
    if code != 0:
        private=result/'private'
        emit('debug_failure_stage', {'mode':mode,'exit':code,'project_list_present':(private/'project-list.json').is_file(),'destination_list_present':(private/'destinations.txt').is_file(),'build_log_present':(private/'xcodebuild-test.log').is_file(),'summary_present':(private/'test-summary.json').is_file(),'tree_present':(private/'test-tree.json').is_file()})
    require(code == 0, 'approved native Debug validator failed')
    report = gate.read_evidence(result/'evidence/validation.json')
    expected=gate.expected_tests(source/'Tests')
    require(report == {'target':'TimeTraceTests','platform':'iOS Simulator','passed':len(expected),'tests':sorted(expected)}, 'sanitized Debug report mismatch')
    summary=gate.read_evidence(result/'private/test-summary.json')
    tree=gate.read_evidence(result/'private/test-tree.json')
    gate.verify_summary(summary,len(expected)); require(gate.verify_results(tree,expected)==len(expected),'native identity count mismatch')
    emit('debug_pass', {'mode':mode,'runtime':runtime,'xcode':xcode,'report':report,'fixture':safe_fixture(summary,tree,expected)})


def native_release(source, root, identifier, env, runtime, xcode):
    import plistlib
    derived=root/'release-derived'
    args=['xcodebuild','-project','TimeTrace.xcodeproj','-scheme','TimeTrace','-configuration','Release','-destination',f'platform=iOS Simulator,id={identifier}','-derivedDataPath',str(derived),'build']
    require(call(args,source,env,root/'release-build.log',timeout=720)==0,'unmodified Release simulator build failed')
    app=derived/'Build/Products/Release-iphonesimulator/TimeTrace.app'
    require(app.is_dir() and (app/'TimeTrace').is_file(),'Release simulator app missing')
    with (app/'Info.plist').open('rb') as file: info=plistlib.load(file)
    require(info.get('CFBundleIdentifier')=='org.example.MomentLine' and info.get('CFBundleVersion')=='3' and info.get('CFBundleShortVersionString')=='0.1','Release bundle metadata mismatch')
    require(info.get('MinimumOSVersion')=='17.0' and 'iPhoneSimulator' in info.get('CFBundleSupportedPlatforms',[]),'Release deployment target or platform mismatch')
    emit('release_build_pass', {'runtime':runtime,'xcode':xcode,'configuration':'Release','platform':'iOS Simulator','minimum_os':'17.0','version':'0.1','build':'3','binary_present':True})


def control_leaves(tree):
    leaves=[]
    def walk(node):
        if not isinstance(node,dict): return
        if node.get('nodeType')=='Test Case': leaves.append(node)
        for child in node.get('children',[]): walk(child)
    for node in tree.get('testNodes',[]): walk(node)
    return leaves


def native_controls(source, root, gate, identifier, env, runtime, xcode):
    # A disposable copy of the exact source; modify only two existing test bodies.
    # Neither mutations nor raw Xcode diagnostics are retained or published.
    copy=root/'control-source'; shutil.copytree(source,copy,ignore=shutil.ignore_patterns('.git','__pycache__'))
    file=copy/'Tests/LogTests.swift'; content=file.read_text(encoding='utf-8')
    controls=(('testTimestampFormattingAndDST','skip','try XCTSkipIf(true, "Synthetic validator skip control")'),('testMessageRules','fail','XCTFail("Synthetic validator failure control")'))
    for method,kind,injection in controls:
        needle=f'    func {method}() throws {{\n'
        require(content.count(needle)==1,'controlled XCTest declaration missing or repeated')
        content=content.replace(needle,needle+'        '+injection+'\n',1)
    file.write_text(content,encoding='utf-8')
    derived=root/'control-derived'
    common=['xcodebuild','-project','TimeTrace.xcodeproj','-scheme','TimeTrace','-configuration','Debug','-destination',f'platform=iOS Simulator,id={identifier}','-destination-timeout','180','-derivedDataPath',str(derived),'-parallel-testing-enabled','NO']
    require(call(common+['build-for-testing'],copy,env,root/'control-build.log',timeout=720)==0,'negative control build failed')
    for method,kind,_ in controls:
        identity=f'TimeTraceTests/LogTests/{method}'; expected={identity}
        bundle=root/f'{kind}.xcresult'
        status=call(common+['-resultBundlePath',str(bundle),f'-only-testing:{identity}','test-without-building'],copy,env,root/f'{kind}-test.log',timeout=360)
        emit('negative_control_command',{'control':kind,'xcodebuild_exit':status,'result_bundle_present':bundle.is_dir()})
        require(bundle.is_dir(),f'{kind} control result bundle missing')
        summary_path=root/f'{kind}-summary.json'; tree_path=root/f'{kind}-tree.json'
        for command,path in (('summary',summary_path),('tests',tree_path)):
            # xcresulttool stdout must remain valid JSON; keep stderr separately.
            with path.open('xb') as stdout, (root/f'{kind}-{command}-stderr.log').open('xb') as stderr:
                result=subprocess.run(['xcrun','xcresulttool','get','test-results',command,'--path',str(bundle)],cwd=copy,env=env,stdout=stdout,stderr=stderr,timeout=60,check=False)
            require(result.returncode==0,f'{kind} native result extraction failed')
        summary=gate.read_evidence(summary_path); tree=gate.read_evidence(tree_path)
        emit('negative_control_observed',{'control':kind,'fixture':safe_fixture(summary,tree,expected)})
        require(status==(0 if kind=='skip' else 65),f'{kind} control did not return expected native status')
        counts={'totalTestCount':1,'passedTests':0,'failedTests':int(kind=='fail'),'skippedTests':int(kind=='skip'),'expectedFailures':0}
        require(all(type(summary.get(k)) is int and summary[k]==v for k,v in counts.items()),f'{kind} control summary did not isolate exactly one outcome')
        leaves=control_leaves(tree); require(len(leaves)==1,f'{kind} control has unexpected XCTest leaves')
        leaf=leaves[0]; value=leaf.get('nodeIdentifier')
        require(isinstance(value,str) and value.removesuffix('()') in (identity,identity.split('/',1)[1]) and leaf.get('result')==('Skipped' if kind=='skip' else 'Failed'),f'{kind} control identity or result mismatch')
        # Match a single actual identity: rejection must not depend on missing 20 unrelated tests.
        reject(lambda:gate.verify_summary(summary,1),f'{kind} genuine summary incorrectly accepted')
        reject(lambda:gate.verify_results(tree,expected),f'{kind} genuine tree incorrectly accepted')
        emit('negative_control_pass',{'control':kind,'runtime':runtime,'xcode':xcode,'xcodebuild_exit':status,'validator_rejected_summary':True,'validator_rejected_tree':True,'fixture':safe_fixture(summary,tree,expected)})


def main():
    os.umask(0o077)
    mode=sys.argv[1] if len(sys.argv)==2 else ''
    require(mode in MODES,'invalid qualification mode')
    source=Path.cwd(); env=os.environ.copy()
    root=Path(tempfile.mkdtemp(prefix='timetrace-phase-a-',dir=env['RUNNER_TEMP']))
    source_identity(source,env,root)
    gate=load_gate(source)
    identifier, selected_env, runtime, xcode=choose_xcode(source,root,gate,mode,env)
    if mode.startswith('debug-'): native_debug(source,root,gate,identifier,selected_env,mode,runtime,xcode)
    elif mode=='release': native_release(source,root,identifier,selected_env,runtime,xcode)
    else: native_controls(source,root,gate,identifier,selected_env,runtime,xcode)

if __name__=='__main__':
    try:
        main()
    except QualificationError as exc:
        # All exception messages at this boundary are fixed strings authored above.
        print('QUALIFICATION_FAIL:',str(exc),file=sys.stderr,flush=True); sys.exit(1)
    except Exception:
        # No traceback/raw native output in public logs.
        print('QUALIFICATION_FAIL: unexpected local harness/tool error',file=sys.stderr,flush=True); sys.exit(1)
