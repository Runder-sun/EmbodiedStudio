"""T09: independently place the matching rigid lid on the container rim."""
import math
import numpy as np

from runtime.rubric_helpers import (
    truth_snapshot, load_array, update_pose_window,
    resolve_contact_paths, external_agent_paths, contact_pairs, has_external_contact,
)

# Frozen input-derived defaults; no import-time file dependency.
DEFAULTS = {'bindings': {'container': 'container', 'lid': 'lid', 'support': 'table'},
 'objectPaths': {'container': '/World/Container',
                 'ground': '/World/Ground',
                 'lid': '/World/Lid',
                 'table': '/World/Table'},
 'geometry': {'container': {'initialPose': [-0.18, -0.025, 0.78225, 1.0, 0.0, 0.0, 0.0],
                            'localMin': [-0.105016999, -0.075246997, -0.037689999],
                            'localMax': [0.105016999, 0.075246997, 0.037689999]},
              'ground': {'initialPose': [0.0, 0.0, -0.025, 1.0, 0.0, 0.0, 0.0],
                         'localMin': [-100.0, -100.0, -0.025],
                         'localMax': [100.0, 100.0, 0.025]},
              'lid': {'initialPose': [0.19,
                                      -0.015,
                                      0.74945,
                                      0.9950041770935059,
                                      0.0,
                                      0.0,
                                      0.09983329888606922],
                      'localMin': [-0.105499998, -0.075499997, -0.005274],
                      'localMax': [0.105499998, 0.075499997, 0.005274]},
              'table': {'initialPose': [0.0920139, 0.1453668, 0.0, 1.0, 0.0, 0.0, 0.0],
                        'localMin': [-0.96289463, -0.554976285, 0.0],
                        'localMax': [0.77886683, 0.26461137, 0.743542597]}},
 'contactActorPaths': ['/World/Container',
                       '/World/Container/Collision_00',
                       '/World/Container/Collision_01',
                       '/World/Container/Collision_02',
                       '/World/Container/Collision_03',
                       '/World/Container/Collision_04',
                       '/World/Container/Collision_05',
                       '/World/Container/Collision_06',
                       '/World/Container/Collision_07',
                       '/World/Container/Collision_08',
                       '/World/Container/Collision_09',
                       '/World/Container/Collision_10',
                       '/World/Container/Collision_11',
                       '/World/Container/Collision_12',
                       '/World/Container/Collision_13',
                       '/World/Container/Collision_14',
                       '/World/Container/Collision_15',
                       '/World/Ground',
                       '/World/Lid',
                       '/World/Lid/Collision_0_1',
                       '/World/Lid/Collision_0_2',
                       '/World/Lid/Collision_0_3',
                       '/World/Lid/Collision_1_1',
                       '/World/Lid/Collision_1_2',
                       '/World/Lid/Collision_1_3',
                       '/World/Lid/Collision_2_0',
                       '/World/Lid/Collision_2_1',
                       '/World/Lid/Collision_2_2',
                       '/World/Lid/Collision_2_3',
                       '/World/Lid/Collision_2_4',
                       '/World/Lid/Collision_3_1',
                       '/World/Lid/Collision_3_2',
                       '/World/Lid/Collision_3_3',
                       '/World/Lid/Collision_4_1',
                       '/World/Lid/Collision_4_2',
                       '/World/Lid/Collision_4_3',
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
                       '/World/Table/TaskSupport'],
 'controlRateHz': 20,
 'rimMinNormalizedRadius': 0.8935029556500658}


def _result(state, success, **details):
    return {'state': state, 'result': {'success': success,
            'terminated': success is True, 'reward': None if success is None else float(success),
            'details': details}}


def _rotation(q):
    w, x, y, z = q / np.linalg.norm(q)
    return np.array([[1-2*(y*y+z*z), 2*(x*y-w*z), 2*(x*z+w*y)],
                     [2*(x*y+w*z), 1-2*(x*x+z*z), 2*(y*z-w*x)],
                     [2*(x*z-w*y), 2*(y*z+w*x), 1-2*(x*x+y*y)]])


def _vector(streams, key, size):
    value = load_array(streams[key]).astype(float)
    if value.shape != (size,) or not np.isfinite(value).all():
        raise ValueError(key)
    if size == 7 and not np.any(value[3:]):
        raise ValueError(key)
    return value


def _placement(c, l, geometry):
    cg, lg = geometry['container'], geometry['lid']
    cmin, cmax = np.array(cg['localMin']), np.array(cg['localMax'])
    lmin, lmax = np.array(lg['localMin']), np.array(lg['localMax'])
    cr, lr = _rotation(c[3:]), _rotation(l[3:])
    rel = cr.T @ (l[:3] - c[:3])
    rot = cr.T @ lr
    # Matching elongated rectangular footprints have a half-turn symmetry,
    # but reversal of the lid normal is not a matching placement.
    yaw = math.atan2(rot[1, 0], rot[0, 0])
    yaw_error = abs((yaw + math.pi/2) % math.pi - math.pi/2)
    tilt = math.acos(float(np.clip(rot[2, 2], -1, 1)))
    # Allow clearance/settling at the thin skirt, scaled to the actual rim.
    width = min((cmax-cmin)[:2])
    clearance = 0.06 * width
    thickness = lmax[2]-lmin[2]
    seat_gap = rel[2] + lmin[2] - cmax[2]
    aligned = (abs(rel[0]) <= clearance and abs(rel[1]) <= clearance
               and yaw_error <= math.atan2(clearance, max(cmax[:2]))
               and tilt <= math.atan2(clearance, max(cmax[:2])))
    seated = -0.8*thickness <= seat_gap <= 0.45*thickness
    # The container may be repositioned or turned; its bottom must still
    # be at a plausible support surface rather than levitating with the lid.
    base = c[:3] + cr @ np.array([0., 0., cmin[2]])
    upright = cr[2, 2] >= math.cos(0.12)
    supported_location = False
    for name in ('table', 'ground'):
        g = geometry[name]
        p = np.array(g['initialPose'])
        local = _rotation(p[3:]).T @ (base-p[:3])
        lo, hi = np.array(g['localMin']), np.array(g['localMax'])
        if (np.all(local[:2] >= lo[:2]) and np.all(local[:2] <= hi[:2])
                and abs(local[2]-hi[2]) <= 0.012):
            supported_location = True
    return aligned and seated and upright and supported_location, {
        'aligned': bool(aligned), 'seatedHeight': bool(seated),
        'baseAtSupport': bool(upright and supported_location),
        'offsetM': rel.tolist(), 'yawErrorRad': yaw_error,
        'tiltRad': tilt, 'seatGapM': float(seat_gap),
    }


def _root(path, roots):
    if path is not None:
        for root in roots:
            if path == root or path.startswith(root + '/'):
                return root
    return path


def _rim_support(pair, c, geometry, rim_radius):
    points, impulses = pair['points'], pair['impulses']
    if points is None or impulses is None or len(points) == 0 or len(points) != len(impulses):
        return False
    if not np.isfinite(points).all() or not np.isfinite(impulses).all():
        return False
    cr = _rotation(c[3:])
    local = (points-c[:3]) @ cr
    impulse = impulses @ cr
    g = geometry['container']
    lo, hi = np.array(g['localMin']), np.array(g['localMax'])
    # The upper hull vertices trace the rounded rectangular rim. Allow
    # inward skirt/edge clearance, but not support in the open cavity.
    radius = np.max(np.abs(local[:, :2]) / hi[:2], axis=1)
    inner_limit = rim_radius - 0.012 / min(hi[:2])
    # No contact normals are provided. A positive vertical impulse at the
    # rim, in conjunction with the seating geometry, is support evidence.
    return bool(np.any((radius >= inner_limit)
                       & (np.abs(local[:, 2]-hi[2]) <= 0.012)
                       & np.all(local[:, :2] >= lo[:2]-0.012, axis=1)
                       & np.all(local[:, :2] <= hi[:2]+0.012, axis=1)
                       & (np.abs(impulse[:, 2]) > 1e-8)))


def evaluate(task, facts, state):
    provided = task.get('parameters', {}) if isinstance(task, dict) else getattr(task, 'parameters', {})
    p = {**DEFAULTS, **(provided or {})}
    geom = p['geometry']
    roots = set(p['objectPaths'].values())
    container, lid = (p['objectPaths'][p['bindings'][k]] for k in ('container', 'lid'))
    targets = {container, lid}
    reset = facts.get('phase') == 'reset'
    state = {'openStart': None, 'window': [], 'activeExternal': [], 'rimContacts': [],
             'lastTime': None, 'unresolvedContact': False} if reset or state is None else dict(state)
    try:
        snap = truth_snapshot(facts)
        streams = snap['streams']
        t = float(snap['time'])
        if not math.isfinite(t):
            raise ValueError('time')
        c, l = (_vector(streams, k+'_pose', 7) for k in ('container', 'lid'))
        cv, lv = (_vector(streams, k+'_velocity', 6) for k in ('container', 'lid'))
    except (KeyError, TypeError, ValueError):
        state['window'] = []
        return _result(state, None, reason='missing_or_invalid_pose_velocity')
    placement, details = _placement(c, l, geom)
    if reset:
        # The task starts with two separate objects; an already closed reset
        # cannot demonstrate placement during this episode.
        state['openStart'] = bool(not placement and np.linalg.norm(l[:2]-c[:2]) >
                                  min(geom['container']['localMax'][:2]))
    paths = resolve_contact_paths(facts, p, 'contacts_headers')
    base_paths = set(p['contactActorPaths']) | roots
    external = external_agent_paths(facts) | (set(paths) - base_paths)
    external_active = {tuple(k) for k in state['activeExternal']}
    rim_active = {tuple(k) for k in state['rimContacts']}
    uncertain = False
    contact_seen = False
    external_during_cycle = False
    # Substep reports preserve transient contacts and LOST events. The last
    # truth snapshot is processed too because it may have the boundary report.
    samples = list(facts.get('physicalSamples') or []) + [snap]
    for sample in samples:
        ss = sample.get('streams', {})
        if 'contacts_headers' not in ss:
            continue
        contact_seen = True
        try:
            pairs = contact_pairs(sample, paths, points_key='contacts_points',
                                  impulses_key='contacts_impulses', include_lost=True)
        except (ValueError, TypeError, IndexError, KeyError):
            uncertain = True
            continue
        for pair in pairs:
            a, b = pair['actor0'], pair['actor1']
            if a is None or b is None:
                uncertain = True
                # An unresolvable live actor may be a gripper. Its eventual
                # separation cannot be certified by silence in later reports.
                if pair['eventCode'] != 1:
                    state['unresolvedContact'] = True
                continue
            ar, br = _root(a, roots), _root(b, roots)
            key = tuple(sorted((pair['collider0'] or a, pair['collider1'] or b)))
            lost = pair['eventCode'] == 1
            if has_external_contact([pair], targets, external):
                if lost:
                    external_active.discard(key)
                else:
                    external_active.add(key)
                    external_during_cycle = True
            if {ar, br} == targets:
                if lost:
                    rim_active.discard(key)
                elif not pair['unknownIndex'] and _rim_support(pair, c, geom, p['rimMinNormalizedRadius']):
                    rim_active.add(key)
            if pair['unknownIndex'] and not lost:
                uncertain = True
    # An empty report is not a separation event. Preserve external contact
    # until the corresponding collider pair is explicitly reported lost.
    state['activeExternal'] = [list(k) for k in sorted(external_active)]
    if not placement:
        rim_active.clear()
    state['rimContacts'] = [list(k) for k in sorted(rim_active)]
    uncertain = uncertain or state['unresolvedContact']
    details.update({'initiallySeparate': state['openStart'], 'rimSupport': bool(rim_active),
                    'externalContact': bool(external_active), 'contactEvidenceKnown': contact_seen and not uncertain})
    # Wide instantaneous guard; the actual stability test is pose drift.
    speeds_ok = all(np.linalg.norm(v[:3]) <= 0.12 and np.linalg.norm(v[3:]) <= 2.0 for v in (cv, lv))
    active = bool(not reset and state['openStart'] and placement and rim_active
                  and not external_active and not external_during_cycle and contact_seen and not uncertain and speeds_ok)
    last_time = state['lastTime']
    if last_time is None or t <= last_time or t-last_time > 2.1/p['controlRateHz']:
        state['window'] = []
    state['lastTime'] = t
    window, metrics = update_pose_window(state['window'], t, {'container': c, 'lid': l}, 0.65, active=active)
    state['window'] = window
    details.update({'velocityGuard': bool(speeds_ok), 'stability': metrics})
    stable = (metrics['durationS'] >= 0.45 and metrics['sampleCount'] >= 5
              and metrics['maxTranslationM'] <= 0.004 and metrics['maxRotationRad'] <= 0.055)
    if active and stable:
        return _result(state, True, **details)
    if state['openStart'] is None:
        return _result(state, None, **details)
    if reset or not placement or external_active or external_during_cycle or not state['openStart'] or not speeds_ok:
        return _result(state, False, **details)
    if not rim_active or not contact_seen or uncertain:
        return _result(state, None, **details)
    return _result(state, False, **details)
