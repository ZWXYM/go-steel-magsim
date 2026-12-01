import csv
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask

from modules.catalog_motor_loss import OBJECT_REPORT, PROTOCOL
from modules.motor_loss_basis import MotorLossBasis, create_motor_loss_basis_routes, rescale_basis
from modules.system_data import WorkpackStore, sha256


class MotorLossBasisTest(unittest.TestCase):
    def test_exact_linear_rescaling_preserves_fixed_loss_and_checks_identifiability(self):
        report = dict(time_ms=[0,5,10],source_coefficients=dict(Kh=2,Kc=4,Ke=1,Y=2,Kdc=0),
                      insert_components_W=dict(HysteresisLoss=[0,2,2],EddyCurrentLoss=[0,4,4],ExcessLoss=[0,1,1]),fixed_loss_W=[3,3,3])
        result = rescale_basis(report,dict(Kh=4,Kc=2,Ke=0,Y=2,Kdc=0))
        self.assertEqual(result['insert_W'],[0,6,6])
        self.assertEqual(result['fixed_W'],[3,3,3])
        self.assertEqual(result['total_mean_W'],7.5)
        self.assertEqual(rescale_basis(report,report['source_coefficients'])['total_mean_W'],8.25)
        for extra in (dict(Y=1.5),dict(Kdc=2),dict(Ke=-1),dict(Kh=float('nan'))):
            with self.assertRaises(ValueError):
                rescale_basis(report,dict(report['source_coefficients'],**extra))
        report['source_coefficients']['Ke'] = 0
        with self.assertRaisesRegex(ValueError,'源场解的 Ke 为零'):
            rescale_basis(report,dict(Kh=2,Kc=4,Ke=1,Y=2,Kdc=0))

    def test_normal_import_binds_source_objects_and_reopens_comparison_without_requiring_source_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source,raw = self.fixture(root)
            class SavedExecution:
                def get(self, identity):
                    if identity != source['id']:
                        raise ValueError('unknown fixture')
                    return source
                def records(self):
                    return [source]
                def path(self, identity):
                    return root/identity
            packages = WorkpackStore(root/'packages')
            service = MotorLossBasis(SavedExecution(),packages)
            models = dict(solved=dict(coefficients=source['catalog_loss']['coefficients']),
                          catalog=dict(coefficients=dict(Kh=4,Kc=2,Ke=0,Y=2,Kdc=0)))
            app = Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'templates'))
            app.register_blueprint(create_motor_loss_basis_routes(service))
            client = app.test_client()
            with patch.object(service,'_models',return_value=models):
                response = client.post('/motor-loss-basis',data=dict(source=source['id'],components=(io.BytesIO(raw),'official.csv')))
            self.assertEqual(response.status_code,303)
            self.assertEqual(client.get(response.location).status_code,200)
            basis = response.location.rsplit('/',1)[1]
            result = client.post(response.location+'/compare',data=dict(model=['solved','catalog']))
            self.assertEqual(result.status_code,303)
            self.assertIn('7.5',client.get(result.location).get_data(as_text=True))
            _, report = service.read_comparison(result.location.rsplit('/',1)[1])
            self.assertEqual(report['metrics'][1]['delta_total_from_solved_W'],-.75)
            self.assertTrue(report['same_field_history'])
            self.assertEqual(report['new_native_solves'],0)
            with self.assertRaisesRegex(ValueError,'不同的系数'):
                service.compare(basis,['catalog','catalog'])
            redirected = client.get('/motor-loss-basis?source='+source['id'])
            self.assertEqual(redirected.location,response.location)
            with patch.object(service.execution,'get',side_effect=ValueError('original file unavailable')):
                self.assertEqual(service.read_basis(basis)[1]['source_execution'],source['id'])

    def test_fabricated_total_or_component_split_cannot_pass_native_closure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source,raw = self.fixture(root)
            class SavedExecution:
                def get(self, identity):return source
                def path(self, identity):return root/identity
            service = MotorLossBasis(SavedExecution(),WorkpackStore(root/'packages'))
            for index,message in ((1,'官方 CSV 不一致'),(2,'未与对象或总 CoreLoss 闭合')):
                rows = list(csv.reader(io.StringIO(raw.decode())))
                column = rows[0].index('CoreLoss [W]' if index==1 else 'HysteresisLoss(Insert) [W]')
                rows[2][column] = str(float(rows[2][column])+1)
                stream = io.StringIO(newline='');csv.writer(stream).writerows(rows)
                with self.assertRaisesRegex(ValueError,message):
                    service.save_basis(source['id'],'changed.csv',stream.getvalue().encode())
            self.assertEqual(service.packages.records(),[])

    @staticmethod
    def fixture(root):
        identity = 'bhexec_aaaaaaaaaaaa'
        path = root/identity/OBJECT_REPORT
        path.parent.mkdir(parents=True)
        path.write_bytes(b'Time [ms],CoreLoss(Insert) [W],CoreLoss(Stator) [W],CoreLoss(Rotor_1) [W]\n0,0,1,2\n5,7,1,2\n10,7,1,2\n')
        source = dict(id=identity,result_available=True,measurement_protocol=PROTOCOL,
                      catalog_loss=dict(grade='B30P105',coefficients=dict(Kh=2,Kc=4,Ke=1,Y=2,Kdc=0)),
                      result=dict(solved_project_sha256='a'*64,metrics=dict(time_ms=[0,5,10],T_avg_Nm=2,torque_numerical_acceptance=True),
                        loss_estimate_metrics=dict(object_report=dict(status='exported'),traces_W=dict(CoreLoss=[3,10,10]),
                          csv_hashes={OBJECT_REPORT:sha256(path.read_bytes())}),
                        catalog_loss_native_scope=dict(core_loss_effect_on_field=False,inserts=['Insert'],core_loss_objects=['Insert','Stator','Rotor_1'])))
        fields=['Time [ms]','CoreLoss(Insert) [W]','HysteresisLoss(Insert) [W]','EddyCurrentLoss(Insert) [W]',
                'ExcessLoss(Insert) [W]','CoreLoss(Stator) [W]','CoreLoss(Rotor_1) [W]','CoreLoss [W]',
                'HysteresisLoss [W]','EddyCurrentLoss [W]','ExcessLoss [W]']
        rows=[[0,0,0,0,0,1,2,3,0,0,0],[5,7,2,4,1,1,2,10,2,4,1],[10,7,2,4,1,1,2,10,2,4,1]]
        stream=io.StringIO(newline='');writer=csv.writer(stream);writer.writerow(fields);writer.writerows(rows)
        return source,stream.getvalue().encode()


if __name__ == '__main__':
    unittest.main()
