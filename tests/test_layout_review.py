import json
from pathlib import Path
import unittest

from examples.layout_review.measure import measure


class FloorPlanTests(unittest.TestCase):
    def test_recorded_before_and_after_sizes(self):
        path = Path(__file__).resolve().parents[1]/'examples/layout_review/recorded-plans.json'
        cases = json.loads(path.read_text())
        self.assertEqual(set(cases), {'M02', 'M03', 'M08'})
        for case, pair in cases.items():
            for stage, plan in pair.items():
                with self.subTest(case=case, stage=stage):
                    self.assertAlmostEqual(measure(plan)['largestSideM'], plan['observedLargestSideM'])

    def test_off_room_furniture_and_touching_edges(self):
        plan = {'bounds': [-3, -1, 3, 2], 'furniture': {'outside': [-6, -1, -3, 2]}}
        self.assertEqual(measure(plan)['largestSideM'], 3)
        plan['furniture']['divider'] = [-1, -2, 1, 3]
        self.assertEqual(measure(plan)['largestSideM'], 2)
        plan['furniture']['cover'] = [-3, -1, 3, 2]
        self.assertEqual(measure(plan)['largestSideM'], 0)
