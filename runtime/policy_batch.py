"""Run independent policy clients against one simulation thread and one shared physical tick."""
from concurrent.futures import Future, ThreadPoolExecutor
from queue import Queue
from threading import Lock


def run_policy_batch(count, policy, advance):
    """Each client can have one outstanding action. Only advance touches the native stage."""
    if count < 1:
        raise ValueError('an active policy is required')
    events = Queue()
    lock = Lock()
    pending = {}
    closed = False

    def client(index):
        def submit(action):
            response = Future()
            with lock:
                if closed:
                    raise RuntimeError('shared physical execution stopped')
                if index in pending:
                    raise RuntimeError('policy already has a pending action')
                pending[index] = response
                events.put((index, action, response))
            return response.result()

        try:
            return policy(index, submit)
        finally:
            events.put((index, None, None))

    active = set(range(count))
    with ThreadPoolExecutor(count) as pool:
        try:
            clients = [pool.submit(client, index) for index in range(count)]
            while active:
                group = {}
                while group.keys() != active:
                    index, action, response = events.get()
                    if response is None:
                        clients[index].result()
                        active.remove(index)
                    else:
                        group[index] = action
                if group:
                    results = advance(group)
                    if results.keys() != group.keys():
                        raise RuntimeError('batch results differ from requesting policies')
                    with lock:
                        for index, value in results.items():
                            pending.pop(index).set_result(value)
            return [job.result() for job in clients]
        finally:
            with lock:
                closed = True
                for response in pending.values():
                    response.set_exception(RuntimeError('shared physical execution stopped'))
