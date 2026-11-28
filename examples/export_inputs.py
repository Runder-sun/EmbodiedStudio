"""Generator-side input reuse for draft manifests and image writers."""
from collections import OrderedDict
import errno
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile

if __package__:
    from .read_delivery import open_plain
else:
    from read_delivery import open_plain


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _stream_digest(stream):
    value = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        value.update(block)
    return value.hexdigest()


def manifest_files(directory, names, cache_path, *, include_mode=False):
    """Hash the requested regular files, sharing draft witnesses across hard-linked versions."""
    directory, cache_path = Path(directory).resolve(), Path(cache_path)
    if cache_path.is_symlink() or cache_path.resolve().is_relative_to(directory):
        raise ValueError('keep the draft witness file outside the published directory')
    try:
        prior = json.loads(cache_path.read_bytes())
    except (FileNotFoundError, PermissionError, ValueError):
        prior = {}
    if not isinstance(prior, dict):
        prior = {}
    witnesses, rows = {}, []
    for name in names:
        if name in witnesses:
            raise ValueError('duplicate manifest file: '+name)
        with open_plain(directory, name) as stream:
            info = os.fstat(stream.fileno())
            identity = list(_identity(info))
            witness = prior.get(name)
            if (isinstance(witness, list) and len(witness) == 2 and witness[0] == identity
                    and isinstance(witness[1], str) and len(witness[1]) == 64):
                digest = witness[1]
            else:
                digest = _stream_digest(stream)
            if (list(_identity(os.fstat(stream.fileno()))) != identity or
                    list(_identity((directory/name).lstat())) != identity):
                raise ValueError('file changed during draft manifest construction: '+name)
        witnesses[name] = [identity, digest]
        row = {'path':name, 'bytes':identity[2], 'sha256':digest}
        if include_mode:
            row['mode'] = info.st_mode & 0o777
        rows.append(row)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=cache_path.parent, delete=False) as stream:
            pending = Path(stream.name)
            json.dump(witnesses, stream, separators=(',', ':'))
        os.replace(pending, cache_path)
    except OSError as error:
        if not isinstance(error, PermissionError) and error.errno != errno.EROFS:
            raise
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    return rows


class FramePixels:
    """Read-only RGB pixels for adjacent control boundaries in one export process."""
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.frames = OrderedDict()

    def read(self, name, sha256):
        import numpy as np
        from PIL import Image
        with open_plain(self.directory, name) as stream:
            identity = _identity(os.fstat(stream.fileno()))
            key = (name, sha256, identity)
            pixels = self.frames.get(key)
            if pixels is None:
                data = stream.read()
                if hashlib.sha256(data).hexdigest() != sha256:
                    raise ValueError('source frame digest differs: '+name)
                with Image.open(BytesIO(data)) as image:
                    pixels = np.asarray(image.convert('RGB'))
                pixels.flags.writeable = False
            if _identity(os.fstat(stream.fileno())) != identity:
                raise ValueError('source frame changed while reading: '+name)
        self.frames[key] = pixels
        self.frames.move_to_end(key)
        if len(self.frames) > 4:
            self.frames.popitem(last=False)
        return pixels
