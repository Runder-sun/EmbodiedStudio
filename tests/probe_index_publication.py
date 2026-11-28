"""Measure index publication on the isolated long-recording fixture."""
from contextlib import ExitStack
import os
from pathlib import Path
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
