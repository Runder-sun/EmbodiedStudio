"""T18: a supported, user-facing phone in its cradle."""
import itertools
import math

import numpy as np

from runtime.rubric_helpers import (truth_snapshot, load_array, quat_angle_rad,
    update_pose_window, resolve_contact_paths, external_agent_paths, contact_pairs,
    has_external_contact)


# Frozen input geometry and identity defaults; no file lookup at import time.
DEFAULTS = {'objectPaths': {'desk': '/World/Desk',
                 'desk_mat': '/World/DeskMat',
                 'ground': '/World/Ground',
                 'phone': '/World/objects/o_70686f6e65',
                 'phone_stand': '/World/Stand',
                 'user_side': '/World/PalmRest'},
 'contactActorPaths': ['/World/Desk/E_body_2',
                       '/World/Desk/E_body_2/P_187804ab40893cd9',
                       '/World/Desk/E_body_2/P_2860db28ad668cd9',
                       '/World/Desk/E_button1_9',
                       '/World/Desk/E_button1_9/P_13949d6091c90cd9',
                       '/World/Desk/E_button1_9/P_ef41cdbfcb090cd9',
                       '/World/Desk/E_button2_10',
                       '/World/Desk/E_button2_10/P_b2f89137db3d0cd9',
                       '/World/Desk/E_button2_10/P_f8e7dcb900c70cd9',
                       '/World/Desk/E_button3_8',
                       '/World/Desk/E_button3_8/P_7248679c31c10cd9',
                       '/World/Desk/E_button_1',
                       '/World/Desk/E_button_1/P_5ce2db7c3fc90cd9',
                       '/World/Desk/E_button_1/P_ab216331d4725fc',
                       '/World/Desk/E_leg_3',
                       '/World/Desk/E_leg_3/P_cb91a8c3d2a239d9',
                       '/World/Desk/E_table_4',
                       '/World/Desk/E_table_4/E_part1_7/P_384b798797996cd9',
                       '/World/Desk/E_table_4/E_part1_7/P_4f2dfe01d7a24cd9',
                       '/World/Desk/E_table_4/E_part2_5/P_73aff5dee3a90cd9',
                       '/World/Desk/E_table_4/E_part3_6/P_bdf7c28213490cd9',
                       '/World/DeskMat',
                       '/World/Ground',
                       '/World/MatEdge',
                       '/World/PalmRest',
                       '/World/PalmRest/Pad',
                       '/World/Stand',
                       '/World/Stand/Model/Back',
                       '/World/Stand/Model/BackPad',
                       '/World/Stand/Model/Base',
                       '/World/Stand/Model/CradleNeck',
                       '/World/Stand/Model/Foot_L_B',
                       '/World/Stand/Model/Foot_L_F',
                       '/World/Stand/Model/Foot_R_B',
                       '/World/Stand/Model/Foot_R_F',
                       '/World/Stand/Model/LipPad_L',
                       '/World/Stand/Model/LipPad_R',
                       '/World/Stand/Model/Lip_L',
                       '/World/Stand/Model/Lip_R',
                       '/World/Stand/Model/RearBrace',
                       '/World/Stand/Model/SeatPad',
                       '/World/Stand/Model/Shelf',
                       '/World/objects/o_70686f6e65',
                       '/World/objects/o_70686f6e65/collision'],
 'geometry': {'desk': {'initialPose': [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0],
                       'localMin': [-0.96289463, -0.554976285, 0.0],
                       'localMax': [0.77886683, 0.26461137, 0.743542597]},
              'desk_mat': {'initialPose': [-0.02, -0.17, 0.7461425974291882, 1.0, 0.0, 0.0, 0.0],
                           'localMin': [-0.367500007, -0.232500002, -0.0006],
                           'localMax': [0.367500007, 0.232500002, 0.0006]},
              'ground': {'initialPose': [-0.09, -0.14, -0.02, 1.0, 0.0, 0.0, 0.0],
                         'localMin': [-1.700000048, -1.350000024, -0.02],
                         'localMax': [1.700000048, 1.350000024, 0.02]},
              'phone': {'initialPose': [-0.16,
                                        -0.19,
                                        0.7514425974291881,
                                        -0.7071067811865475,
                                        0.7071067811865476,
                                        0.0,
                                        0.0],
                        'localMin': [-0.032424998, -0.004155, -0.065749995],
                        'localMax': [0.032424998, 0.004155, 0.065749995]},
              'phone_stand': {'initialPose': [0.135,
                                              -0.025,
                                              0.7469425974291881,
                                              1.0,
                                              0.0,
                                              0.0,
                                              0.0],
                              'localMin': [-0.056000002, -0.0485, 0.0],
                              'localMax': [0.056000002, 0.0765, 0.132428313]},
              'user_side': {'initialPose': [-0.02, -0.365, 0.7545425974291882, 1.0, 0.0, 0.0, 0.0],
                            'localMin': [-0.200000003, -0.0285, -0.008],
                            'localMax': [0.200000003, 0.0285, 0.008]}},
 'standLipHullPoint': [-0.0427, -0.031, 0.04046],
 'standTopHullPoint': [-0.045499999, 0.022238163, 0.132428313]}

# Physical tolerances in metres, radians and seconds, not target coordinates.
STABLE_S = .45
WINDOW_S = .70
POSITION_DRIFT = .004
ROTATION_DRIFT = math.radians(5)
MARKER_DRIFT = .020
MARKER_ROTATION = math.radians(12)


def _parameters(task):
    supplied = task.get('parameters', {}) if isinstance(task, dict) else getattr(task, 'parameters', {})
    return {**DEFAULTS, **(supplied or {})}


def _result(state, success, details):
    return {'state': state, 'result': {'success': success,
            'terminated': success is True, 'reward': None if success is None else float(success),
            'details': details}}


def _read(sample, key, length):
    value = sample.get('streams', {}).get(key)
    if value is None:
        return None
    try:
        a = load_array(value).astype(float)
        if a.shape == (length,) and np.isfinite(a).all() and (length != 7 or np.any(a[3:])):
            return a
    except (ValueError, TypeError, OSError):
        pass
    return None


def _rotation(pose):
    w, x, y, z = pose[3:] / np.linalg.norm(pose[3:])
    return np.array([
        [1-2*(y*y+z*z), 2*(x*y-w*z), 2*(x*z+w*y)],
        [2*(x*y+w*z), 1-2*(x*x+z*z), 2*(y*z-w*x)],
        [2*(x*z-w*y), 2*(y*z+w*x), 1-2*(x*x+y*y)]])


def _corners(bounds):
    return np.asarray(list(itertools.product(*zip(bounds['localMin'], bounds['localMax']))))


def _world_points(bounds, pose):
    return _corners(bounds) @ _rotation(pose).T + pose[:3]


def _on_workspace(points, geometry):
    # The stand can be adjusted on the work surface; it need not retain its reset XY.
    for name in ('desk_mat', 'desk'):
        bounds = geometry[name]
        pose = np.asarray(bounds['initialPose'])
        local = (points - pose[:3]) @ _rotation(pose)
        low, high = np.asarray(bounds['localMin']), np.asarray(bounds['localMax'])
        base = local[local[:, 2] <= local[:, 2].min() + .008]
        if (np.all(base[:, :2] >= low[:2]-.005)
                and np.all(base[:, :2] <= high[:2]+.005)
                and abs(float(local[:, 2].min()-high[2])) <= .009):
            return True
    return False


def _geometry(phone, stand, user, p):
    g = p['geometry']
    sr, pr = _rotation(stand), _rotation(phone)
    local = (_world_points(g['phone'], phone) - stand[:3]) @ sr
    bottom = float(local[:, 2].min())
    # Use the lower edge in either portrait or landscape, with allowance for rounded corners.
    lower = local[local[:, 2] <= bottom+.012]
    lower_center = lower.mean(axis=0)
    lip, top = np.asarray(p['standLipHullPoint']), np.asarray(p['standTopHullPoint'])
    stand_low = np.asarray(g['phone_stand']['localMin'])
    thickness = g['phone']['localMax'][1] - g['phone']['localMin'][1]
    slope = (top[1]-lip[1])/(top[2]-lip[2])
    # The front lip and tilted backing delimit the receiving region. The convex
    # hull bridges the open cradle, so it is not itself a solid collision test.
    lower_y_max = lip[1] + slope*(bottom-lip[2]) + .027
    lower_y_min = lip[1] - thickness - .006
    half_back_width = abs(top[0])
    # Require the lower edge's centre of load within the usable ledge, not every
    # phone extremity (a landscape phone may overhang a narrower support).
    in_cradle = bool(
        stand_low[2]+.012 <= bottom <= lip[2]+.010
        and lower_y_min <= lower_center[1] <= lower_y_max
        and abs(lower_center[0]) <= half_back_width+.004
        and local[:, 0].max() >= -half_back_width
        and local[:, 0].min() <= half_back_width
        and local[:, 2].max() >= lip[2]+.035)
    # The initially upward-facing screen is the phone's local -Y face.
    # The frozen hull also has the small protruding camera on its +Y side.
    normal = -pr[:, 1]
    expected = sr @ np.array([0., -1., slope])
    expected /= np.linalg.norm(expected)
    toward_user = user[:2] - phone[:2]
    user_distance = np.linalg.norm(toward_user)
    horizontal = np.linalg.norm(normal[:2])
    facing = bool(user_distance > 1e-6 and horizontal > .4
                  and np.dot(normal[:2], toward_user)/(horizontal*user_distance) >= .65
                  and np.dot(normal, expected) >= math.cos(math.radians(30)))
    stand_on_desk = bool(sr[2, 2] >= math.cos(math.radians(15))
                        and _on_workspace(_world_points(g['phone_stand'], stand), g))
    return in_cradle, facing, stand_on_desk, bottom


def _matches(path, root):
    return path is not None and (path == root or path.startswith(root+'/'))


def _contact_evidence(samples, facts, p, phone, stand, bottom):
    paths = resolve_contact_paths(facts, p, stream_name='contact_headers')
    base_paths = set(DEFAULTS['contactActorPaths'])
    roots = set(p['objectPaths'].values())
    external = external_agent_paths(facts) | {
        path for path in paths if path not in base_paths
        and not any(_matches(path, root) for root in roots)}
    phone_root = p['objectPaths']['phone']
    stand_root = p['objectPaths']['phone_stand']
    support, held, unknown = False, False, False
    seen = False
    sr, pr = _rotation(stand), _rotation(phone)
    phone_low = np.asarray(p['geometry']['phone']['localMin'])
    phone_high = np.asarray(p['geometry']['phone']['localMax'])
    lip = p['standLipHullPoint']
    for sample in samples:
        streams = sample.get('streams', {})
        if 'contact_headers' not in streams or streams['contact_headers'] is None:
            continue
        seen = True
        try:
            pairs = contact_pairs(sample, paths, headers_key='contact_headers',
                                  points_key='contact_points', impulses_key='contact_impulses')
        except (ValueError, TypeError, OSError, IndexError):
            unknown = True
            continue
        held |= has_external_contact(pairs, {phone_root, stand_root}, external)
        for pair in pairs:
            a = (pair['actor0'], pair['collider0'])
            b = (pair['actor1'], pair['collider1'])
            a_target = any(_matches(v, root) for v in a for root in (phone_root, stand_root))
            b_target = any(_matches(v, root) for v in b for root in (phone_root, stand_root))
            if ((a_target and any(_matches(v, root) for v in b for root in external))
                    or (b_target and any(_matches(v, root) for v in a for root in external))):
                held = True
            if (a_target and b[0] is None) or (b_target and a[0] is None):
                unknown = True
            if any(_matches(v, phone_root) for v in b):
                a, b = b, a
            if not (any(_matches(v, phone_root) for v in a)
                    and any(_matches(v, stand_root) for v in b)):
                continue
            # Reject base/foot contacts and mere touches high up on the backing.
            collider = b[1] or b[0]
            part = collider.rsplit('/', 1)[-1]
            if part.startswith(('Base', 'Foot_', 'RearBrace', 'CradleNeck')):
                continue
            points, impulses = pair['points'], pair['impulses']
            if points is None or impulses is None:
                unknown = True
                continue
            if len(points) == 0:
                continue
            for point, impulse in zip(points, impulses):
                if not np.isfinite(point).all() or not np.isfinite(impulse).all():
                    unknown = True
                    continue
                pl = (point-phone[:3]) @ pr
                sl = (point-stand[:3]) @ sr
                if (np.all(pl >= phone_low-.012) and np.all(pl <= phone_high+.012)
                        and bottom-.012 <= sl[2] <= min(bottom+.020, lip[2]+.016)
                        and abs(sl[0]) <= abs(p['standTopHullPoint'][0])+.012
                        and abs(float(impulse[2])) > 1e-8):
                    support = True
    return support, held, unknown or not seen


def evaluate(task, facts, state):
    p = _parameters(task)
    snapshot = truth_snapshot(facts)
    phone = _read(snapshot, 'phone_pose', 7)
    stand = _read(snapshot, 'stand_pose', 7)
    user = _read(snapshot, 'user_pose', 7)
    reset = facts['phase'] == 'reset'
    poses_known = all(v is not None for v in (phone, stand, user))
    if reset:
        separate = None
        if poses_known:
            cradle, _, _, _ = _geometry(phone, stand, user, p)
            flat = abs(float(_rotation(phone)[2, 1])) >= .8
            separate = bool(not cradle and flat
                            and _on_workspace(_world_points(p['geometry']['phone'], phone), p['geometry']))
        state = {'initialSeparate': separate, 'userInitial': None if user is None else user.tolist(),
                 'markerDisturbed': False, 'markerUnknown': user is None, 'window': []}
        return _result(state, False if separate is not None else None, {'initialSeparate': separate})

    if state is None:
        return _result(None, None, {'reason': 'missing reset evidence'})
    state = dict(state)
    physical = facts.get('physicalSamples') or []
    samples = [s for s in physical if isinstance(s, dict) and isinstance(s.get('streams'), dict)]
    # Check the protected user marker even when it returns before the end of the episode.
    for sample in [facts.get('truthBefore', {}), *samples, snapshot]:
        marker = _read(sample, 'user_pose', 7)
        if marker is None:
            if sample is snapshot or sample is facts.get('truthBefore'):
                state['markerUnknown'] = True
            continue
        if state['userInitial'] is not None:
            initial = state['userInitial']
            if (math.dist(marker[:3], initial[:3]) > MARKER_DRIFT or
                    quat_angle_rad(marker[3:], initial[3:]) > MARKER_ROTATION):
                state['markerDisturbed'] = True

    details = {'initialSeparate': state['initialSeparate'],
               'markerDisturbed': state['markerDisturbed']}
    if not poses_known:
        state['window'] = []
        return _result(state, False if state['markerDisturbed'] else None, details)
    cradle, facing, stand_on_desk, bottom = _geometry(phone, stand, user, p)
    support, held, contact_unknown = _contact_evidence([*samples, snapshot], facts, p,
                                                        phone, stand, bottom)
    velocities = [_read(snapshot, name+'_velocity', 6) for name in ('phone', 'stand')]
    speed_ok = None if any(v is None for v in velocities) else bool(all(
        np.linalg.norm(v[:3]) <= .08 and np.linalg.norm(v[3:]) <= 2.0 for v in velocities))
    geometry_ok = cradle and facing and stand_on_desk
    hard_fail = (state['initialSeparate'] is False or state['markerDisturbed'] or
                 not geometry_ok or held or speed_ok is False)
    unknown = (state['initialSeparate'] is None or state['markerUnknown'] or
               contact_unknown or speed_ok is None or not support)
    active = not hard_fail and not unknown
    state['window'], metrics = update_pose_window(
        state['window'], snapshot['time'], {'phone': phone, 'stand': stand}, WINDOW_S, active=active)
    stable = bool(metrics['durationS'] >= STABLE_S and metrics['sampleCount'] >= 3
                  and metrics['maxTranslationM'] <= POSITION_DRIFT
                  and metrics['maxRotationRad'] <= ROTATION_DRIFT)
    details.update({'inCradle': cradle, 'screenFacingUser': facing,
                    'standOnWorkspace': stand_on_desk, 'seatSupported': support,
                    'externalContact': held, 'contactUnknown': contact_unknown,
                    'speedGuard': speed_ok, 'stable': stable, 'stableWindow': metrics})
    success = False if hard_fail else (None if unknown else stable)
    return _result(state, success, details)
