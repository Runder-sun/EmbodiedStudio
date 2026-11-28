import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event
from time import monotonic

from runtime import policy_batch
from tests.probe_two_group_service import Scheduler, intersection


class TwoGroupScheduling(unittest.TestCase):
    def run_case(self, mode):
        with ExitStack() as stack:
            scheduler = Scheduler()
            scheduler.install(stack)
            pool = stack.enter_context(ThreadPoolExecutor(2))
            preparing_b = Event()
            acknowledged = []

            def work(group, step, row):
                if group == 1:
                    preparing_b.set()

                def publish(pairs):
                    if group == 0 and step == 0 and mode == 'overlap':
                        self.assertTrue(preparing_b.wait(3))
                    return {i: True for i in pairs}

                policy_batch.run_policy_batch(1, lambda i, submit: submit(i), publish)
                row['returned'] = monotonic()

            rows = scheduler.execute(pool, mode, 0, 3, work, acknowledged.append)
        self.assertEqual(len(acknowledged), 6)
        for group in range(2):
            own = [row for row in rows if row['group'] == group]
            self.assertEqual([row['step'] for row in own], [0, 1, 2])
            self.assertTrue(all(a['returned'] <= b['start'] for a, b in zip(own, own[1:])))
        pubs = sorted(rows, key=lambda row: row['pubStart'])
        self.assertTrue(all(a['pubEnd'] <= b['pubStart'] for a, b in zip(pubs, pubs[1:])))
        return intersection(rows)

    def test_separate_groups_can_prepare_during_publication(self):
        self.assertGreater(self.run_case('overlap'), 0)

    def test_serial_control_never_overlaps(self):
        self.assertEqual(self.run_case('serial'), 0)

    def test_preparation_error_releases_coordinator_without_acknowledging(self):
        def fail(*args):
            raise ValueError('preparation failed')
        with ThreadPoolExecutor(2) as pool:
            with self.assertRaisesRegex(ValueError, 'preparation failed'):
                Scheduler().execute(pool, 'overlap', 0, 1, fail, lambda row: self.fail('unexpected ack'))
