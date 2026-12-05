import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock,patch

from modules.material_library import sha
from tools import export_motor_loss_components as exporter


class ExportMotorLossComponentsTest(unittest.TestCase):
    def test_export_closes_only_owned_copy_using_the_installed_release_parameter(self):
        self.run_export()

    def test_unexpected_project_is_preserved_and_cleanup_error_is_recorded(self):
        self.run_export(unexpected=True)

    def test_save_failure_keeps_the_verified_official_csv_identity(self):
        self.run_export(save_fails=True)

    def run_export(self, unexpected=False, save_fails=False):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source_case = root/'source/case'
            source_case.mkdir(parents=True)
            original = source_case/'motor.aedt'
            original.write_bytes(b'SERIALIZED_SYNTHETIC_PROJECT')
            (source_case/'motor.aedtresults').mkdir()
            (source_case/'motor.aedtresults/test.dat').write_bytes(b'FAKE_RESULT')
            output = root/'export'
            source = dict(id='bhexec_aaaaaaaaaaaa',result_available=True,catalog_loss={'fixture':True},
                          aedt_version='2025.1',design='Motor-CAD 2',result=dict(solved_project_sha256=sha(original.read_bytes()),
                          catalog_loss_native_scope=dict(inserts=['Insert'])))
            chain = SimpleNamespace(execution=SimpleNamespace(path=lambda identity:root/'source'))
            desktop = Mock()
            desktop.odesktop.GetProjectList.return_value = ['motor','Other'] if unexpected else ['motor']
            desktop.odesktop.GetActiveProject.return_value.GetPath.return_value = str(output/'case')
            desktop.release_desktop.return_value = True
            app = Mock()
            app.save_project.return_value = not save_fails
            expected = [f'{kind}(Insert)' for kind in ('CoreLoss','HysteresisLoss','EddyCurrentLoss','ExcessLoss')]
            expected += ['CoreLoss(Stator)','CoreLoss(Rotor_1)','CoreLoss','EddyCurrentLoss','ExcessLoss','HysteresisLoss']
            app.post.available_report_quantities.return_value = expected
            identity = dict(pid=999999999,create_time=1)
            def create(project, settings, folder):
                self.assertEqual(project,output/'case/motor.aedt')
                self.assertEqual(folder,output)
                (output/'desktop_session.json').write_text(json.dumps(dict(identity=identity,closed=False)),encoding='utf8')
                return desktop,identity
            def report(app,name,expressions,path):
                self.assertEqual(expressions,expected)
                self.assertEqual(path,output/'Official Loss Components.csv')
                path.write_bytes(b'OFFICIAL_CSV_FIXTURE')
            with patch.object(exporter,'create_session',side_effect=create),patch.object(exporter,'open_app',return_value=app), \
                 patch.object(exporter,'export_report',side_effect=report),patch.object(exporter,'identity_status',return_value='alive'), \
                 patch.object(exporter,'require_native_pid'):
                cwd = Path.cwd()
                try:
                    os.chdir(root)
                    if unexpected:
                        with self.assertRaisesRegex(ValueError,'出现其他工程'):
                            exporter.export_components(chain,source,Path('export'),'com')
                    elif save_fails:
                        with self.assertRaisesRegex(RuntimeError,'未确认保存副本'):
                            exporter.export_components(chain,source,Path('export'),'com')
                    else:
                        receipt = exporter.export_components(chain,source,Path('export'),'com')
                        self.assertEqual(receipt['new_native_solves'],0)
                finally:
                    os.chdir(cwd)
            self.assertEqual(original.read_bytes(),b'SERIALIZED_SYNTHETIC_PROJECT')
            saved = json.loads((output/'export_receipt.json').read_bytes())
            self.assertEqual(saved['csv_sha256'],sha(b'OFFICIAL_CSV_FIXTURE'))
            self.assertTrue(saved['csv_export_completed'])
            self.assertEqual(saved['project_copy_saved'],not save_fails)
            app.save_project.assert_called_once_with()
            if save_fails:
                self.assertEqual(saved['status'],'failed')
            if unexpected:
                desktop.release_desktop.assert_not_called()
                self.assertEqual(saved['cleanup_status'],'needs_attention')
                self.assertFalse(json.loads((output/'desktop_session.json').read_bytes())['closed'])
            else:
                desktop.release_desktop.assert_called_once_with(close_projects=True,close_on_exit=True)
                self.assertEqual(saved['cleanup_status'],'closed')
                self.assertTrue(json.loads((output/'desktop_session.json').read_bytes())['closed'])


if __name__ == '__main__':
    unittest.main()
