"""Replay complete independently recorded formal episodes in an isolated native stage. No training output."""
from contextlib import ExitStack
import json
import time

import numpy as np

from runtime.batched_joints import JointBatch, RigidBatch
from runtime.records import read_array, validate_publication


def archive_readers(io, lanes, native_roots, rigid_type, origins):
    joints = {}
    bodies = {}
    for name, spec in io['streams'].items():
        src = spec['source']
        reader, path = src['reader'], src['path']
        if reader in ('rigid_pose', 'rigid_velocity'):
            bodies[path] = [lane+path[len('/World'):] for lane in lanes]
        elif reader in ('joint_positions', 'joint_velocities', 'joint_position_targets'):
            view, roots = native_roots[path]
            joints[name] = JointBatch(view, roots, src['joints'])
        else:
            raise ValueError('unsupported archive reader: '+reader)
    view = rigid_type([p for paths in bodies.values() for p in paths], reset_xform_op_properties=False)
    batch = RigidBatch(view, bodies, origins)
    def observe(names):
        readers = {io['streams'][name]['source']['reader'] for name in names}
        rigid = batch.read('rigid_pose' in readers, 'rigid_velocity' in readers)
        result = {}
        for name in names:
            src = io['streams'][name]['source']
            result[name] = joints[name].read(src['reader']) if name in joints else rigid[src['reader'],src['path']]
        return result
    return observe


def replay(root, project, revision, episodes, io, manager, batches, observe):
    start = manager.get_num_physics_steps()
    substeps = io['clock']['physicsRateHz']//io['clock']['controlRateHz']
    lengths, checks, directories = [], [], []
    with ExitStack() as files:
        sources = []
        for episode in episodes:
            directory = root/'projects'/project/'episodes'/episode
            record = json.loads((directory/'records.json').read_bytes())
            manifest = json.loads((directory/'manifest.json').read_bytes())
            validate_publication(manifest, root)
            if manifest['revision'] != revision or record['io'] != io:
                raise ValueError('archive inputs differ in frozen revision or stream declaration')
            directories.append(directory)
            lengths.append(record['committedCycles'])
            sources.append(files.enter_context((directory/'transitions.jsonl').open('rb')))
            checks.append(dict(episode=episode,behavior=manifest.get('controllerDigest'),cycles=0,
                numericComparisons=0,maxError={},poseErrors={},originalExecutionStatus=manifest['executionStatus']))
        began = time.monotonic()
        for cycle in range(max(lengths)):
            active = {i: json.loads(stream.readline()) for i,stream in enumerate(sources) if cycle<lengths[i]}
            for name, port in io['ports'].items():
                selected = [i for i,row in active.items() if name in row['targetAction']]
                if not selected:continue
                goals = np.asarray([active[i]['targetAction'][name] for i in selected],dtype=port['dtype'])
                actual = batches[name].write(port['source']['primitive'], goals, lanes=selected)
                for i,got in zip(selected,actual,strict=True):
                    np.testing.assert_array_equal(got, active[i]['executedAction'][name])
            for tick in range(substeps):
                manager.step(steps=1,update_fabric=False)
                current = manager.get_num_physics_steps()-start
                if current!=cycle*substeps+tick+1:raise ValueError('native physics tick differs from replay')
                states = {i:[row['physicalSamples'][tick]] for i,row in active.items()}
                if tick==substeps-1:
                    for i,row in active.items():states[i].append(row['truthAfter'])
                due = {name for entries in states.values() for state in entries for name in state['streams']
                       if state['streamStatus'][name].get('physicsStep')==current}
                actual = observe(due) if due else {}
                for i,entries in states.items():
                    for state in entries:
                        if state['physicsStep']!=current:raise ValueError('reference tick differs')
                        for name, expected in state['streams'].items():
                            if state['streamStatus'][name].get('physicsStep')!=current:continue
                            reference = read_array(directories[i],expected) if isinstance(expected,dict) else np.asarray(expected)
                            delta = float(np.max(np.abs(actual[name][i]-reference)))
                            check = checks[i]
                            check['numericComparisons']+=1
                            check['maxError'][name] = max(delta,check['maxError'].get(name,0.))
                            if io['streams'][name]['source']['reader']=='rigid_pose':
                                value = actual[name][i]
                                dist = float(np.linalg.norm(value[:3]-reference[:3]))
                                a,b = np.asarray(value[3:],dtype=float),np.asarray(reference[3:],dtype=float)
                                cosine = abs(np.dot(a,b))/(np.linalg.norm(a)*np.linalg.norm(b))
                                angle = float(2*np.arccos(np.clip(cosine,0.,1.)))
                                worst = check['poseErrors'].setdefault(name,dict(metres=0.,radians=0.))
                                worst.update(metres=max(worst['metres'],dist),radians=max(worst['radians'],angle))
            for i in active:checks[i]['cycles']+=1
        if any(s.tell()!=json.loads((directory/'records.json').read_bytes())['committedBytes']
               for directory,s in zip(directories,sources,strict=True)):
            raise ValueError('replay did not consume the complete committed raw prefix')
    return dict(scope='archived actions on new physical clones, numeric comparison only; no new demonstrations',
                lanes=len(episodes),seconds=time.monotonic()-began,perLane=checks,physicalTicks=manager.get_num_physics_steps()-start)
