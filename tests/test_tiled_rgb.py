import unittest
from unittest.mock import Mock

import numpy as np

from runtime.batched_camera import TiledRGB


class TiledReadTests(unittest.TestCase):
    def test_a_new_pure_render_can_change_pixels_at_the_same_physical_reference(self):
        sensor = Mock()
        sensor.camera.paths = ['/view']
        data = np.zeros((1,1,1,3), np.uint8)
        pixel = Mock()
        pixel.numpy.return_value = data
        sensor.get_data.return_value = (pixel, {})
        batch = TiledRGB(sensor, ['/view'], (1,1), object())
        reference = {'referenceTimeNumerator':10000000}
        self.assertEqual(int(batch.rgb('/view', reference)[0,0,0]), 0)
        data[:] = 37
        self.assertEqual(int(batch.rgb('/view', reference)[0,0,0]), 0)
        self.assertEqual(int(batch.read_rendered_pixels()[0,0,0,0]), 37)

    def test_one_sdk_read_per_reference_and_real_view_order(self):
        views = ['/left', '/right', '/third']
        sensor = Mock()
        sensor.camera.paths = [views[1], views[2], views[0]]
        data = np.arange(9, dtype=np.uint8).reshape(3, 1, 1, 3)
        result = Mock()
        result.numpy.return_value = data
        sensor.get_data.return_value = (result, {})
        batch = TiledRGB(sensor, views, (1,1), object())
        for i, path in enumerate(sensor.camera.paths):
            np.testing.assert_array_equal(batch.rgb(path, {'frame': 8}), data[i])
        self.assertEqual(sensor.get_data.call_count, 1)
        batch.rgb(views[0], {'frame': 9})
        self.assertEqual(sensor.get_data.call_count, 2)
        sensor.get_data.return_value = (None, {})
        self.assertIsNone(batch.rgb(views[1], {'frame': 10}))
        sensor.get_data.return_value = (result, {})
        self.assertIsNotNone(batch.rgb(views[1], {'frame': 10}))
        with self.assertRaises(ValueError):
            TiledRGB(sensor, views[:-1], (1,1), object())
