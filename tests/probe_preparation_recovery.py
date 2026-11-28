"""Reattach the joint-only qualification recorder to an existing durable prefix."""
from copy import deepcopy
from runtime import records


def attach(stack, lane, idx, previous, environment, task, grade):
    # Restore this known joint-only fixture from its durable row and explicit rubric state.
    # Bootstrap in an EMPTY directory: Recorder.__init__ opens its raw path for writing.
    from runtime.worker import RubricSession
    from tempfile import TemporaryDirectory

    scratch = stack.enter_context(TemporaryDirectory(dir=lane))
    session = RubricSession(task, grade, max_seconds=900, record_root=lane)
    stack.callback(session.close)
    rec = records.Recorder(
        scratch,
        io=environment['io'],
        recording=task.recording,
        task=environment['tasks'][0],
        pack_small_arrays=True,
    )
    rec.begin(idx['initialSnapshot'], session)
    rec.file.close()
    rec.directory = lane
    rec.file = (lane / 'transitions.jsonl').open('a')
    stack.callback(rec.close, 'interrupted')
    rec.cycles, rec.physical_steps, rec.index = idx['committedCycles'], idx['physicalSteps'], idx
    rec._committed_observation = deepcopy(previous['nextObservation'])
    rec._committed_truth = deepcopy(previous['truthAfter'])
    session.state, session.last_result = deepcopy(previous['rubricState']), deepcopy(previous['rubricResult'])
    assert not any(records.array_references(previous))
    return rec
