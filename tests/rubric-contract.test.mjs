// SYSTEM_VERIFICATION_ONLY: CPU contracts, never physical execution evidence.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import test from 'node:test';

const root = fileURLToPath(new URL('../', import.meta.url));
const python = process.env.PYTHON || 'python3';

test('rubric guidance protects both sides of task fidelity', () => {
  const files = ['SKILL.md', 'references/api.md', 'references/demonstrations.md'];
  const documents = files.map(file => readFileSync(new URL(
    '../skills/scene-generation/' + file, import.meta.url), 'utf8'));
  const [skill, api, demonstrations] = documents;
  assert.match(skill, /false positive/);
  assert.match(skill, /false negative/);
  assert.match(api, /false positive/);
  assert.match(api, /false negative/);
  assert.match(demonstrations, /actual execution/);
  assert.match(demonstrations, /false negative/);
  for (const token of ['runtime.rubric_helpers', 'runtimeContext', 'rubric-audit']) {
    assert.ok(documents.join('\n').includes(token), 'Missing public contract: ' + token);
  }
  for (const document of documents) {
    assert.match(document, /rubric-audit/);
  }
});

const fixture = String.raw`
from copy import deepcopy
import dataclasses
import hashlib
import json
import math
from pathlib import Path
import random
import sys
import tempfile
from unittest.mock import patch

import numpy as np
from runtime import records, worker
from runtime.scene import Task

TARGET = '/World/target'
BOWL = '/World/bowl'
FINGER = '/World/Robots/panda/left_finger'
BRUSH = '/World/brush'
TABLE = '/World/table'
DEBRIS = ['/World/debris_'+str(i) for i in range(3)]

def stream(reader, shape, dtype='float64', **extra):
    return dict(source={'reader': reader, 'path': TARGET}, dtype=dtype, shape=shape,
                units='fixture', frame='world', origin='native_output', rateHz=20,
                visibleToPolicy=False, required=True, **extra)

def io_with_paths(paths):
    contact = stream('contact_report', [None, 13], 'uint64', actorPaths=paths)
    contact['source'] = {'reader':'contact_report', 'path':'/World/PhysicsScene',
                         'actors':paths, 'field':'headers'}
    return {'schema':'sceneagent-native-io-v1', 'clock':{'physicsRateHz':20,'controlRateHz':20},
            'ports':{}, 'streams':{
                'pose':stream('rigid_pose',[7]),
                'velocity':stream('rigid_velocity',[6]),
                'contacts_headers':contact}}

def header(paths, a, b):
    i, j = paths.index(a), paths.index(b)
    return [0, 100+i, 100+j, 100+i, 100+j, 0, 0, 0, 1, i, j, i, j]

def snapshot(step, paths, pairs=(), x=0., angle=0., angular_speed=0.):
    t = step/20
    base = {'time':t,'simulationTime':1+t,'timeOrigin':1.,
            'physicsStep':step,'stageId':'cpu-contract','streams':{},'streamStatus':{},'cameraFrames':{}}
    truth = deepcopy(base)
    truth['streams'] = {
        'pose':[x,0.,.1,math.cos(angle/2),math.sin(angle/2),0.,0.],
        'velocity':[0.,0.,0.,angular_speed,0.,0.],
        'contacts_headers':np.asarray([header(paths,*pair) for pair in pairs],dtype=np.uint64).reshape(-1,13)}
    return {'observation':base,'truth':truth}

def run(source, io, frames, context=None):
    task = Task('contract', instruction='SYSTEM_VERIFICATION_ONLY', bindings={'target':'target'},
                parameters={}, rubric={'sourceRef':'rubrics.py','helperRefs':[]})
    selected = {'sourceRef':'rubrics.py','sourceDigest':hashlib.sha256(source.encode()).hexdigest(),
                'helperDigests':{}, 'sourceFiles':{'rubrics.py':source}}
    command = [sys.executable,'-B','-c','from runtime.worker import rubric_entry; rubric_entry()']
    with tempfile.TemporaryDirectory() as directory, patch.object(worker,'controller_command',return_value=command):
        session = worker.RubricSession(task, selected, record_root=directory)
        options = {'rubric_context':context} if context is not None else {}
        recorder = records.Recorder(directory,io=io,task=dataclasses.asdict(task),**options)
        try:
            grades = [recorder.begin(frames[0],session)]
            for before, after in zip(frames,frames[1:]):
                recorder.commit(before['observation'],{}, {},after['observation'],1,
                                truth_before=before['truth'],truth_after=after['truth'])
                grades.append(recorder.last_result)
        finally:
            recorder.close('completed')
            session.close()
        rows,index,tail = records.read_transitions(directory)
        assert not tail
        assert len(rows)==len(frames)-1
        assert index['initialRubric']['scoreStatus']=='available',index['initialRubric']
        assert all(r['scoreStatus']=='available' for r in rows),rows
        if context is not None:
            assert index['rubricContext']==context
            assert records.reset_facts(index['initialSnapshot'],context)['runtimeContext']==context
            assert all(records.cycle_facts(r,context)['runtimeContext']==context for r in rows)
        else:
            assert 'rubricContext' not in index
            assert records.reset_facts(index['initialSnapshot'])==index['initialRubric']['facts']
            assert all(records.cycle_facts(r)==r['facts'] for r in rows)
        rebuilt = worker.recompute_rubric(task,selected,directory,io=io)
        assert rebuilt['scoreStatus']=='available',rebuilt
        assert rebuilt['result']==grades[-1]==index['lastResult'],rebuilt
        assert rebuilt['updateCount']==len(rows),rebuilt
    return grades
`;

function runPython(code) {
  const result = spawnSync(python, ['-B', '-c', fixture + '\n' + code], {
    cwd: root, encoding: 'utf8', timeout: 90000,
    env: { ...process.env, PYTHONDONTWRITEBYTECODE: '1' }, maxBuffer: 4 * 1024 * 1024,
  });
  assert.ifError(result.error);
  assert.equal(result.status, 0, result.stdout + '\n' + result.stderr);
}

test('fixture A: settled chatter passes and slow pose drift fails', () => {
  runPython(String.raw`
source = """
from runtime.rubric_helpers import update_pose_window
def evaluate(task, facts, state):
    truth = facts['initialSnapshot']['truth'] if facts['phase']=='reset' else facts['truthAfter']
    window, drift = update_pose_window(state,truth['time'],{'target':truth['streams']['pose']},.6)
    success = (drift['durationS']>=.6-1e-9 and drift['maxTranslationM']<.002 and
               drift['maxRotationRad']<.02)
    return {'state':window,'result':{'success':success,'terminated':False,'reward':None,'details':drift}}
"""
rng = random.Random(20261126)
paths = [TARGET,BOWL]
seated = [snapshot(i,paths,[(TARGET,BOWL)],x=.0007*math.sin(i),angle=.008*math.sin(i),
                   angular_speed=rng.uniform(.15,.28)*(-1)**i) for i in range(13)]
drift = [snapshot(i,paths,[(TARGET,BOWL)],x=.0003*i,angle=.0025*i,
                  angular_speed=.04) for i in range(13)]
assert run(source,io_with_paths(paths),seated)[-1]['success'] is True
assert run(source,io_with_paths(paths),drift)[-1]['success'] is False
`);
});

test('fixture B: contact chain admits debris but excludes teleport and table paths', () => {
  runPython(String.raw`
source = """
from runtime.rubric_helpers import contact_pairs, contact_connected_components, resolve_contact_paths
def evaluate(task, facts, state):
    truth = facts['initialSnapshot']['truth'] if facts['phase']=='reset' else facts['truthAfter']
    paths = resolve_contact_paths(facts,stream_name='contacts_headers')
    debris = {'/World/debris_'+str(i) for i in range(3)}
    reached = contact_connected_components(contact_pairs(truth,paths),{'/World/brush'},allowed=debris)
    seen = set(state or []) | (reached & debris)
    success = seen==debris and all(truth['streams'][d.rsplit('/',1)[-1]+'_pose'][0]>.05 for d in debris)
    return {'state':sorted(seen),'result':{'success':success,'terminated':False,'reward':None,'details':{}}}
"""
paths = [BRUSH,TABLE,*DEBRIS]
io = io_with_paths(paths)
for d in DEBRIS:
    name = d.rsplit('/',1)[-1]+'_pose'
    io['streams'][name] = stream('rigid_pose',[7])
    io['streams'][name]['source']['path'] = d
context = worker.build_rubric_context({'compiled':{'bindings':{'objectPaths':{}}}},io)
chain = [(BRUSH,DEBRIS[0]),(DEBRIS[0],DEBRIS[1]),(DEBRIS[1],DEBRIS[2])]
table = [(BRUSH,TABLE),*( (TABLE,d) for d in DEBRIS)]
for pairs, expected in ((chain,True),([],False),(table,False)):
    positions = [0.,.03,.06] if pairs else [0.,0.,.06]
    frames = [snapshot(i,paths,pairs if i==1 else [],x=x) for i,x in enumerate(positions)]
    for i,frame in enumerate(frames):
        for j,d in enumerate(DEBRIS):
            frame['truth']['streams'][d.rsplit('/',1)[-1]+'_pose'] = [positions[i],.02*j,.1,1.,0.,0.,0.]
    assert run(source,io,frames,context)[-1]['success'] is expected
`);
});

test('fixture C: installed robot contact paths distinguish held and released targets', () => {
  runPython(String.raw`
source = """
from runtime.rubric_helpers import contact_pairs, resolve_contact_paths, has_external_contact, update_pose_window
import math
def evaluate(task, facts, state):
    context = facts['runtimeContext']
    truth = facts['initialSnapshot']['truth'] if facts['phase']=='reset' else facts['truthAfter']
    paths = resolve_contact_paths(facts,stream_name='contacts_headers')
    assert '/World/Robots/panda/left_finger' in paths
    pairs = contact_pairs(truth,paths)
    held = has_external_contact(pairs,{'/World/target'},context['agentActorPaths'])
    supported = any({p['actor0'],p['actor1']}=={'/World/target','/World/bowl'} for p in pairs)
    target = truth['streams']['pose']
    separated = math.dist(target[:3],truth['streams']['finger_pose'][:3])>.1
    window, drift = update_pose_window(state,truth['time'],{'target':target},.6,
                                       active=not held and separated and supported)
    stable = drift['durationS']>=.6-1e-9 and drift['maxTranslationM']<.002 and drift['maxRotationRad']<.02
    success = not held and separated and supported and stable
    return {'state':window,'result':{'success':success,'terminated':False,'reward':None,
                                     'details':{'externalContact':held,'supported':supported,'separated':separated}}}
"""
base = {'compiled':{'bindings':{'objectPaths':{'target':TARGET,'bowl':BOWL}}}}
base_context = worker.build_rubric_context(base,io_with_paths([TARGET,BOWL]))
assert not base_context['agentActorPaths'] and not base_context['hasInstalledAgent']
installed = deepcopy(base)
installed['_robotSetup'] = {'robots':[{'id':'panda','primPath':'/World/Robots/panda'}]}
paths = [TARGET,BOWL,FINGER]
io = io_with_paths(paths)
io['streams']['finger_pose'] = stream('rigid_pose',[7])
io['streams']['finger_pose']['source']['path'] = FINGER
context = worker.build_rubric_context(installed,io)
assert context['contactActorPaths']['contacts_headers']==paths
assert context['agentActorPaths']==[FINGER] and context['hasInstalledAgent']
frames = []
for i in range(26):
    held = i<13
    pairs = [(TARGET,BOWL),(TARGET,FINGER)] if held else [(TARGET,BOWL)]
    frame = snapshot(i,paths,pairs)
    frame['truth']['streams']['finger_pose'] = [.01 if held else .2,0.,.1,1.,0.,0.,0.]
    frames.append(frame)
grades = run(source,io,frames,context)
assert [g['success'] for g in grades]==[False]*25+[True],grades
assert [g['details']['externalContact'] for g in grades]==[True]*13+[False]*13,grades
assert [g['details']['separated'] for g in grades]==[False]*13+[True]*13,grades
`);
});

test('fixture D: legacy record facts remain compatible with offline recomputation', () => {
  runPython(String.raw`
source = """
def evaluate(task, facts, state):
    assert 'runtimeContext' not in facts
    count = 0 if state is None else state['count']+1
    return {'state':{'count':count},'result':{'success':count>=2,'terminated':False,
                                             'reward':float(count),'details':{}}}
"""
paths = [TARGET,BOWL]
grades = run(source,io_with_paths(paths),[snapshot(i,paths) for i in range(3)])
assert [g['success'] for g in grades]==[False,False,True],grades
`);
});
