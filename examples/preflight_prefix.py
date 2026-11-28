"""Keep byte-exact JSONL preflight versions in one private append-only staging file."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile


def save_prefix(source, backing, receipt):
    """Consume a binary stream from byte zero. Receipts for successive prefixes are immutable."""
    backing, receipt = Path(backing), Path(receipt)
    if backing.parent.resolve() != receipt.parent.resolve() or backing.name == receipt.name:
        raise ValueError('the backing file and separate receipt must share a staging directory')
    digest = hashlib.sha256()
    length = 0
    last = b''
    with backing.open('a+b') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0, os.SEEK_END)
        existing = stream.tell()
        stream.seek(0)
        published = False
        try:
            while block := source.read(1024 * 1024):
                shared = min(len(block), max(0, existing - length))
                if shared and stream.read(shared) != block[:shared]:
                    raise ValueError('prefix diverged; use a new staging file for this branch')
                if shared < len(block):
                    stream.write(block[shared:])
                length += len(block)
                last = block[-1:]
                digest.update(block)
            if length and last != b'\n':
                raise ValueError('a snapshot must end on a complete JSONL line')
            stream.flush()
            os.fsync(stream)
            record = {'file': backing.name, 'bytes': length, 'sha256': digest.hexdigest()}
            with tempfile.NamedTemporaryFile(dir=receipt.parent, delete=False) as pending:
                temp = Path(pending.name)
                try:
                    pending.write((json.dumps(record) + '\n').encode())
                    pending.flush()
                    os.fsync(pending)
                    try:
                        os.link(temp, receipt)
                        published = True
                    except FileExistsError:
                        if json.loads(receipt.read_bytes()) != record:
                            raise ValueError('preflight receipt already refers to different bytes')
                finally:
                    temp.unlink(missing_ok=True)
        except Exception:
            # No receipt was published. Preserve the complete backing file seen on entry.
            if not published:
                stream.truncate(existing)
            raise
    return record


def read_prefix(receipt):
    """Iterate through the complete prefix to verify its declared length and digest."""
    receipt = Path(receipt)
    record = json.loads(receipt.read_bytes())
    filename, remaining = record['file'], record['bytes']
    if Path(filename).name != filename or type(remaining) is not int or remaining < 0:
        raise ValueError('invalid preflight receipt')
    digest = hashlib.sha256()
    with (receipt.parent / filename).open('rb') as stream:
        while remaining:
            block = stream.read(min(remaining, 1024 * 1024))
            if not block:
                raise ValueError('truncated preflight prefix')
            digest.update(block)
            remaining -= len(block)
            yield block
    if digest.hexdigest() != record['sha256']:
        raise ValueError('preflight prefix digest mismatch')
