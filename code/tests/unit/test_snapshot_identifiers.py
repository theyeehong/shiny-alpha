"""Wrong workflow/snapshot IDs must be actionable and never auto-substituted."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from shiny_alpha.data.validation import read_manifest
from shiny_alpha.data.normalization import latest_normalization
from shiny_alpha.interfaces.cli import main
from tests.fixtures.snapshot import create_snapshot,RUN_ID


class SnapshotIdentifierTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='snapshot IDs with spaces ')
        self.addCleanup(self.temp.cleanup)
        self.paths,self.raw=create_snapshot(Path(self.temp.name)/'project')
        self.workflow='20261123T084100Z_workflow'

    def workflow_record(self,snapshot):
        file=self.paths.data/'experiments/data_pipelines'/self.workflow/'pipeline.json'
        file.parent.mkdir(parents=True)
        file.write_text(json.dumps({'workflow_id':self.workflow,'snapshot':snapshot}))

    def test_workflow_id_names_the_exact_registered_snapshot(self):
        self.workflow_record(RUN_ID)
        with self.assertRaisesRegex(ValueError,'workflow ID') as stopped:
            read_manifest(self.paths,self.workflow)
        self.assertIn(RUN_ID,str(stopped.exception))
        self.assertIn('data-pipeline --resume '+self.workflow,str(stopped.exception))

    def test_workflow_without_snapshot_explains_resume_instead_of_guessing(self):
        self.workflow_record(None)
        with self.assertRaisesRegex(ValueError,'no raw snapshot is registered'):
            read_manifest(self.paths,self.workflow)

    def test_unknown_snapshot_lists_local_ids_and_clickable_missing_manifest(self):
        missing='unknown_snapshot'
        with self.assertRaisesRegex(ValueError,'manifest not found') as stopped:
            read_manifest(self.paths,missing)
        message=str(stopped.exception)
        self.assertIn(RUN_ID,message)
        self.assertIn(self.paths.get_display_uri(self.raw.parent/missing/'manifest.json'),message)

    def test_existing_raw_without_normalization_points_to_complete_local_pipeline(self):
        with self.assertRaisesRegex(ValueError,'data-pipeline --snapshot '+RUN_ID):
            latest_normalization(self.paths,RUN_ID)

    def test_missing_experiment_file_is_named_without_loading_credentials(self):
        output=io.StringIO()
        with patch('shiny_alpha.interfaces.cli.load_env',side_effect=AssertionError('No credentials')),redirect_stderr(output):
            result=main(['--project-root',str(self.paths.root),'backtest',RUN_ID,'--universe','all','--strategy','momentum',
                '--allocation','equal_weight','--experiment','missing experiment.toml','--no-pdf','--no-dashboard'])
        self.assertEqual(result,2)
        self.assertIn('Required local file not found',output.getvalue())
        self.assertIn('missing%20experiment.toml',output.getvalue())
        self.assertNotIn('permissions and disk space',output.getvalue())

    def test_present_manifest_still_checks_provider_and_identity(self):
        self.assertEqual(read_manifest(self.paths,RUN_ID)[0],self.raw)
        file=self.raw/'manifest.json'
        content=json.loads(file.read_text())
        content['run_id']='different'
        file.write_text(json.dumps(content))
        with self.assertRaisesRegex(ValueError,'identity/provider'):
            read_manifest(self.paths,RUN_ID)
