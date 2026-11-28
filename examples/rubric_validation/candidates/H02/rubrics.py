"""H02: tool-mediated transfer of all four discs and stable seating on the tray floor."""
import math

import numpy as np
from runtime.rubric_helpers import (
    contact_connected_components,
    contact_pairs,
    external_agent_paths,
    load_array,
    quat_angle_rad,
)


TOKENS = tuple('token_' + str(i) for i in range(4))
MOVERS = ('pusher',) + TOKENS
# Millimetre-scale allowances for contact offsets and solver penetration, not
# allowances for stacking, overhanging the tray or hovering above its floor.
FOOTPRINT_TOL = 0.003
FLOOR_TOL = 0.0035
SETTLE_SECONDS = 0.30
WINDOW_SECONDS = 0.40
COAST_GAP = 0.15
MIN_PUSH_PROGRESS = 0.008


def _snapshot(value):
    if not isinstance(value, dict):
        return {}
    if 'streams' not in value and isinstance(value.get('truth'), dict):
        return value['truth']
    return value


def _time(sample, rate, fallback):
    if sample.get('sampleTime') is not None:
        return float(sample['sampleTime'])
    if sample.get('physicsStep') is not None:
        return float(sample['physicsStep']) / rate
    for key in ('simTime', 'simulationTime', 'timeS', 'time'):
        if isinstance(sample.get(key), (int, float)):
            return float(sample[key])
    return fallback


def _vector(sample, name, size):
    value = sample.get('streams', {}).get(name)
    if value is None:
        return None
    result = load_array(value).astype(float).reshape(-1)
    if result.shape != (size,) or not np.isfinite(result).all():
        return None
    if size == 7:
        norm = np.linalg.norm(result[3:])
        if norm <= 0:
            return None
        result = result.copy()
        result[3:] /= norm
    return result


def _rotation(pose):
    w, x, y, z = pose[3:]
    return np.array([
        [1 - 2*(y*y + z*z), 2*(x*y - w*z), 2*(x*z + w*y)],
        [2*(x*y + w*z), 1 - 2*(x*x + z*z), 2*(y*z - w*x)],
        [2*(x*z - w*y), 2*(y*z + w*x), 1 - 2*(x*x + y*y)],
    ])


def _tray_geometry(geometry, bindings):
    tray = geometry[bindings['catch_tray']]
    pose = np.asarray(tray['initialPose'], dtype=float)
    hull = np.asarray(tray['localHullVertices'], dtype=float)
    lo, hi = hull.min(axis=0), hull.max(axis=0)
    levels = np.unique(hull[:, 2])
    # The bottom is the low slab, with three walls (+x and +/-y) and an
    # open entrance on -x. Take the inner wall faces from the supplied hull.
    wall = hull[np.isclose(hull[:, 2], hi[2])]
    xs, ys = np.unique(wall[:, 0]), np.unique(wall[:, 1])
    inner_lo = np.array([lo[0], ys[1]])
    inner_hi = np.array([xs[-2], ys[-2]])
    return pose, _rotation(pose), inner_lo, inner_hi, float(levels[1])


def _location(pose, vertices, tray):
    tray_pose, tray_rotation, lo, hi, floor = tray
    world = vertices @ _rotation(pose).T + pose[:3]
    local = (world - tray_pose[:3]) @ tray_rotation
    lower, upper = local.min(axis=0), local.max(axis=0)
    overhang = float(max(np.max(lo - lower[:2]), np.max(upper[:2] - hi), 0.0))
    gap = float(lower[2] - floor)
    return overhang, gap


def _contact_graph(sample, actor_paths, object_paths, agents):
    streams = sample.get('streams', {})
    if streams.get('contacts_headers') is None or not actor_paths:
        return None, set()
    pairs = contact_pairs(sample, actor_paths, points_key='contacts_points',
                          impulses_key='contacts_impulses')

    def identify(actor, collider):
        for path in (actor, collider):
            if path is None:
                continue
            for name, root in object_paths.items():
                if path == root or path.startswith(root + '/'):
                    return name
            if any(path == root or path.startswith(root + '/') for root in agents):
                return 'external_agent'
        return None

    edges, external = [], set()
    for pair in pairs:
        # A reported live collision with a contact manifold is evidence of
        # interaction; instantaneous zero impulses can occur in a loaded chain.
        points, impulses = pair['points'], pair['impulses']
        if points is not None and len(points) == 0:
            continue
        if impulses is not None and len(impulses) == 0:
            continue
        a = identify(pair['actor0'], pair['collider0'])
        b = identify(pair['actor1'], pair['collider1'])
        if a in MOVERS and b in MOVERS and a != b:
            edges.append((a, b))
        if a == 'external_agent' and b in TOKENS:
            external.add(b)
        if b == 'external_agent' and a in TOKENS:
            external.add(a)
    return edges, external


def _fresh_state():
    return {
        'time': None, 'previous': {}, 'lastToolMotion': None,
        'driveTime': {name: None for name in TOKENS},
        'progress': {name: 0.0 for name in TOKENS},
        'entryByTool': {name: False for name in TOKENS},
        'contactObserved': False, 'window': [],
    }


def _advance(sample, t, state, actor_paths, object_paths, agents, vertices, tray):
    poses = {name: _vector(sample, name + '_pose', 7) for name in MOVERS}
    velocities = {name: _vector(sample, name + '_velocity', 6) for name in MOVERS}
    previous = {name: np.asarray(value) for name, value in state['previous'].items()}
    last_time = state['time']
    dt = 0.0 if last_time is None else max(0.0, t - last_time)
    edges, external = _contact_graph(sample, actor_paths, object_paths, agents)
    if edges is not None:
        state['contactObserved'] = True
    else:
        edges = []

    # Accept translations and rotating sweeps of the ruler. A short temporal
    # overlap accommodates the impulse and the subsequent measured displacement.
    tool = poses['pusher']
    old_tool = previous.get('pusher')
    tool_velocity = velocities['pusher']
    if ((tool is not None and old_tool is not None and dt > 0 and
         (np.linalg.norm(tool[:3] - old_tool[:3]) > 0.002 * dt or
          quat_angle_rad(tool[3:], old_tool[3:]) > 0.025 * dt)) or
        (tool_velocity is not None and
         (np.linalg.norm(tool_velocity[:3]) > 0.002 or
          np.linalg.norm(tool_velocity[3:]) > 0.025))):
        state['lastToolMotion'] = t
    tool_time = state['lastToolMotion']
    tool_active = tool_time is not None and t - tool_time <= COAST_GAP
    direct = (contact_connected_components(edges, ['pusher'], allowed=MOVERS)
              if tool_active else set())

    # Carry provenance through genuine disc-to-disc transfers and coasting
    # between contacts. Never let the table, tray, or robot link the chain.
    moving = set()
    for name in TOKENS:
        pose, old, velocity = poses[name], previous.get(name), velocities[name]
        if ((pose is not None and old is not None and dt > 0 and
             np.linalg.norm(pose[:3] - old[:3]) > 0.003 * dt) or
            (velocity is not None and np.linalg.norm(velocity[:3]) > 0.003)):
            moving.add(name)
    seeds = set(direct)
    for name in TOKENS:
        last = state['driveTime'][name]
        if (last is not None and t - last <= COAST_GAP and name not in external
                and (name in moving or any(name in edge for edge in edges))):
            seeds.add(name)
    connected = contact_connected_components(edges, seeds, allowed=MOVERS)

    location = {}
    for name in TOKENS:
        pose, old = poses[name], previous.get(name)
        if pose is None:
            state['driveTime'][name] = None
            location[name] = None
            continue
        overhang, gap = _location(pose, vertices[name], tray)
        location[name] = (overhang, gap)
        if name in external and name not in direct:
            state['driveTime'][name] = None
        elif name in direct or (name in connected and name in moving):
            state['driveTime'][name] = t
        last = state['driveTime'][name]
        driven = last is not None and t - last <= COAST_GAP
        if old is not None and driven and name in moving:
            # Meaningful measured transport towards the tray, not contact with
            # a stationary token. Tangential rearrangement is unrestricted.
            center = tray[0][:2]
            progress = (np.linalg.norm(old[:2] - center) -
                        np.linalg.norm(pose[:2] - center))
            state['progress'][name] += max(0.0, float(progress))
            if overhang <= FOOTPRINT_TOL:
                old_overhang, _ = _location(old, vertices[name], tray)
                if old_overhang > FOOTPRINT_TOL:
                    state['entryByTool'][name] = True
        if overhang > FOOTPRINT_TOL + 0.003:
            state['entryByTool'][name] = False

    # Geometry checks use the complete transformed disc hull and the actual
    # floor elevation. A supported disc may be tilted or touch another disc or
    # a sidewall; no particular order, alignment, or final ruler pose is imposed.
    seated = all(loc is not None and loc[0] <= FOOTPRINT_TOL and
                 abs(loc[1]) <= FLOOR_TOL for loc in location.values())
    if seated:
        row = {'t': float(t), 'poses': [poses[name].tolist() for name in TOKENS]}
        window = state['window']
        if window and abs(t - window[-1]['t']) < 1e-9:
            window[-1] = row
        else:
            window.append(row)
        state['window'] = [row for row in window
                           if t - row['t'] <= WINDOW_SECONDS + 1e-9]
    else:
        state['window'] = []
    state['previous'] = {name: pose.tolist() for name, pose in poses.items()
                         if pose is not None}
    state['time'] = float(t)
    return location, velocities


def _settling(window, velocities):
    if not window:
        return False, 0.0, None, None
    duration = float(window[-1]['t'] - window[0]['t'])
    poses = np.asarray([row['poses'] for row in window], dtype=float)
    distances = np.linalg.norm(poses[:, :, :3] - poses[0, :, :3], axis=-1)
    dots = np.abs(np.sum(poses[:, :, 3:] * poses[0, :, 3:], axis=-1))
    translation = float(distances.max())
    rotation = float(2.0 * np.arccos(np.clip(dots, 0.0, 1.0)).max())
    # Position and orientation drift are the main settling criteria. Broad
    # instantaneous guards avoid mistaking large ongoing motion for rest but
    # do not restart the dwell for individual contact-solver velocity spikes.
    speed_ok = all(velocities[name] is not None and
                   np.linalg.norm(velocities[name][:3]) <= 0.06 and
                   np.linalg.norm(velocities[name][3:]) <= 8.0 for name in TOKENS)
    stable = (duration >= SETTLE_SECONDS - 1e-9 and len(window) >= 3 and
              translation <= 0.003 and rotation <= 0.15 and speed_ok)
    return bool(stable), duration, translation, rotation


def evaluate(task, facts, state):
    parameters, bindings = task.parameters, task.bindings
    geometry = parameters['geometry']
    object_paths = {name: parameters['objectPaths'][entity]
                    for name, entity in bindings.items()}
    tray = _tray_geometry(geometry, bindings)
    vertices = {name: np.asarray(geometry[bindings[name]]['localHullVertices'], dtype=float)
                for name in TOKENS}
    io = parameters['io']
    rate = float(io['clock']['physicsRateHz'])
    control_rate = float(io['clock']['controlRateHz'])
    actor_paths = facts.get('runtimeContext', {}).get('contactActorPaths', {}).get('contacts_headers')
    if not actor_paths:
        actor_paths = io['streams']['contacts_headers'].get('actorPaths', parameters.get('actorPaths', []))
    agents = external_agent_paths(facts)

    if facts['phase'] == 'reset':
        state = _fresh_state()
        sample = _snapshot(facts.get('initialSnapshot'))
        location, velocities = _advance(sample, _time(sample, rate, 0.0), state,
                                         actor_paths, object_paths, agents, vertices, tray)
    else:
        if state is None:
            state = _fresh_state()
        before = _snapshot(facts.get('truthBefore'))
        if state['time'] is None:
            _advance(before, _time(before, rate, 0.0), state, actor_paths,
                     object_paths, agents, vertices, tray)
        start = state['time']
        physical = facts.get('physicalSamples') or []
        after = _snapshot(facts.get('truthAfter'))
        end = _time(after, rate, start + 1.0 / control_rate)
        location, velocities = {}, {}
        for index, raw in enumerate(physical):
            sample = _snapshot(raw)
            t = _time(sample, rate, start + (index + 1) / rate)
            if t < state['time'] - 1e-9:
                continue
            location, velocities = _advance(sample, t, state, actor_paths,
                                            object_paths, agents, vertices, tray)
        # The control-boundary truth is also a real measurement. If it is the
        # same tick as the final physical sample, do not count extra dwell time.
        if after.get('streams'):
            end = max(end, state['time'])
            location, velocities = _advance(after, end, state, actor_paths,
                                            object_paths, agents, vertices, tray)
        elif not physical:
            location, velocities = _advance(after, end, state, actor_paths,
                                            object_paths, agents, vertices, tray)

    stable, duration, translation, rotation = _settling(state['window'], velocities)
    details = {}
    all_seated = True
    all_pushed = True
    unknown = False
    for name in TOKENS:
        loc = location.get(name)
        seated = (None if loc is None else bool(loc[0] <= FOOTPRINT_TOL and
                                               abs(loc[1]) <= FLOOR_TOL))
        pushed = (bool(state['entryByTool'][name] and
                       state['progress'][name] >= MIN_PUSH_PROGRESS)
                  if state['contactObserved'] else None)
        details[name] = {'insideOnFloor': seated, 'toolMediatedEntry': pushed,
                         'toolProgressM': state['progress'][name],
                         'overhangM': None if loc is None else loc[0],
                         'bottomGapM': None if loc is None else loc[1]}
        all_seated = all_seated and seated is True
        all_pushed = all_pushed and pushed is True
        unknown = unknown or seated is None or pushed is None or velocities.get(name) is None
    success = bool(all_seated and all_pushed and stable)
    if not success and unknown:
        success = None
    details.update({'allOnTrayFloor': bool(all_seated) if not any(
                        details[name]['insideOnFloor'] is None for name in TOKENS) else None,
                    'allToolMediated': bool(all_pushed) if state['contactObserved'] else None,
                    'settled': stable if not unknown else None,
                    'settleDurationS': duration,
                    'maxTranslationM': translation, 'maxRotationRad': rotation})
    reward = None if success is None else float(success)
    return {'state': state, 'result': {'success': success,
                                      'terminated': success is True,
                                      'reward': reward, 'details': details}}
