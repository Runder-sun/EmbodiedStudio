"""System qualification only. Attribute group wall time without adding overlapping worker seconds."""
from collections import Counter
from contextlib import ExitStack
from threading import local
from time import perf_counter
from unittest.mock import patch

from runtime import policy_batch, records


class CommitTiming:
    def __init__(self):
        self.wall = Counter()
        self.lane_totals = Counter()
        self.cycles = []
        self.thread = local()

    def install(self, stack: ExitStack):
        def time_lane(name, operation):
            def measured(*args, **kwargs):
                row = getattr(self.thread, 'row', None)
                if row is None:
                    return operation(*args, **kwargs)
                start = perf_counter()
                try:
                    return operation(*args, **kwargs)
                finally:
                    row[name] += perf_counter()-start
            return measured

        for name, function in [('grading', '_score_preview'), ('serialize', 'encode_committed_cycle'),
                               ('factsHash', '_physical_digest')]:
            stack.enter_context(patch.object(records, function, time_lane(name, getattr(records, function))))
        if hasattr(records, '_publish_record_index'):
            publish_index = records._publish_record_index
            sync_directory = records._sync_directory

            def measured_publish(temporary, destination):
                if self.current is None or destination.parent not in self.current['directories']:
                    return publish_index(temporary, destination)
                row = self.current['directories'][destination.parent]
                self.thread.publication = row
                row['publishStart'] = perf_counter()
                try:
                    return publish_index(temporary, destination)
                finally:
                    row['publishEnd'] = perf_counter()
                    del self.thread.publication

            def measured_directory(directory):
                row = getattr(self.thread, 'publication', None)
                if row is None:
                    return sync_directory(directory)
                start = perf_counter()
                try:
                    return sync_directory(directory)
                finally:
                    row['directorySync'] = perf_counter()-start

            stack.enter_context(patch.object(records, '_publish_record_index', measured_publish))
            stack.enter_context(patch.object(records, '_sync_directory', measured_directory))
        original = policy_batch.run_policy_batch

        def measured_group(count, write, flush):
            if self.current is None:
                return original(count, write, flush)
            current = self.current
            def lane(i, submit):
                row = self.thread.row = current['lanes'][i]
                def ready(pair):
                    key = 'directory' if len(pair)==1 else 'file'
                    row[key+'Ready'] = perf_counter()
                    return submit(pair)
                try:
                    return write(i, ready)
                finally:
                    del self.thread.row
            def barrier(pairs):
                key = 'directory' if len(next(iter(pairs.values())))==1 else 'file'
                current[key+'Start'] = perf_counter()
                try:
                    return flush(pairs)
                finally:
                    current[key+'End'] = perf_counter()
            return original(count, lane, barrier)

        self.current = None
        stack.enter_context(patch.object(policy_batch, 'run_policy_batch', measured_group))

    def commit(self, writers, requests, publish):
        started = perf_counter()
        group = self.current = {'lanes':[Counter() for _ in requests]}
        group['directories'] = {r.directory:row for (r,_),row in zip(requests,group['lanes'])}
        try:
            records.commit_group(writers, requests)
        finally:
            self.current = None
        committed = perf_counter()
        publish()
        end = perf_counter()
        last = max(group['lanes'], key=lambda row: row['fileReady'])
        parts = {name:last[name] for name in ('grading','serialize','factsHash')}
        parts['prepareOther'] = last['fileReady']-started-sum(parts.values())
        parts['barrierDispatch'] = group['fileStart']-last['fileReady']
        parts['durableFlush'] = group['fileEnd']-group['fileStart']
        parts['indexDirectoryFlush'] = 0.
        parts['indexPublishAndAccept'] = committed-group['fileEnd']
        if 'publishEnd' in group['lanes'][0]:
            # File pairs overlap with peers' renames. Count only the lane that finishes last.
            finishing = max(group['lanes'],key=lambda row:row['publishEnd'])
            parts['durableFlush'] = finishing['publishStart']-group['fileStart']
            parts['indexDirectoryFlush'] = finishing['directorySync']
            parts['indexPublishAndAccept'] = committed-finishing['publishStart']-finishing['directorySync']
        elif 'directoryEnd' in group:
            ready = max(row['directoryReady'] for row in group['lanes'])
            dispatch = group['directoryStart']-ready
            parts['barrierDispatch'] += dispatch
            parts['indexDirectoryFlush'] = group['directoryEnd']-group['directoryStart']
            parts['indexPublishAndAccept'] -= dispatch+parts['indexDirectoryFlush']
        parts['publishObservation'] = end-committed
        self.wall.update(parts)
        for row in group['lanes']:
            self.lane_totals.update({name:row[name] for name in ('grading','serialize','factsHash')})
        self.cycles.append(parts)
        return end-started

    def result(self):
        return dict(groups=len(self.cycles), criticalWallSeconds=dict(self.wall),
                    cumulativeLaneSeconds=dict(self.lane_totals), cycles=self.cycles)
