import copy
import io
import json
import math
import tempfile
import unittest
import zipfile
from pathlib import Path

from flask import Flask

from modules.catalog_motor_loss import PROTOCOL
from modules.motor_loss_scenarios import MotorLossScenarios, compare_loss_cases, create_motor_loss_scenario_routes
from modules.system_data import WorkpackStore, sha256


def case(identity, multiplier):
    torque = dict(time_ms=[0.,5.,10.],torque_Nm=[0.,1.,4.],T_avg_Nm=5/3,K_T_ripple_pct=240.,
                  torque_numerical_acceptance=False,torque_csv_sha256=sha256(b'Time,torque\n0,0\n5,1\n10,4\n'))
    loss = dict(time_ms=[0.,5.,10.],time_weighted_mean_W=dict(CoreLoss=3*multiplier,StrandedLoss=2.,SolidLoss=0.),
                traces_W=dict(CoreLoss=[0.,4*multiplier,4*multiplier],StrandedLoss=[2.,2.,2.],SolidLoss=[0.,0.,0.]),
                core_loss_breakdown=dict(insert_mean_W=multiplier,other_mean_W=dict(Stator=multiplier,Rotor_1=multiplier)),
                csv_hashes={'case/maxwell_reports/Catalog Losses.csv':sha256(b'Time,loss\n'+str(multiplier).encode())})
    return dict(id=identity,analysis_plan_id='bhanalysis_aaaaaaaaaaaa',result_available=True,measurement_protocol=PROTOCOL,
                requested_protocol=dict(speed_rpm=3000,source_samples=3),material_contract=dict(material_name='SYNTHETIC'),
                catalog_loss=dict(grade='B30P105',reference_version='fixture',coefficients=dict(Kh=1,Kc=2,Ke=3),
                                  source_frequencies_Hz=[50,200],density_kg_per_m3=7650,reference_document=dict(filename='Synthetic fixture')),
                input_hashes=dict.fromkeys(('inputs/motor.aedt','inputs/material.amat','inputs/material.metadata.json'),'a'*64),
                result=dict(metrics=torque,loss_estimate_metrics=loss,model_version='synthetic_loss_fixture',
                            catalog_loss_native_scope=dict(core_loss_objects=['insert','stator','rotor'],core_loss_effect_on_field=False)))


class MotorLossScenarioTest(unittest.TestCase):
    def setUp(self):
        self.base = case('bhexec_aaaaaaaaaaaa',1)
        self.candidate = case('bhexec_bbbbbbbbbbbb',2)

    def test_time_weighted_power_and_object_differences_keep_original_metrics(self):
        report = compare_loss_cases(self.base,self.candidate)
        metrics = {row['metric']:row for row in report['metrics']}
        self.assertAlmostEqual(metrics['T_time_mean_Nm']['baseline'],1.5)
        self.assertAlmostEqual(metrics['T_original_mean_Nm']['baseline'],5/3)
        self.assertAlmostEqual(metrics['P_em_time_mean_W']['candidate'],1.5*100*math.pi)
        self.assertAlmostEqual(metrics['CoreLoss_mean_W']['difference'],3.)
        self.assertAlmostEqual(metrics['CoreLoss_mean_W']['relative_difference_pct'],100.)
        self.assertIsNone(metrics['SolidLoss_mean_W']['relative_difference_pct'])
        self.assertFalse(report['candidate']['torque_numerical_acceptance'])
        self.assertEqual(len(report['series']),6)

    def test_prevents_different_field_input_material_and_native_loss_scope(self):
        for field in ('inputs/motor.aedt','inputs/material.amat','inputs/material.metadata.json'):
            other = copy.deepcopy(self.candidate)
            other['input_hashes'][field] = 'b'*64
            with self.assertRaisesRegex(ValueError,'冻结磁场输入工程'):
                compare_loss_cases(self.base,other)
        changed = copy.deepcopy(self.candidate)
        changed['result']['catalog_loss_native_scope']['core_loss_effect_on_field'] = True
        with self.assertRaisesRegex(ValueError,'损耗对象范围'):
            compare_loss_cases(self.base,changed)
        changed = copy.deepcopy(self.candidate)
        changed['material_contract']['material_name'] = 'other'
        with self.assertRaisesRegex(ValueError,'材料 B–H'):
            compare_loss_cases(self.base,changed)

    def test_archive_and_browser_entry_preserve_exact_source_csv_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            rows = {row['id']:row for row in (self.base,self.candidate)}
            for multiplier,row in enumerate(rows.values(),1):
                case_folder = root/row['id']/'case'
                (case_folder/'reports').mkdir(parents=True)
                (case_folder/'reports/Torque Plots.csv').write_bytes(b'Time,torque\n0,0\n5,1\n10,4\n')
                (case_folder/'maxwell_reports').mkdir()
                (case_folder/'maxwell_reports/Catalog Losses.csv').write_bytes(b'Time,loss\n'+str(multiplier).encode())
            class SavedExecution:
                def get(self, identity):
                    return rows[identity]
                def records(self):
                    return list(rows.values())
                def path(self, identity):
                    return root/identity
            packages = WorkpackStore(root/'packages')
            service = MotorLossScenarios(SavedExecution(),packages)
            app = Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'templates'))
            app.register_blueprint(create_motor_loss_scenario_routes(service))
            client = app.test_client()
            response = client.post('/motor-loss-scenarios',data=dict(baseline=self.base['id'],candidate=self.candidate['id']))
            self.assertEqual(response.status_code,303)
            saved = response.location.rsplit('/',1)[1]
            self.assertIn('电磁机械功率',client.get(response.location).get_data(as_text=True))
            _, blob = packages.read(saved)
            with zipfile.ZipFile(io.BytesIO(blob)) as archive:
                self.assertEqual(archive.read('original/baseline/case/reports/Torque Plots.csv'),b'Time,torque\n0,0\n5,1\n10,4\n')
                self.assertEqual(json.loads(archive.read('motor_loss_comparison.json'))['new_native_solves'],0)
            self.assertEqual(service.save(self.base['id'],self.candidate['id'])['id'],saved)


if __name__ == '__main__':
    unittest.main()
