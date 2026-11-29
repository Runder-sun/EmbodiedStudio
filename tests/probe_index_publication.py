"""Measure index publication on the isolated long-recording fixture."""
import argparse
from contextlib import ExitStack
import gzip
import json
import os
from pathlib import Path
import sys
from time import monotonic_ns
from unittest.mock import patch

from runtime import policy_batch, records

PHASES = ('trajectorySync', 'indexSync', 'replace', 'directorySync')


class PublicationTrace:
    def __init__(self):
        self.files = {}
        self.names = {}
        self.directories = {}
        self.cycles = []
        self.cohorts = []

    @staticmethod
    def observe(op, lookup):
        def measured(key, *args):
            slot = lookup.get(key)
            if slot is None:
                return op(key, *args)
            lane, phase = slot
            start = monotonic_ns()
            try:
                return op(key, *args)
            finally:
                lane[phase] = (start, monotonic_ns())

        return measured

    def install(self, stack):
        if hasattr(records, '_replace_ready_indexes'):
            replace_ready = records._replace_ready_indexes

            def counted(ready, staged, errors):
                if ready:
                    self.cohorts.append((len(self.cycles), len(ready)))
                return replace_ready(ready, staged, errors)

            stack.enter_context(patch.object(records, '_replace_ready_indexes', counted))
        for owner, name, lookup in [
            (os, 'fsync', self.files),
            (Path, 'replace', self.names),
            (records, '_sync_directory', self.directories),
        ]:
            stack.enter_context(patch.object(owner, name, self.observe(getattr(owner, name), lookup)))
        original = policy_batch.run_policy_batch

        def traced(count, write, flush):
            def publish(staged):
                lanes = {}
                for i, (raw_fd, index_fd, temp, dest) in staged.items():
                    row = lanes[i] = {}
                    self.files.update({raw_fd: (row, 'trajectorySync'), index_fd: (row, 'indexSync')})
                    self.names[temp] = row, 'replace'
                    self.directories[dest.parent] = row, 'directorySync'
                start = monotonic_ns()
                try:
                    return flush(staged)
                finally:
                    end = monotonic_ns()
                    self.cycles.append((start, end, lanes))
                    self.files.clear()
                    self.names.clear()
                    self.directories.clear()

            return original(count, write, publish)

        stack.enter_context(patch.object(policy_batch, 'run_policy_batch', traced))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--lanes', type=int, choices=(8, 16, 32), default=32)
    args = parser.parse_args()
    args.shards = 1
    # The independent reader is executed from the original fixture under its frozen PYTHONPATH.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import probe_record_service

    trace = PublicationTrace()
    with ExitStack() as stack:
        trace.install(stack)
        probe_record_service.run(args)
    assert len(trace.cycles) == probe_record_service.CYCLES
    for start, end, lanes in trace.cycles:
        assert len(lanes) == args.lanes
        for row in lanes.values():
            assert row.keys() == set(PHASES)
            assert start <= min(row[k][0] for k in PHASES)
            assert max(row['trajectorySync'][1], row['indexSync'][1]) <= row['replace'][0]
            assert row['replace'][1] <= row['directorySync'][0] <= row['directorySync'][1] <= end
    with gzip.open(args.output / 'publication.jsonl.gz', 'xt', compresslevel=3) as file:
        for cycle in trace.cycles:
            file.write(json.dumps(cycle, separators=(',', ':')) + '\n')
    if trace.cohorts:
        assert sum(size for _, size in trace.cohorts) == args.lanes * probe_record_service.CYCLES
        (args.output / 'cohorts.json').write_text(json.dumps(trace.cohorts))


if __name__ == '__main__':
    main()
