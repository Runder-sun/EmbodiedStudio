"""Independent fixtures for producer-side reuse."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class ProducerInputTests(unittest.TestCase):
    def test_manifest_reuses_link_and_detects_changed_file_or_replaced_path(self):
        from examples import export_inputs as inputs
        with tempfile.TemporaryDirectory() as tmp:
            a,b = (Path(tmp)/v for v in ('first','next'))
            a.mkdir(); b.mkdir()
            (a/'same').write_bytes(b'abc')
            os.link(a/'same', b/'same')
            cache = Path(tmp)/'draft-cache.json'
            first = inputs.manifest_files(a, ['same'], cache)
            with patch.object(inputs, '_stream_digest', side_effect=AssertionError('unexpected reread')):
                self.assertEqual(inputs.manifest_files(b, ['same'], cache),first)
            (b/'same').write_bytes(b'xyz')
            self.assertEqual(inputs.manifest_files(b, ['same'], cache)[0]['sha256'],hashlib.sha256(b'xyz').hexdigest())
            (b/'same').unlink(); (b/'same').symlink_to(a/'same')
            with self.assertRaises(ValueError):inputs.manifest_files(b,['same'],cache)

    def test_draft_witness_corruption_or_readonly_directory_still_returns_fresh_rows(self):
        from examples import export_inputs as inputs
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'release'; root.mkdir()
            (root/'sample').write_bytes(b'abc')
            witness=Path(tmp)/'witness.json'; witness.write_bytes(b'{')
            with patch.object(inputs.tempfile, 'NamedTemporaryFile', side_effect=PermissionError('readonly')):
                rows=inputs.manifest_files(root, ['sample'], witness)
            self.assertEqual(rows,[{'path':'sample','bytes':3,'sha256':hashlib.sha256(b'abc').hexdigest()}])

    def test_manifest_preserves_producer_order_for_existing_digests(self):
        from examples import export_inputs as inputs
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'release'
            root.mkdir()
            for name in ('beta', 'alpha'):
                (root/name).write_bytes(b'content')
            rows = inputs.manifest_files(root, ['beta','alpha'], Path(tmp)/'witness.json')
            self.assertEqual([row['path'] for row in rows], ['beta','alpha'])

    def test_pixel_reuse_verifies_changes_and_protects_shared_pixels(self):
        import numpy as np
        from PIL import Image
        from examples import export_inputs as inputs
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); p=root/'frame.png'; Image.new('RGB',(3,2),'blue').save(p)
            digest=hashlib.sha256(p.read_bytes()).hexdigest()
            cache=inputs.FramePixels(root)
            a=cache.read('frame.png',digest)
            with patch.object(Image,'open',side_effect=AssertionError('decoded again')):
                self.assertIs(a,cache.read('frame.png',digest))
            self.assertFalse(a.flags.writeable)
            np.testing.assert_array_equal(a[0,0],[0,0,255])
            Image.new('RGB',(3,2),'red').save(p)
            with self.assertRaises(ValueError):cache.read('frame.png',digest)

    def test_glb_writes_without_assembling_a_second_container(self):
        from runtime import simulation
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'preview.glb'
            with patch.object(Path,'write_bytes',side_effect=AssertionError('whole container copy')):
                simulation._write_glb(p,{'asset':{'version':'2.0'}},bytearray(b'abcd'))
            self.assertEqual(simulation._glb_document(p),({'asset':{'version':'2.0'}},b'abcd'))
