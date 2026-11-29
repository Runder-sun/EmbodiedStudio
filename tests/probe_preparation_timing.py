"""Qualification only: disjoint per-lane timings outside the unchanged durable publication."""
import argparse
from collections import Counter
from contextlib import ExitStack
import gzip
import inspect
import json
from pathlib import Path
import sys
from threading import local
from time import monotonic_ns, thread_time_ns
from unittest.mock import patch

from runtime import policy_batch, records, worker


class Timing:
    def __init__(self):
        self.active = local()
        self.cycles = []

    def mark(self, name):
        self.active.events.append((name, monotonic_ns(), thread_time_ns()))

    def install(self, stack):
        # Insert timing boundaries only in this process's copy of the installed method.
        import textwrap

        source = textwrap.dedent(inspect.getsource(records.Recorder._commit))
        fact_projection = '_cycle_fact_view' if 'facts = _cycle_fact_view(' in source else 'cycle_facts'
        anchors = [
            ('        _validate_cycle(cycle,', 'validateCycle'),
            (f'    facts = {fact_projection}(', 'buildFacts'),
            ('    staged, status, error = _score_preview(', 'score'),
            ('    facts_digest = _physical_digest(', 'digestAndFields'),
            ("            self.file.write(encode_committed_cycle(cycle)+'\\n')", 'encodeRow'),
            ('        changes = dict(committedCycles=', 'encodeIndex'),
            (
                "                atomic_json(self.directory/'records.json', next_index, encoded=encoded, staged_publish=",
                'stageIndex',
            ),
        ]
        for needle, label in anchors:
            assert source.count(needle) == 1, needle
            space = needle[: len(needle) - len(needle.lstrip())]
            source = source.replace(needle, space + f"mark('{label}')\n" + needle)
        needle = "self.file.write(encode_committed_cycle(cycle)+'\\n')"
        source = source.replace(
            needle,
            "line = encode_committed_cycle(cycle)+'\\n'\n            mark('stageRow')\n            self.file.write(line)",
        )
        ns = {**records.__dict__, 'mark': self.mark}
        exec(compile(source, '<qualification:Recorder._commit>', 'exec'), ns)
        stack.enter_context(patch.object(records.Recorder, '_commit', ns['_commit']))

        for method, label in [('_exchange', 'scoreExchange'), ('_prepare_arrays', 'scoreArrays')]:
            op = getattr(worker.RubricSession, method)

            def measured(obj, *args, _op=op, _label=label, **kw):
                if not hasattr(self.active, 'events'):
                    return _op(obj, *args, **kw)
                self.mark(_label)
                try:
                    return _op(obj, *args, **kw)
                finally:
                    self.mark('score')

            stack.enter_context(patch.object(worker.RubricSession, method, measured))

        group = records.commit_group
        batch = policy_batch.run_policy_batch

        def timer(count, write, flush):
            cycle = self.current
            cycle['batch'] = monotonic_ns()

            def lane(i, submit):
                events = self.active.events = []
                cycle['lanes'][i] = events
                self.mark('build')

                def staged(pair):
                    self.mark('waitForPublish')
                    try:
                        return submit(pair)
                    finally:
                        self.mark('acceptAndClose')

                try:
                    return write(i, staged)
                finally:
                    self.mark('done')
                    del self.active.events

            def publish(staged):
                cycle['pubStart'] = monotonic_ns()
                try:
                    return flush(staged)
                finally:
                    cycle['pubEnd'] = monotonic_ns()

            return batch(count, lane, publish)

        stack.enter_context(patch.object(policy_batch, 'run_policy_batch', timer))

        def commit(pool, requests):
            self.current = {'lanes': {}, 'start': monotonic_ns()}
            result = group(pool, requests)
            self.current['end'] = monotonic_ns()
            self.cycles.append(self.current)
            if len(self.cycles) in (16, 64, 256, 1014):
                totals = Counter()
                for cycle in self.cycles:
                    totals.update(summarize(cycle)[0])
                print(
                    json.dumps(
                        dict(
                            profileCycles=len(self.cycles),
                            criticalSeconds={k: v / 1e9 for k, v in totals.items()},
                        )
                    ),
                    flush=True,
                )
            return result

        stack.enter_context(patch.object(records, 'commit_group', commit))


def summarize(cycle):
    lanes = list(cycle['lanes'].values())

    def ready(events):
        return next(w for name, w, _ in events if name == 'waitForPublish')

    last = max(lanes, key=ready)
    tail = max(lanes, key=lambda e: e[-1][1])
    finish = next(w for name, w, _ in tail if name == 'acceptAndClose')
    critical = Counter(
        preDispatch=cycle['batch'] - cycle['start'],
        laneStart=last[0][1] - cycle['batch'],
        readyDispatch=cycle['pubStart'] - ready(last),
        wake=finish - cycle['pubEnd'],
        acceptAndClose=tail[-1][1] - finish,
        join=cycle['end'] - tail[-1][1],
    )
    cpu = Counter()
    for (name, w, c), (_, w2, c2) in zip(last, last[1:]):
        if name == 'waitForPublish':
            break
        critical[name] += w2 - w
    for events in lanes:
        for (name, w, c), (_, w2, c2) in zip(events, events[1:]):
            if name != 'waitForPublish':
                cpu[name] += c2 - c
    assert min(critical.values()) >= 0
    assert sum(critical.values()) == cycle['end'] - cycle['start'] - (cycle['pubEnd'] - cycle['pubStart'])
    return critical, cpu


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--lanes', type=int, choices=(8, 16, 32), default=32)
    args = parser.parse_args()
    args.shards = 1
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import probe_record_service

    trace = Timing()
    with ExitStack() as stack:
        trace.install(stack)
        probe_record_service.run(args)
    assert len(trace.cycles) == 1014 and all(len(c['lanes']) == args.lanes for c in trace.cycles)
    with gzip.open(args.output / 'prepare.jsonl.gz', 'xt', compresslevel=3) as out:
        for c in trace.cycles:
            summarize(c)
            out.write(json.dumps(c, separators=(',', ':')) + '\n')


if __name__ == '__main__':
    main()
