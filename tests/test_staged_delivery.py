"""Independent transfer fixture, including interruption before the directory is published."""
from pathlib import Path
import json
from unittest.mock import patch
import subprocess
import sys
import tempfile
import unittest
from setup import stage_delivery as stage


class StagedDeliveryTests(unittest.TestCase):
    def test_sender_uses_unchanged_files_but_receiver_verifies_independently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'source'
            root.mkdir()
            (root/'file').write_bytes(b'hello')
            cache = Path(tmp)/'sender-cache.json'
            expected = stage.manifest(root)
            self.assertEqual(stage.manifest(root, cache), expected)
            with patch('examples.export_inputs._stream_digest', side_effect=AssertionError('rehashed on sender')):
                self.assertEqual(stage.manifest(root, cache), expected)
            (root/'file').chmod(0o600)
            self.assertEqual(stage.manifest(root, cache), stage.manifest(root))

    def test_resume_preserves_basis_and_verifies_destination(self):
        command = [sys.executable,'-c','from setup.stage_delivery import receive;receive()']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            dest = root/'projects/p/delivery'
            basis = dest/'v1'
            basis.mkdir(parents=True)
            src = root/'source'
            src.mkdir()
            (basis/'a').write_bytes(b'old')
            (src/'a').write_bytes(b'old123456')
            args = [str(root),'p','v2','v1']
            with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE) as p:
                stage.message(p.stdin,[*args,stage.manifest(src)])
                self.assertEqual(json.loads(p.stdout.readline())['prefixes'][0][0],3)
                stage.message(p.stdin,[3])
                p.stdin.write(b'12')
                p.stdin.close()
                self.assertNotEqual(p.wait(),0)
            self.assertFalse((dest/'v2').exists())
            self.assertEqual(stage.send(src,args,command)['sentBytes'],4)
            self.assertEqual((basis/'a').read_bytes(),b'old')
            self.assertEqual((dest/'v2/a').read_bytes(),b'old123456')
            self.assertEqual(stage.send(src,args,command)['sentBytes'],0)
