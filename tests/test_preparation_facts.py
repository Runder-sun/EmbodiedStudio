import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from runtime import records
from tests import test_records as fixtures


class PreparationFacts(unittest.TestCase):
    def test_grading_and_public_fact_consumers_cannot_mutate_the_record(self):
        with tempfile.TemporaryDirectory() as directory:
            recorder, grader = fixtures.GeneratedRecordTransactions().begin(Path(directory))
            before, after = fixtures.observation(0), fixtures.observation(0.02)
            preview = grader.preview

            def mutate_input(phase, facts):
                response = preview(phase, facts)
                facts['nextObservation']['streams']['q'][0] = 123
                facts['executedAction']['arm'].clear()
                return response

            try:
                with patch.object(grader, 'preview', mutate_input):
                    recorder.commit(
                        before,
                        fixtures.COMMAND,
                        fixtures.COMMAND,
                        after,
                        10,
                        truth_before=before,
                        truth_after=after,
                    )
                rows, _, tail = records.read_transitions(recorder.directory)
                self.assertFalse(tail)
                self.assertEqual(rows[0]['facts']['nextObservation'], after)
                self.assertEqual(rows[0]['facts']['executedAction'], fixtures.COMMAND)
                context = {'layout': {'revision': 'frozen'}}
                detached = records.cycle_facts(rows[0], context)
                detached['nextObservation']['streams']['q'][0] = 999
                detached['runtimeContext']['layout']['revision'] = 'changed'
                self.assertEqual(context['layout']['revision'], 'frozen')
                self.assertEqual(rows[0]['nextObservation'], after)
                self.assertEqual(recorder.committed_observation, after)
            finally:
                recorder.close('completed')
