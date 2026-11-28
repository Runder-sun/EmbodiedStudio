"""Read and write joint tensors in episode order on a shared native articulation view."""
import numpy as np


_READERS = {
    'joint_positions': 'get_dof_positions',
    'joint_velocities': 'get_dof_velocities',
    'joint_position_targets': 'get_dof_position_targets',
    'joint_velocity_targets': 'get_dof_velocity_targets',
    'joint_efforts': 'get_dof_efforts',
}
_DRIVES = {
    'joint_position': ('set_dof_position_targets', 'get_dof_position_targets'),
    'joint_velocity': ('set_dof_velocity_targets', 'get_dof_velocity_targets'),
    'joint_effort': ('set_dof_efforts', 'get_dof_efforts'),
}


def _read_native(view, getter, joints, **selection):
    value = getattr(view, getter)(dof_indices=joints, **selection)
    array = np.asarray(value.numpy() if hasattr(value, 'numpy') else value)
    if array.dtype.kind not in 'fiu' or not np.isfinite(array).all():
        raise ValueError('invalid native readback: '+getter)
    return array


def write_verified(view, primitive, joints, submitted, *, label=None, **selection):
    setter, getter = _DRIVES[primitive]
    getattr(view, setter)(submitted, dof_indices=joints, **selection)
    actual = _read_native(view, getter, joints, **selection)
    if actual.shape != submitted.shape or not np.array_equal(actual, submitted):
        message = 'native actuator target readback differs from the submitted command'
        raise ValueError(message+(': '+label if label else ''))
    return actual


class JointBatch:
    def __init__(self, view, roots, joints):
        paths = list(view.paths)
        if not roots or len(paths) != len(roots) or len(set(roots)) != len(roots) or set(roots) != set(paths):
            raise ValueError('native articulation rows differ from episode roots')
        names = list(view.dof_names)
        if not joints or len(set(joints)) != len(joints) or not set(joints).issubset(names):
            raise ValueError('invalid native joint selection')
        self.view = view
        self.indices = [names.index(name) for name in joints]
        self.episode_rows = [paths.index(root) for root in roots]
        self.native_rows = np.argsort(self.episode_rows)
        self.shape = (len(roots), len(joints))

    def read(self, reader):
        values = _read_native(self.view, _READERS[reader], self.indices)
        if values.shape != self.shape:
            raise ValueError('invalid native joint observation batch')
        return values[self.episode_rows]

    def write(self, primitive, targets, *, lanes=None):
        values = np.asarray(targets)
        shape = self.shape if lanes is None else (len(lanes), self.shape[1])
        if values.shape != shape or not np.isfinite(values).all():
            raise ValueError('invalid native joint command batch')
        if lanes is not None:
            if len(set(lanes)) != len(lanes) or any(type(i) is not int or not 0 <= i < self.shape[0] for i in lanes):
                raise ValueError('invalid or duplicate episode index')
            rows = [self.episode_rows[i] for i in lanes]
            return write_verified(self.view, primitive, self.indices, values, indices=rows)
        actual = write_verified(self.view, primitive, self.indices, values[self.native_rows])
        return actual[self.episode_rows]


def sample_streams(batches, io):
    """Read the frozen joint streams once across all articulation instances."""
    ports = {(spec['source']['path'], tuple(spec['source']['joints'])): batches[name]
             for name, spec in io['ports'].items()}
    values = {}
    for spec in io['streams'].values():
        source = spec['source']
        key = source['reader'], source['path'], tuple(source['joints'])
        if key not in values:
            values[key] = ports[key[1:]].read(key[0])
    return values


class RigidBatch:
    """Read bodies once per tick and express each position in its own translated world."""
    def __init__(self, view, paths_by_body, origins):
        self.view = view
        self.origins = np.asarray(origins)
        paths = list(view.paths)
        expected = [p for values in paths_by_body.values() for p in values]
        if (len(set(expected)) != len(expected) or len(paths) != len(expected) or set(paths) != set(expected)
                or self.origins.ndim != 2 or self.origins.shape[1] != 3 or not np.isfinite(self.origins).all()
                or any(len(values) != len(self.origins) for values in paths_by_body.values())):
            raise ValueError('native rigid view differs from per-episode body bindings')
        indices = {path:i for i,path in enumerate(paths)}
        self.rows = {body:[indices[path] for path in values] for body,values in paths_by_body.items()}

    def read(self, positions, velocities):
        result = {}
        for needed, reader, getter, width in ((positions, 'rigid_pose', self.view.get_world_poses, 7),
                                             (velocities, 'rigid_velocity', self.view.get_velocities, 6)):
            if not needed:
                continue
            parts = [np.asarray(item.numpy() if hasattr(item, 'numpy') else item) for item in getter()]
            values = np.concatenate(parts, axis=1)
            if values.shape != (len(self.view.paths),width) or not np.isfinite(values).all():
                raise ValueError('invalid native rigid state batch')
            for body, rows in self.rows.items():
                selected = values[rows]
                if reader == 'rigid_pose':
                    selected[:,:3] -= self.origins.astype(selected.dtype, copy=False)
                result[reader,body] = selected
        return result
