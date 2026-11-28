"""Control scheduling only. These CPU fixtures do not represent robot physics."""
import unittest

from runtime.policy_batch import run_policy_batch


class PolicyBatchTests(unittest.TestCase):
    def test_unequal_lifetimes_and_independent_feedback(self):
        rounds = []
        def advance(requests):
            rounds.append(dict(requests))
            return {i: value+1 for i, value in requests.items()}
        def policy(i, submit):
            value = i*10
            for _ in range(i+1):
                value = submit(value)
            return value
        self.assertEqual(run_policy_batch(4, policy, advance), [1, 12, 23, 34])
        self.assertEqual([len(group) for group in rounds], [4, 3, 2, 1])
        self.assertEqual(rounds[-1], {3:33})

    def test_native_error_wakes_waiting_policies_and_rejects_subsequent_requests(self):
        final = []
        def policy(i, submit):
            for _ in range(2):
                try:submit(i)
                except RuntimeError:final.append(i)
        def fail(requests):
            raise RuntimeError('physical tick failed')
        with self.assertRaisesRegex(RuntimeError, 'physical tick failed'):
            run_policy_batch(4, policy, fail)
        self.assertEqual(sorted(final), [0,0,1,1,2,2,3,3])

    def test_partial_pool_start_wakes_already_waiting_clients(self):
        from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
        from threading import Event
        from unittest.mock import patch
        started = Event()
        expired = []
        class BoundedWait(Future):
            def result(self, timeout=None):
                started.set()
                try:return super().result(timeout=.5)
                except FutureTimeout:
                    expired.append(True)
                    raise
        class LimitedPool(ThreadPoolExecutor):
            def submit(self, fn, index):
                if index == 1:
                    if not started.wait(2):raise AssertionError('first client never submitted')
                    raise RuntimeError('thread creation failed')
                return super().submit(fn, index)
        with patch('runtime.policy_batch.ThreadPoolExecutor',LimitedPool), patch('runtime.policy_batch.Future',BoundedWait):
            with self.assertRaisesRegex(RuntimeError,'thread creation failed'):
                run_policy_batch(4,lambda i,submit:submit(i),lambda group:group)
        self.assertFalse(expired)

    def test_failed_controller_releases_its_peers(self):
        def policy(i, submit):
            if i==1:raise ValueError('failed before first action')
            submit(i)
        with self.assertRaisesRegex(ValueError, 'failed before first action'):
            run_policy_batch(4, policy, lambda _: self.fail('must wait for actions'))
