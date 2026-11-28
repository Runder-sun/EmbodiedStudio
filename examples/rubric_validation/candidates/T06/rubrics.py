"""Truth-only evaluation of T06: hang a mug by its handle."""
import math
import re

import numpy as np

from runtime.rubric_helpers import (
    truth_snapshot, load_array, quat_angle_rad, update_pose_window,
    resolve_contact_paths, external_agent_paths, contact_pairs, has_external_contact,
)

# Frozen geometry and identity data, exported from input.json.
DEFAULTS = {'objectPaths': {'mug': '/World/Mug',
                 'rack': '/World/Rack',
                 'studio_ground': '/World/objects/o_73747564696f5f67726f756e64',
                 'table': '/World/Table',
                 'target_hook': '/World/Rack/Hook1Seg4'},
 'bindings': {'hook': 'target_hook', 'mug': 'mug', 'rack': 'rack', 'table': 'table'},
 'contactActorPaths': ['/World/Mug',
                       '/World/Mug/collision/model',
                       '/World/Rack',
                       '/World/Rack/Base',
                       '/World/Rack/BaseEdge0',
                       '/World/Rack/BaseEdge1',
                       '/World/Rack/Collar0',
                       '/World/Rack/Collar1',
                       '/World/Rack/Foot0',
                       '/World/Rack/Foot1',
                       '/World/Rack/Foot2',
                       '/World/Rack/Foot3',
                       '/World/Rack/Hook0Blend0',
                       '/World/Rack/Hook0Blend1',
                       '/World/Rack/Hook0Blend10',
                       '/World/Rack/Hook0Blend11',
                       '/World/Rack/Hook0Blend12',
                       '/World/Rack/Hook0Blend13',
                       '/World/Rack/Hook0Blend2',
                       '/World/Rack/Hook0Blend3',
                       '/World/Rack/Hook0Blend4',
                       '/World/Rack/Hook0Blend5',
                       '/World/Rack/Hook0Blend6',
                       '/World/Rack/Hook0Blend7',
                       '/World/Rack/Hook0Blend8',
                       '/World/Rack/Hook0Blend9',
                       '/World/Rack/Hook0Mount',
                       '/World/Rack/Hook0Seg0',
                       '/World/Rack/Hook0Seg1',
                       '/World/Rack/Hook0Seg10',
                       '/World/Rack/Hook0Seg11',
                       '/World/Rack/Hook0Seg12',
                       '/World/Rack/Hook0Seg13',
                       '/World/Rack/Hook0Seg2',
                       '/World/Rack/Hook0Seg3',
                       '/World/Rack/Hook0Seg4',
                       '/World/Rack/Hook0Seg5',
                       '/World/Rack/Hook0Seg6',
                       '/World/Rack/Hook0Seg7',
                       '/World/Rack/Hook0Seg8',
                       '/World/Rack/Hook0Seg9',
                       '/World/Rack/Hook1Blend0',
                       '/World/Rack/Hook1Blend1',
                       '/World/Rack/Hook1Blend10',
                       '/World/Rack/Hook1Blend11',
                       '/World/Rack/Hook1Blend12',
                       '/World/Rack/Hook1Blend13',
                       '/World/Rack/Hook1Blend2',
                       '/World/Rack/Hook1Blend3',
                       '/World/Rack/Hook1Blend4',
                       '/World/Rack/Hook1Blend5',
                       '/World/Rack/Hook1Blend6',
                       '/World/Rack/Hook1Blend7',
                       '/World/Rack/Hook1Blend8',
                       '/World/Rack/Hook1Blend9',
                       '/World/Rack/Hook1Mount',
                       '/World/Rack/Hook1Seg0',
                       '/World/Rack/Hook1Seg1',
                       '/World/Rack/Hook1Seg10',
                       '/World/Rack/Hook1Seg11',
                       '/World/Rack/Hook1Seg12',
                       '/World/Rack/Hook1Seg13',
                       '/World/Rack/Hook1Seg2',
                       '/World/Rack/Hook1Seg3',
                       '/World/Rack/Hook1Seg4',
                       '/World/Rack/Hook1Seg5',
                       '/World/Rack/Hook1Seg6',
                       '/World/Rack/Hook1Seg7',
                       '/World/Rack/Hook1Seg8',
                       '/World/Rack/Hook1Seg9',
                       '/World/Rack/Hook2Blend0',
                       '/World/Rack/Hook2Blend1',
                       '/World/Rack/Hook2Blend10',
                       '/World/Rack/Hook2Blend11',
                       '/World/Rack/Hook2Blend12',
                       '/World/Rack/Hook2Blend13',
                       '/World/Rack/Hook2Blend2',
                       '/World/Rack/Hook2Blend3',
                       '/World/Rack/Hook2Blend4',
                       '/World/Rack/Hook2Blend5',
                       '/World/Rack/Hook2Blend6',
                       '/World/Rack/Hook2Blend7',
                       '/World/Rack/Hook2Blend8',
                       '/World/Rack/Hook2Blend9',
                       '/World/Rack/Hook2Mount',
                       '/World/Rack/Hook2Seg0',
                       '/World/Rack/Hook2Seg1',
                       '/World/Rack/Hook2Seg10',
                       '/World/Rack/Hook2Seg11',
                       '/World/Rack/Hook2Seg12',
                       '/World/Rack/Hook2Seg13',
                       '/World/Rack/Hook2Seg2',
                       '/World/Rack/Hook2Seg3',
                       '/World/Rack/Hook2Seg4',
                       '/World/Rack/Hook2Seg5',
                       '/World/Rack/Hook2Seg6',
                       '/World/Rack/Hook2Seg7',
                       '/World/Rack/Hook2Seg8',
                       '/World/Rack/Hook2Seg9',
                       '/World/Rack/Rail',
                       '/World/Rack/TopJoint0',
                       '/World/Rack/TopJoint1',
                       '/World/Rack/Upright0',
                       '/World/Rack/Upright1',
                       '/World/Table/E_body_2',
                       '/World/Table/E_body_2/P_187804ab40893cd9',
                       '/World/Table/E_body_2/P_2860db28ad668cd9',
                       '/World/Table/E_button1_9',
                       '/World/Table/E_button1_9/P_13949d6091c90cd9',
                       '/World/Table/E_button1_9/P_ef41cdbfcb090cd9',
                       '/World/Table/E_button2_10',
                       '/World/Table/E_button2_10/P_b2f89137db3d0cd9',
                       '/World/Table/E_button2_10/P_f8e7dcb900c70cd9',
                       '/World/Table/E_button3_8',
                       '/World/Table/E_button3_8/P_7248679c31c10cd9',
                       '/World/Table/E_button_1',
                       '/World/Table/E_button_1/P_5ce2db7c3fc90cd9',
                       '/World/Table/E_button_1/P_ab216331d4725fc',
                       '/World/Table/E_leg_3',
                       '/World/Table/E_leg_3/P_cb91a8c3d2a239d9',
                       '/World/Table/E_table_4',
                       '/World/Table/E_table_4/E_part1_7/P_384b798797996cd9',
                       '/World/Table/E_table_4/E_part1_7/P_4f2dfe01d7a24cd9',
                       '/World/Table/E_table_4/E_part2_5/P_73aff5dee3a90cd9',
                       '/World/Table/E_table_4/E_part3_6/P_bdf7c28213490cd9',
                       '/World/objects/o_73747564696f5f67726f756e64/collision'],
 'geometry': {'mug': {'initialPose': [-0.25, -0.18, 0.7846000000000001, 1.0, 0.0, 0.0, 0.0],
                      'localMax': [0.05995556, 0.047304936, 0.040968519],
                      'localMin': [-0.060044438, -0.047195062, -0.041031484],
                      'path': '/World/Mug'},
              'rack': {'initialPose': [0.27, 0.1, 0.74355, 1.0, 0.0, 0.0, 0.0],
                       'localMax': [0.239, 0.115000002, 0.351],
                       'localMin': [-0.239, -0.115000002, 0.001],
                       'path': '/World/Rack'},
              'studio_ground': {'initialPose': [0.0, 0.0, -0.015, 1.0, 0.0, 0.0, 0.0],
                                'localMax': [1.299999952, 1.0, 0.015],
                                'localMin': [-1.299999952, -1.0, -0.015],
                                'path': '/World/objects/o_73747564696f5f67726f756e64'},
              'table': {'initialPose': [0.092014, 0.145367, 0.0, 1.0, 0.0, 0.0, 0.0],
                        'localMax': [0.77886683, 0.26461137, 0.743542597],
                        'localMin': [-0.96289463, -0.554976285, 0.0],
                        'path': '/World/Table'},
              'target_hook': {'initialPose': [0.27,
                                              0.08,
                                              1.05155,
                                              0.7071067690849305,
                                              0.7071067932881644,
                                              0.0,
                                              0.0],
                              'localMax': [0.0035, 0.0035, 0.015],
                              'localMin': [-0.0035, -0.0035, -0.015],
                              'path': '/World/Rack/Hook1Seg4'}},
 'handleBounds': {'localMin': [0.048950236, -0.006600324, -0.017876433],
                  'localMax': [0.05995556, 0.006538027, 0.028227163],
                  'bodyMaxX': 0.028738875},
 'clock': {'controlRateHz': 30, 'physicsRateHz': 240}}


def _under(path, root):
    return path is not None and (path == root or path.startswith(root + '/'))


def _rotation(q):
    q = np.asarray(q, dtype=float)
    q = q / np.linalg.norm(q)
    w, x, y, z = q
    return np.array([
        [1 - 2*(y*y + z*z), 2*(x*y - w*z), 2*(x*z + w*y)],
        [2*(x*y + w*z), 1 - 2*(x*x + z*z), 2*(y*z - w*x)],
        [2*(x*z - w*y), 2*(y*z + w*x), 1 - 2*(x*x + y*y)],
    ])


def _vector(streams, name, size):
    if name not in streams or streams[name] is None:
        return None
    try:
        value = load_array(streams[name]).astype(float)
    except (OSError, ValueError, TypeError):
        return None
    if value.shape != (size,) or not np.isfinite(value).all():
        return None
    if size == 7 and not np.any(value[3:]):
        return None
    return value


def _bottom(pose, bounds):
    # Lowest corner of the frozen local bounding box after rotation.
    vertical = _rotation(pose[3:])[2]
    return float(pose[2] + sum(vertical * np.where(
        vertical >= 0, bounds['localMin'], bounds['localMax'])))


def _hook_name(path, rack_path):
    if not _under(path, rack_path):
        return None
    match = re.match(r'Hook(\d+)(?:Seg|Blend)\d+(?:/|$)', path[len(rack_path)+1:])
    return match.group(1) if match else None


def _support(pair, mug, rack, params):
    paths, geometry = params['objectPaths'], params['geometry']
    mug_path, rack_path = paths['mug'], paths['rack']
    for side, other in ((0, 1), (1, 0)):
        if any(_under(pair[key], mug_path) for key in (f'actor{side}', f'collider{side}')):
            hook_path = next((pair[key] for key in (f'collider{other}', f'actor{other}')
                              if _hook_name(pair[key], rack_path) is not None), None)
            if hook_path is not None:
                break
    else:
        return False
    points, impulses = pair['points'], pair['impulses']
    if points is None or impulses is None or not len(points):
        return None
    if not np.isfinite(points).all() or not np.isfinite(impulses).all():
        return None
    radius = geometry['target_hook']['localMax'][0]
    handle = params['handleBounds']
    lo, hi = np.asarray(handle['localMin']), np.asarray(handle['localMax'])
    # The hull's protruding +X lobe is the handle; the gap between that
    # lobe and the cup body is the opening.  Permit the connecting rim.
    rim_lo = np.array([handle['bodyMaxX'] - 2*radius, lo[1]-radius, lo[2]-radius])
    rim_hi = hi + radius
    opening_lo = np.array([handle['bodyMaxX'] - 2*radius, lo[1]-2*radius, lo[2]-radius])
    opening_hi = np.array([lo[0]+radius, hi[1]+2*radius, hi[2]+radius])
    mug_rot, rack_rot = _rotation(mug[3:]), _rotation(rack[3:])
    rack_bounds = geometry['rack']
    hook_initial = np.asarray(geometry['target_hook']['initialPose'])
    rack_initial = np.asarray(rack_bounds['initialPose'])
    initial_rot = _rotation(rack_initial[3:])
    hook_center = rack[:3] + rack_rot @ initial_rot.T @ (hook_initial[:3]-rack_initial[:3])
    hook_axis = rack_rot @ initial_rot.T @ _rotation(hook_initial[3:])[:, 2]
    half_length = geometry['target_hook']['localMax'][2]
    for point, impulse in zip(points, impulses):
        # A purely lateral impulse does not establish weight-bearing.
        # The stream does not identify the receiving side, so use magnitude.
        if abs(float(impulse[2])) <= 1e-9:
            continue
        local = mug_rot.T @ (point-mug[:3])
        # The loaded part of the handle must be above the mug centre.
        if point[2] - mug[2] <= radius or not np.all((rim_lo <= local) & (local <= rim_hi)):
            continue
        rack_local = rack_rot.T @ (point-rack[:3])
        if not (rack_bounds['localMin'][0]-radius <= rack_local[0] <= rack_bounds['localMax'][0]+radius
                and rack_bounds['localMin'][1]-radius <= rack_local[1] <= rack_bounds['localMax'][1]+radius
                and rack_local[2] >= (hook_initial[2]-rack_initial[2]) - (hi[2]-lo[2])
                and rack_local[2] <= rack_bounds['localMax'][2]+radius):
            continue
        # Only the bound segment has exact frozen pose data.  For the other
        # available hook segments use the reported collision and handle rim.
        if _under(hook_path, paths['target_hook']):
            along = np.clip(np.dot(point-hook_center, hook_axis), -half_length, half_length)
            pin = hook_center + along*hook_axis
            if np.linalg.norm(point-pin) > 2*radius + 0.004:
                continue
        else:
            pin = point - np.array([0., 0., radius])
        pin_local = mug_rot.T @ (pin-mug[:3])
        if np.all((opening_lo <= pin_local) & (pin_local <= opening_hi)):
            return True
    return False


def _result(state, success, details):
    return {'state': state, 'result': {'success': success, 'terminated': success is True,
            'reward': None if success is None else float(success), 'details': details}}


def evaluate(task, facts, state):
    custom = task.get('parameters', {}) if isinstance(task, dict) else getattr(task, 'parameters', {})
    params = {**DEFAULTS, **(custom or {})}
    paths, geometry = params['objectPaths'], params['geometry']
    snapshot = truth_snapshot(facts)
    streams = snapshot.get('streams', {})
    reset = facts.get('phase') == 'reset'
    mug = _vector(streams, 'mug_pose', 7)
    rack = _vector(streams, 'rack_pose', 7)
    velocity = _vector(streams, 'mug_velocity', 6)
    rack_velocity = _vector(streams, 'rack_velocity', 6)
    table = geometry['table']['initialPose'][2] + geometry['table']['localMax'][2]
    if reset or state is None:
        state = {'initialOnTable': bool(reset and mug is not None and abs(_bottom(mug, geometry['mug'])-table) <= 0.012),
                 'rackStart': None if rack is None else rack.tolist(), 'rackDisturbed': False,
                 'lifted': False, 'externalActive': [], 'externalSeen': False,
                 'unknownActive': [], 'supportSince': None, 'lastSupport': None, 'window': []}
    else:
        state = dict(state)
    if mug is None or rack is None or velocity is None or rack_velocity is None:
        state.update(window=[], supportSince=None, lastSupport=None)
        return _result(state, None, {'reason': 'missing rigid-body truth'})
    now = float(snapshot['time'])
    clearance = _bottom(mug, geometry['mug']) - table
    rack_start = state['rackStart']
    if rack_start is not None:
        if (math.dist(rack[:3], rack_start[:3]) > 0.025
                or quat_angle_rad(rack[3:], rack_start[3:]) > 0.15):
            state['rackDisturbed'] = True
    # Runtime paths supersede the base table, including arbitrary installed bodies.
    contact_paths = resolve_contact_paths(facts, params, 'contact_headers')
    scene_roots = tuple(paths.values())
    external = external_agent_paths(facts) | {p for p in contact_paths
                    if p and not any(_under(p, root) for root in scene_roots)}
    active = set(tuple(a) for a in state['externalActive'])
    unknown = set(tuple(a) for a in state['unknownActive'])
    context = facts.get('runtimeContext', {})
    installed = bool(context.get('hasInstalledAgent', False) or external_agent_paths(facts))
    samples = [s for s in facts.get('physicalSamples', []) if 'contact_headers' in s.get('streams', {})]
    if not samples or float(samples[-1].get('sampleTime', samples[-1].get('time', now))) < now-1e-8:
        samples.append(snapshot)
    contact_available = False
    supported = False
    support_unknown = False
    hook_lost = False
    had_external = bool(active or unknown)
    last_supported_time = None
    for sample in samples:
        if 'contact_headers' not in sample.get('streams', {}) or not contact_paths:
            continue
        try:
            pairs = contact_pairs(sample, contact_paths, headers_key='contact_headers',
                                  points_key='contact_points', impulses_key='contact_impulses', include_lost=True)
        except (ValueError, TypeError, IndexError, OSError):
            continue
        contact_available = True
        sample_time = float(sample.get('sampleTime', sample.get('time', now)))
        for pair in pairs:
            for side, other in ((0, 1), (1, 0)):
                if not any(_under(pair[key], paths['mug']) for key in (f'actor{side}', f'collider{side}')):
                    continue
                actor, collider = pair[f'actor{other}'], pair[f'collider{other}']
                # Track actual actor/collider identity across event gaps; empty
                # reports do not clear existing contact evidence.
                identity = (actor or '', collider or '')
                is_external = has_external_contact([pair], [paths['mug']], external) or any(
                    _under(p, root) for p in (actor, collider) for root in external)
                if is_external:
                    if pair['eventCode'] == 1:
                        active.discard(identity)
                    else:
                        active.add(identity)
                        state['externalSeen'] = True
                        had_external = True
                elif actor is None and (collider is None or not any(_under(collider, root) for root in scene_roots)):
                    if pair['eventCode'] == 1:
                        unknown.discard(identity)
                    else:
                        unknown.add(identity)
                        had_external = True
            if pair['eventCode'] == 1:
                if any(any(_under(pair[key], paths['mug']) for key in (f'actor{side}', f'collider{side}'))
                       and any(_hook_name(pair[key], paths['rack']) is not None
                               for key in (f'actor{1-side}', f'collider{1-side}')) for side in (0, 1)):
                    hook_lost = True
            else:
                support = _support(pair, mug, rack, params)
                if support is True:
                    supported = True
                    last_supported_time = sample_time
                elif support is None:
                    support_unknown = True
    state['externalActive'] = [list(a) for a in sorted(active)]
    state['unknownActive'] = [list(a) for a in sorted(unknown)]
    # Pickup must be observed before the completed hanging state. A hand-off
    # directly onto the hook cannot substitute for the initial lift history.
    if not reset and state['initialOnTable'] and clearance > 0.015 and not supported and contact_available:
        state['lifted'] = True
    released = False if active else (None if unknown or (installed and not state['externalSeen']) else True)
    rack_still = (np.linalg.norm(rack_velocity[:3]) < 0.12 and np.linalg.norm(rack_velocity[3:]) < 1.5)
    # A pendulum may have substantial angular velocity while its displacement
    # stays small. No static angular-speed limit is imposed on the mug.
    plausible = (not reset and state['initialOnTable'] and state['lifted'] and not state['rackDisturbed']
                 and clearance > 0.015 and released is True and rack_still
                 and float(np.linalg.norm(velocity[:3])) < 0.35)
    if plausible and supported and contact_available and not had_external:
        if state['lastSupport'] is None or now-state['lastSupport'] > 0.25:
            state['supportSince'] = now
            state['window'] = []
        state['lastSupport'] = last_supported_time
    if (not plausible or had_external or (hook_lost and not supported)
            or not contact_available or state['lastSupport'] is None
            or now-state['lastSupport'] > 0.25):
        state.update(supportSince=None, lastSupport=None, window=[])
    state['window'], metrics = update_pose_window(state['window'], now, {'mug': mug, 'rack': rack},
                                                  0.7, active=state['supportSince'] is not None)
    per_body = metrics['perBody']
    drift_ok = bool(per_body and per_body['mug']['translationM'] <= 0.025
                    and per_body['mug']['rotationRad'] <= 0.38
                    and per_body['rack']['translationM'] <= 0.012
                    and per_body['rack']['rotationRad'] <= 0.08)
    if not drift_ok and state['window']:
        state.update(window=[], supportSince=None, lastSupport=None)
    stable = drift_ok and metrics['durationS'] >= 0.45-1e-8 and metrics['sampleCount'] >= 3
    success = bool(plausible and supported and stable)
    if not success and (not contact_available or released is None or support_unknown or
                        (plausible and not supported and state['lastSupport'] is None)):
        success = None
    return _result(state, success, {'initialOnTable': state['initialOnTable'], 'lifted': state['lifted'],
                    'rackDisturbed': state['rackDisturbed'], 'clearanceM': clearance,
                    'hookSupport': True if supported else (None if support_unknown or not contact_available else False),
                    'released': released, 'stability': metrics, 'stable': bool(stable)})
