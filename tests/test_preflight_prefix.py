import io
from pathlib import Path
import tempfile
import unittest
from examples.preflight_prefix import read_prefix, save_prefix


class PreflightPrefixTests(unittest.TestCase):
    def test_shared_prefixes_remain_readable_after_append_and_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / 'raw.jsonl'
            first = b'0' * (1024 * 1024 + 7) + b'\n'
            final = first + b'1\n'
            for name, data in [('one', first), ('two', final), ('one', first)]:
                save_prefix(io.BytesIO(data), path, root / name)
            self.assertEqual(path.read_bytes(), final)
            self.assertEqual(b''.join(read_prefix(root / 'one')), first)
            self.assertEqual(b''.join(read_prefix(root / 'two')), final)
            for invalid in (b'changed\n', final + b'incomplete'):
                with self.assertRaises(ValueError):
                    save_prefix(io.BytesIO(invalid), path, root / 'bad')
                self.assertFalse((root / 'bad').exists())
                self.assertEqual(path.read_bytes(), final)
            path.write_bytes(b'z' + final[1:])
            with self.assertRaisesRegex(ValueError, 'digest'):
                list(read_prefix(root / 'one'))
