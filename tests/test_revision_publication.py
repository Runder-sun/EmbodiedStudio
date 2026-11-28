"""SYSTEM_VERIFICATION_ONLY. Publication order and interrupted shared behavior writes."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from runtime import worker
from runtime.scene import revision_key


class RevisionPublicationTests(unittest.TestCase):
    def test_an_older_finishing_request_leaves_newer_published_episode_selected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary).resolve(); project=root/'projects/p';project.mkdir(parents=True)
            for index in [2,1]:
                eid='episode'+str(index); jid='job'+str(index)
                d=project/'episodes'/eid;d.mkdir(parents=True)
                job=root/'jobs'/jid;job.mkdir(parents=True)
                task={'hostSubmissionIndex':index}
                (job/'request.json').write_text(json.dumps({'payload':{'generationId':'g','task':task}}))
                (d/'manifest.json').write_text(json.dumps({'publicationJobId':jid}))
                row={'episode':eid,'revision':'rev'+str(index),'artifacts':{'manifest':str((d/'manifest.json').relative_to(root))}}
                worker._publish_latest_episode(root,project,{**task,'generationId':'g'},row)
            self.assertEqual(json.loads((project/'latest_episode.json').read_bytes())['episode'],'episode2')

    def test_retry_recovers_preexisting_unpublished_behavior_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary).resolve();project=root/'projects/p'
            text='def run(env, task): return\n'
            selected={'sourceRef':'b.py','sourceDigest':hashlib.sha256(text.encode()).hexdigest(),'helperDigests':{},'sourceFiles':{'b.py':text}}
            d=project/'behaviors'/revision_key(**{k:selected[k] for k in ('sourceRef','sourceDigest','helperDigests')})
            d.mkdir(parents=True); (d/'b.py').write_text('unfinished')
            worker.behavior_snapshot(root,project,selected,write=True)
            self.assertEqual((d/'b.py').read_text(),text)
            self.assertTrue((d/'manifest.json').is_file())
