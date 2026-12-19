#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""One bounded official-runtime attempt; never claim iOS 17.0 from a newer OS."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from phase_a import (call, read, emit, require, load_gate, source_identity,
                     eligible_destinations, version_tuple, native_debug, QualificationError)

FLOOR = (17, 0, 0)
# Conservative allowance for both the downloaded package and installed runtime.
MIN_FREE = 20 * 1024**3

def destination(source, root, env, gate, token):
    log = root / f'floor-destinations-{token}.log'
    if call(['xcodebuild','-project','TimeTrace.xcodeproj','-scheme','TimeTrace','-showdestinations'],source,env,log,timeout=60) != 0:
        return None
    eligible = eligible_destinations(read(log),gate)
    choices = [identifier for identifier, runtime in eligible.items() if runtime == FLOOR]
    return sorted(choices)[0] if choices else None


def main():
    os.umask(0o077); base=os.environ.copy(); source=Path.cwd()
    root=Path(tempfile.mkdtemp(prefix='timetrace-ios17-floor-',dir=base['RUNNER_TEMP']))
    source_identity(source,base,root);gate=load_gate(source)
    locations=[None]+[str(p/'Contents/Developer') for p in sorted(Path('/Applications').glob('Xcode*.app')) if re.fullmatch(r'Xcode[A-Za-z0-9._-]*\.app',p.name) and (p/'Contents/Developer').is_dir()]
    candidates=[];seen=set()
    for i, dev in enumerate(locations):
        env=base.copy()
        if dev: env['DEVELOPER_DIR']=dev
        pathlog=root/f'path-{i}.log'
        if call(['xcode-select','-p'],source,env,pathlog,timeout=20)!=0: continue
        selected=dev or read(pathlog).strip()
        if selected in seen: continue
        seen.add(selected)
        log=root/f'version-{i}.log'
        if call(['xcodebuild','-version'],source,env,log,timeout=30)!=0: continue
        match=re.search(r'^Xcode ([0-9]+(?:\.[0-9]+){0,2})$', read(log),re.M)
        if not match or version_tuple(match.group(1))[0]<16: continue
        label=match.group(1);candidates.append((version_tuple(label),label,env))
        identifier=destination(source,root,env,gate,f'initial-{i}')
        if identifier:
            emit('floor_runtime_selected',{'runtime':'17.0.0','xcode':label,'installed_before_attempt':True})
            native_debug(source,root,gate,identifier,env,'debug-floor','17.0.0',label);return
    require(candidates,'no supported Xcode installed for runtime attempt')
    free=shutil.disk_usage(root).free
    emit('floor_download_preflight',{'free_bytes':free,'minimum_free_bytes':MIN_FREE,'runtime':'17.0','official_download_only':True})
    if free<MIN_FREE:
        emit('floor_unavailable',{'runtime':'17.0','reason':'insufficient_conservative_disk_budget','download_attempted':False})
        raise QualificationError('no installed iOS 17.0 simulator and insufficient disk budget for official runtime package')
    # The version-specific command is not available in every supported Xcode.
    capable=[]
    for index,(version,label,env) in enumerate(candidates):
        help_log=root/f'download-help-{index}.log'
        call(['xcodebuild','-help'],source,env,help_log,timeout=30)
        help_text=read(help_log)
        if '-downloadPlatform' in help_text and '-buildVersion' in help_text:
            capable.append((version,label,env))
    emit('floor_download_capability',{'capable_xcode_versions':sorted({x[1] for x in capable})})
    require(capable,'no installed Xcode advertises version-specific runtime download')
    version,label,env=max(capable,key=lambda x:x[0])
    log=root/'download.log'
    status=call(['xcodebuild','-downloadPlatform','iOS','-buildVersion','17.0'],source,env,log,timeout=420)
    emit('floor_download_result',{'runtime':'17.0','xcode':label,'exit':status,'disk_space_error':'no space' in read(log).lower(),'unavailable_error':'not available' in read(log).lower()})
    require(status==0,'official iOS 17.0 runtime download did not complete')
    identifier=destination(source,root,env,gate,'post-download')
    if not identifier:
        runtime_log=root/'runtime-list.json'
        require(call(['xcrun','simctl','list','runtimes','-j'],source,env,runtime_log,timeout=30)==0,'runtime inventory failed')
        runtimes=json.loads(read(runtime_log)).get('runtimes',[])
        runtime_id='com.apple.CoreSimulator.SimRuntime.iOS-17-0'
        require(any(x.get('identifier')==runtime_id and x.get('isAvailable') is True for x in runtimes),'download did not install available exact 17.0 runtime')
        require(call(['xcrun','simctl','create','TimeTrace QA iPhone','com.apple.CoreSimulator.SimDeviceType.iPhone-15',runtime_id],source,env,root/'create-device.log',timeout=60)==0,'could not create isolated iOS 17.0 device')
        identifier=destination(source,root,env,gate,'post-create')
    require(identifier is not None,'exact iOS 17.0 device rejected by approved selector')
    emit('floor_runtime_selected',{'runtime':'17.0.0','xcode':label,'installed_before_attempt':False})
    native_debug(source,root,gate,identifier,env,'debug-floor','17.0.0',label)

if __name__=='__main__':
    try: main()
    except QualificationError as exc:
        print('FLOOR_QUALIFICATION_FAIL:',str(exc),file=sys.stderr,flush=True);sys.exit(1)
    except Exception:
        print('FLOOR_QUALIFICATION_FAIL: unexpected local harness/tool error',file=sys.stderr,flush=True);sys.exit(1)
