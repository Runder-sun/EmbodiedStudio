"""Independent CPU processes author and reread the measured native initial state.

Only measured initial joint state/drive targets and Cube pose/velocities are
written. Root geometry, material, scale, instance/reference data remain protected.
This helper starts no SDK/Kit and cannot certify a physical or material gate.
"""
import argparse
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import traceback

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom

JOINT_NAMES = [f'panda_joint{i}' for i in range(1, 8)] + ['panda_finger_joint1', 'panda_finger_joint2']
DRIVE_NAMES = JOINT_NAMES[:8]
LINK_PATHS = [f'/World/franka/panda_link{i}' for i in range(8)] + [
    '/World/franka/panda_hand', '/World/franka/panda_leftfinger', '/World/franka/panda_rightfinger']
CUBE = '/World/cube'


def digest(path):
    return {'size': path.stat().st_size, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def save_json(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w') as stream:
        stream.write(json.dumps(value, indent=2, allow_nan=False) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def load_snapshot(path, exported):
    payload = json.loads(path.read_text())
    if (payload.get('before') != payload.get('after') or payload.get('fullStateExactlyUnchanged') is not True
            or payload.get('stageClosed') is not True):
        raise ValueError('Export must preserve one actual snapshot and close its SDK stage before CPU work')
    state = payload['before']
    for name, shape in [('jointPositions', (9,)), ('jointVelocities', (9,)), ('appliedTargets', (8,)), ('appliedVelocityTargets', (8,)),
                        ('linkPositions', (11, 3)), ('linkQuaternionsWxyz', (11, 4)), ('cubePosition', (3,)),
                        ('cubeQuaternionWxyz', (4,)), ('cubeLinearVelocity', (3,)), ('cubeAngularVelocity', (3,))]:
        values = np.asarray(state[name], dtype=float)
        if values.shape != shape or not np.isfinite(values).all():
            raise ValueError(f'Invalid measured snapshot field: {name}')
    if state['linkPaths'] != LINK_PATHS or [row['name'] for row in payload['jointSources']] != JOINT_NAMES:
        raise ValueError('Measured body/joint source order does not match the native nine-DOF contract')
    if len({row['path'] for row in payload['jointSources']}) != 9 or payload['actualDriveNames'] != DRIVE_NAMES:
        raise ValueError('Require nine unique joint paths and eight actual authored drives')
    if len(payload['nominalHome']) != 9 or len(payload['frozenMeshLinkRelative']) != 11:
        raise ValueError('Nominal target and the eleven source-relative meshes must remain independent')
    if payload['exportedUsd'].get('sha256') != digest(exported)['sha256'] or Path(payload['exportedUsd']['path']).resolve() != exported.resolve():
        raise ValueError('Exported root changed or differs from the measured snapshot source')
    for name, count in [('sourceRobotAssets', 45), ('rawSourceAssets', 44)]:
        if len(payload[name]) != count:
            raise ValueError(f'Incomplete immutable source asset hash set: {name}')
        for filename, expected in payload[name].items():
            if digest(Path(filename)) != expected:
                raise ValueError(f'Original raw/local source asset changed: {filename}')
    return payload


def pose_matrix(position, quaternion):
    q = np.asarray(quaternion, dtype=float)
    if not np.isfinite(q).all() or np.linalg.norm(q) < .5:
        raise ValueError('Invalid measured quaternion')
    w, x, y, z = q / np.linalg.norm(q)
    result = np.eye(4)
    result[:3, :3] = [[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                      [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
                      [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]]
    result[:3, 3] = position
    return result


def world(stage, path):
    prim = stage.GetPrimAtPath(path)
    if not prim or not prim.IsA(UsdGeom.Xformable):
        raise ValueError(f'Missing measured body or mesh: {path}')
    return np.asarray(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(0)).T


def body_and_mesh_audit(stage, payload):
    state, body_errors, mesh_errors = payload['before'], {}, {}
    for path, position, quaternion in zip(LINK_PATHS + [CUBE], state['linkPositions'] + [state['cubePosition']],
                                          state['linkQuaternionsWxyz'] + [state['cubeQuaternionWxyz']]):
        error = float(np.max(np.abs(world(stage, path) - pose_matrix(position, quaternion))))
        body_errors[path] = error
        if error > 1e-6:
            raise ValueError(f'Exported USD body pose differs from actual snapshot: {path}, matrix error={error}')
    visible = set()
    for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
        path = str(prim.GetPath())
        if path.startswith('/World/franka/') and prim.IsA(UsdGeom.Mesh) and UsdGeom.Imageable(prim).ComputeVisibility() != UsdGeom.Tokens.invisible:
            visible.add(path)
    if visible != set(payload['frozenMeshLinkRelative']):
        raise ValueError('Visible native mesh set changed')
    for path, expected in payload['frozenMeshLinkRelative'].items():
        link_path = '/'.join(path.split('/')[:4])
        relative = np.linalg.inv(world(stage, link_path)) @ world(stage, path)
        error = float(np.max(np.abs(relative - np.asarray(expected))))
        mesh_errors[path] = error
        if error > 1e-6:
            raise ValueError(f'Original link-relative geometry changed: {path}')
    return {'bodyMaximumMatrixErrors': body_errors, 'meshLinkRelativeMaximumMatrixErrors': mesh_errors,
            'emptySession': bool(stage.GetSessionLayer().empty)}


def field_contract(stage, payload):
    fields, ignored = [], set()
    state = payload['before']
    for index, row in enumerate(payload['jointSources']):
        prim, angular = stage.GetPrimAtPath(row['path']), index < 7
        expected_type, axis = ('PhysicsRevoluteJoint', 'angular') if angular else ('PhysicsPrismaticJoint', 'linear')
        if not prim or prim.GetTypeName() != expected_type or prim.GetName() != row['name']:
            raise ValueError('Joint source is not the measured native joint')
        factor = 180 / math.pi if angular else 1
        for suffix, source in [('position', 'jointPositions'), ('velocity', 'jointVelocities')]:
            name = f'state:{axis}:physics:{suffix}'
            attribute = prim.GetAttribute(name)
            if not attribute or str(attribute.GetTypeName()) != 'float' or attribute.GetNumTimeSamples():
                raise ValueError(f'Require the original static joint state attribute: {row["path"]}.{name}')
            fields.append((row['path'], name, float(state[source][index])*factor, factor))
            ignored.add((row['path'], name))
        drives = [attribute.GetName() for attribute in prim.GetAttributes() if attribute.GetName().startswith('drive:')]
        if index < 8:
            for suffix, source in [('targetPosition', 'appliedTargets'), ('targetVelocity', 'appliedVelocityTargets')]:
                name = f'drive:{axis}:physics:{suffix}'
                attribute = prim.GetAttribute(name)
                if not attribute or str(attribute.GetTypeName()) != 'float' or attribute.GetNumTimeSamples():
                    raise ValueError('Existing actual drive target is missing or animated')
                fields.append((row['path'], name, float(state[source][index])*factor, factor))
                ignored.add((row['path'], name))
        elif drives:
            raise ValueError('Passive finger2 unexpectedly has an authored drive; never synthesize one')
    ignored.update((CUBE, name) for name in ['physics:velocity', 'physics:angularVelocity',
                                          'xformOp:translate', 'xformOp:orient', 'xformOpOrder'])
    return fields, ignored


def protected_digest(stage, ignored):
    def canonical(value):
        if isinstance(value, dict):
            return tuple((str(key), canonical(item)) for key, item in sorted(value.items()))
        if isinstance(value, (Sdf.TokenListOp, Sdf.StringListOp, Sdf.ReferenceListOp, Sdf.PayloadListOp, Sdf.PathListOp)):
            return (type(value).__name__, value.isExplicit, tuple(
                (name, tuple(canonical(item) for item in getattr(value, name))) for name in
                ('explicitItems', 'addedItems', 'prependedItems', 'appendedItems', 'deletedItems', 'orderedItems')))
        if isinstance(value, Sdf.Reference):
            return ('Reference', value.assetPath, str(value.primPath), value.layerOffset.offset,
                    value.layerOffset.scale, canonical(value.customData))
        if isinstance(value, Sdf.Payload):
            return ('Payload', value.assetPath, str(value.primPath), value.layerOffset.offset, value.layerOffset.scale)
        return repr(value)

    checksum = hashlib.sha256()
    checksum.update(repr(canonical(stage.GetPseudoRoot().GetAllMetadata())).encode())
    for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies()):
        path = str(prim.GetPath())
        metadata = dict(prim.GetAllMetadata())
        metadata.pop('specifier', None)
        for name in ('references', 'payload', 'inheritPaths', 'specializes', 'variantSelection', 'variantSetNames'):
            metadata[name] = prim.GetMetadata(name)
        checksum.update(repr((path, prim.GetTypeName(), prim.IsDefined(), prim.IsInstance(), prim.IsInstanceProxy(), canonical(metadata))).encode())
        for prop in sorted(prim.GetProperties(), key=lambda item: item.GetName()):
            if (path, prop.GetName()) in ignored:
                continue
            if isinstance(prop, Usd.Attribute):
                record = (prop.GetName(), str(prop.GetTypeName()), canonical(prop.GetAllMetadata()), prop.Get(),
                          prop.GetConnections(), [(time, prop.Get(time)) for time in prop.GetTimeSamples()])
            else:
                record = (prop.GetName(), canonical(prop.GetAllMetadata()), prop.GetTargets())
            checksum.update(repr(record).encode())
    return checksum.hexdigest()


def write_cube(stage, state):
    prim = stage.GetPrimAtPath(CUBE)
    xform = UsdGeom.Xformable(prim)
    names = [str(op.GetOpName()) for op in xform.GetOrderedXformOps()]
    if any(name not in ['xformOp:translate', 'xformOp:orient', 'xformOp:scale'] for name in names):
        raise ValueError('Unsupported Cube transform layout; do not normalize or strip original scale')
    if not np.allclose(world(stage, str(prim.GetParent().GetPath())), np.eye(4), atol=1e-12, rtol=0):
        raise ValueError('Known Cube fixture requires its original identity World parent')
    translation = prim.GetAttribute('xformOp:translate')
    if not translation or translation.GetNumTimeSamples():
        raise ValueError('Original Cube translation is missing or animated')
    translation.Set(Gf.Vec3d(*state['cubePosition']))
    orientation = prim.GetAttribute('xformOp:orient')
    if not orientation:
        orientation = xform.AddOrientOp(UsdGeom.XformOp.PrecisionDouble).GetAttr()
    if orientation.GetNumTimeSamples():
        raise ValueError('Animated Cube orientation cannot represent one immutable initial state')
    q = state['cubeQuaternionWxyz']
    value = Gf.Quatf(float(q[0]), Gf.Vec3f(*q[1:])) if str(orientation.GetTypeName()) == 'quatf' else Gf.Quatd(float(q[0]), Gf.Vec3d(*q[1:]))
    orientation.Set(value)
    for name, expected in [('physics:velocity', state['cubeLinearVelocity']),
                           ('physics:angularVelocity', np.rad2deg(state['cubeAngularVelocity']))]:
        attribute = prim.GetAttribute(name)
        if not attribute or str(attribute.GetTypeName()) != 'vector3f' or attribute.GetNumTimeSamples():
            raise ValueError('Original Cube velocity schema field is missing or animated')
        attribute.Set(Gf.Vec3f(*[float(value) for value in expected]))


def writer(args):
    payload = load_snapshot(args.snapshot_json, args.exported_usd)
    originals = {str(path): digest(path) for path in (args.exported_usd, args.snapshot_json)}
    forbidden = set(originals) | set(payload['sourceRobotAssets']) | set(payload['rawSourceAssets'])
    if str(args.frozen_usd.resolve()) in {str(Path(path).resolve()) for path in forbidden}:
        raise ValueError('Final root must not overwrite any original input/source asset')
    source = Usd.Stage.Open(str(args.exported_usd))
    if source is None or not source.GetSessionLayer().empty:
        raise ValueError('Exported root must open with an empty CPU session')
    pre = body_and_mesh_audit(source, payload)
    _, ignored = field_contract(source, payload)
    protected = protected_digest(source, ignored)
    if not source.GetRootLayer().Export(str(args.frozen_usd)):
        raise ValueError('Could not create the new final root')
    source = None
    gc.collect()
    stage = Usd.Stage.Open(str(args.frozen_usd))
    stage.SetEditTarget(stage.GetRootLayer())
    if stage.GetEditTarget().GetLayer() != stage.GetRootLayer() or not stage.GetSessionLayer().empty:
        raise ValueError('CPU authoring must target its new root layer with empty session')
    fields, ignored = field_contract(stage, payload)
    for path, name, value, _ in fields:
        if not stage.GetPrimAtPath(path).GetAttribute(name).Set(value):
            raise ValueError(f'Failed to author measured joint field: {path}.{name}')
    write_cube(stage, payload['before'])
    if protected_digest(stage, ignored) != protected:
        raise ValueError('Protected geometry/material/scale/instance/reference properties changed')
    body_and_mesh_audit(stage, payload)
    if not stage.GetRootLayer().Save():
        raise ValueError('New root Save failed')
    stage = None
    gc.collect()
    if any(digest(Path(path)) != expected for path, expected in originals.items()):
        raise ValueError('Original exported/snapshot inputs changed')
    load_snapshot(args.snapshot_json, args.exported_usd)
    report = {'scope': 'CPU measured initial-state authoring only', 'passed': True, 'pid': os.getpid(),
              'rootEditTarget': True, 'sessionEmpty': True, 'sourceInputs': originals, 'preWriteAudit': pre,
              'protectedPropertySha256': protected, 'finalRoot': digest(args.frozen_usd),
              'writtenFieldCount': len(fields)+4, 'measuredJointCount': 9, 'actualDriveCount': 8, 'positionTargetCount': 8, 'velocityTargetCount': 8,
              'velocityTargetProvenance': payload.get('velocityTargetProvenance', 'actual SDK snapshot getter'),
              'passiveFingerDriveCreated': False, 'nominalHomeUsedForAuthoring': False, 'fullGatePassed': False}
    save_json(args.phase_report, report)


def reader(args):
    payload = load_snapshot(args.snapshot_json, args.exported_usd)
    written = json.loads(args.writer_report.read_text())
    if written.get('passed') is not True or written['finalRoot'] != digest(args.frozen_usd):
        raise ValueError('Written final root is incomplete or changed before fresh reread')
    stage = Usd.Stage.Open(str(args.frozen_usd))
    if stage is None or not stage.GetSessionLayer().empty:
        raise ValueError('Fresh CPU reread is missing or has nonempty session')
    fields, ignored = field_contract(stage, payload)
    rows = []
    for path, name, expected, factor in fields:
        actual = float(stage.GetPrimAtPath(path).GetAttribute(name).Get())
        error = abs(actual-expected)/factor
        if not math.isfinite(actual) or error > 1e-6:
            raise ValueError(f'Reread measured state/target mismatch: {path}.{name}')
        rows.append({'path': path, 'attribute': name, 'actualUsdUnits': actual, 'expectedUsdUnits': expected,
                     'errorRuntimeUnits': error, 'usdToRuntimeDivisor': factor})
    cube = stage.GetPrimAtPath(CUBE)
    velocities = {}
    for name, expected, factor in [('physics:velocity', payload['before']['cubeLinearVelocity'], 1),
                                  ('physics:angularVelocity', payload['before']['cubeAngularVelocity'], 180/math.pi)]:
        actual = np.asarray(cube.GetAttribute(name).Get())/factor
        error = float(np.max(np.abs(actual-np.asarray(expected))))
        if error > 1e-6:
            raise ValueError('Fresh Cube velocity mismatch')
        velocities[name] = {'runtimeValue': actual.tolist(), 'expectedRuntimeValue': expected, 'maximumError': error}
    audit = body_and_mesh_audit(stage, payload)
    if protected_digest(stage, ignored) != written['protectedPropertySha256']:
        raise ValueError('Protected properties changed after fresh process reload')
    stage = None
    gc.collect()
    save_json(args.phase_report, {'scope': 'second fresh CPU process reread only', 'passed': True, 'pid': os.getpid(),
              'freshSessionEmpty': True, 'finalRoot': digest(args.frozen_usd), 'jointFields': rows,
              'cubeVelocities': velocities, 'bodyAndMeshAudit': audit, 'sourceInputsUnchanged': True,
              'protectedPropertiesUnchanged': True, 'passiveFingerDriveCreated': False, 'fullGatePassed': False})


def supervise(args):
    report = {'scope': 'offline measured initial-state write plus independent fresh reread; no SDK/Kit execution',
              'passed': False, 'fullGatePassed': False, 'supervisorPID': os.getpid(),
              'sourceSha256': digest(Path(__file__))['sha256'], 'processes': []}
    args.report_json.parent.mkdir(parents=True, exist_ok=True)
    args.frozen_usd.parent.mkdir(parents=True, exist_ok=True)
    writer_report = args.report_json.with_name(args.report_json.stem+'-writer.json')
    reader_report = args.report_json.with_name(args.report_json.stem+'-reader.json')
    try:
        for phase, output in [('write', writer_report), ('read', reader_report)]:
            command = [sys.executable, '-B', str(Path(__file__).resolve()), '--phase', phase,
                       '--exported-usd', str(args.exported_usd), '--snapshot-json', str(args.snapshot_json),
                       '--frozen-usd', str(args.frozen_usd), '--phase-report', str(output),
                       '--writer-report', str(writer_report)]
            process = subprocess.run(command, text=True, capture_output=True, timeout=180)
            log = args.report_json.with_name(args.report_json.stem+'-'+phase+'.log')
            log.write_text(process.stdout+process.stderr)
            report['processes'].append({'phase': phase, 'returncode': process.returncode, 'log': str(log)})
            if process.returncode != 0:
                raise ValueError(f'CPU {phase} process failed; see {log}')
            report[phase] = json.loads(output.read_text())
        if len({report['supervisorPID'], report['write']['pid'], report['read']['pid']}) != 3:
            raise ValueError('Writer and verifier must be distinct fresh CPU processes')
        report.update(passed=True, finalRoot={'path': str(args.frozen_usd), **digest(args.frozen_usd)},
                      snapshot={'path': str(args.snapshot_json), **digest(args.snapshot_json)})
    except BaseException:
        report['failure'] = traceback.format_exc()
    save_json(args.report_json, report)
    print(json.dumps({'passed': report['passed'], 'scope': report['scope'], 'report': str(args.report_json)}))
    return 0 if report['passed'] else 7


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exported-usd', type=Path, required=True)
    parser.add_argument('--snapshot-json', type=Path, required=True)
    parser.add_argument('--frozen-usd', type=Path, required=True)
    parser.add_argument('--report-json', type=Path)
    parser.add_argument('--phase', choices=['write', 'read'])
    parser.add_argument('--phase-report', type=Path)
    parser.add_argument('--writer-report', type=Path)
    args = parser.parse_args()
    if 'isaacsim' in sys.modules or any(name.startswith('omni.kit') for name in sys.modules):
        raise SystemExit('CPU helper must not import Kit')
    if args.phase:
        writer(args) if args.phase == 'write' else reader(args)
    else:
        if args.report_json is None:
            parser.error('--report-json is required for the supervisor')
        raise SystemExit(supervise(args))
