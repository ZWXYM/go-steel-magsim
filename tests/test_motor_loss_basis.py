import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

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

    def test_uploaded_sine_table_runs_two_folds_from_a_saved_basis_and_retains_exact_inputs(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, raw = self.fixture(root)
            packages = WorkpackStore(root/'packages')
            service = MotorLossBasis(Mock(),packages)
            service.execution.get.return_value = source
            service.execution.path.return_value = root/source['id']
            with patch.object(service,'_models',return_value={'solved':{'coefficients':source['catalog_loss']['coefficients']}}):
                basis = service.save_basis(source['id'],'official.csv',raw)
            service.execution.get.side_effect = ValueError('original case offline')
            app = Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'templates'))
            app.register_blueprint(create_motor_loss_basis_routes(service))
            client = app.test_client()
            route = '/motor-loss-basis/'+basis['id']+'/sine-holdout'
            table = (b'frequency_Hz,peak_B_T,energy_J_m3_per_cycle\n'
                     b'80,.35,12\n80,.8,35\n80,1.4,93\n120,.35,15\n120,.8,43\n120,1.4,111\n')
            def payload(grade):
                return dict(published_grade=grade,source_reference='Sine table specimen A',direction='',specimen='',
                            sine_table=(io.BytesIO(table),'measured.csv'))
            wrong = client.post(route,data=payload('DifferentGrade'))
            self.assertEqual(wrong.status_code,400)
            self.assertIn('牌号须与保存场解牌号一致',wrong.get_data(as_text=True))
            self.assertEqual(len(packages.records()),1)
            result = client.post(route,data=payload('B30P105'))
            self.assertEqual(result.status_code,303)
            self.assertEqual(client.post(route,data=payload('B30P105')).location,result.location)
            loaded = client.get(result.location)
            self.assertEqual(loaded.status_code,200)
            text = loaded.get_data(as_text=True)
            self.assertIn('两频正弦实测留出',text)
            self.assertIn('80 Hz 选参',text)
            artifact = result.location.rsplit('/',1)[-1]
            _, comparison = service.read_comparison(artifact)
            study = comparison['volume_sine_holdout']
            self.assertEqual(study['table']['sha256'],sha256(table))
            self.assertIsNone(study['declared_source']['direction'])
            self.assertIsNone(study['declared_source']['specimen'])
            self.assertEqual(study['fixed_Kc'],source['catalog_loss']['coefficients']['Kc'])
            self.assertEqual(len(comparison['series']),9)
            self.assertEqual(comparison['new_native_solves'],0)
            with ZipFile(io.BytesIO(packages.read(artifact)[1])) as saved:
                self.assertEqual(saved.read('original/volume_sine_loss.csv'),table)
                self.assertEqual(saved.read('source/loss_basis.zip'),packages.read(basis['id'])[1])
                self.assertEqual(len(saved.read('sine_frequency_holdout_points.csv').splitlines()),7)
            def energy_window(location, query):
                with client.get(location+'/window.zip?'+query) as downloaded:
                    self.assertEqual(downloaded.status_code,200)
                    self.assertIn('same_field_loss_window.zip',downloaded.headers['Content-Disposition'])
                    with ZipFile(io.BytesIO(downloaded.data)) as window_zip:
                        self.assertEqual(window_zip.read('source/same_field_loss_comparison.zip'),packages.read(artifact)[1])
                        return json.loads(window_zip.read('window.json'))
            early = energy_window(result.location,'start_ms=0&stop_ms=5')
            late = energy_window(result.location,'start_ms=5&stop_ms=10')
            whole = energy_window(result.location,'start_ms=0&stop_ms=10')
            self.assertEqual(early['sampled_window_ms'],[0,5])
            self.assertEqual(late['n_samples'],2)
            self.assertEqual(early['native_energy_mJ'],32.5)
            self.assertEqual(late['native_energy_mJ'],50.)
            self.assertEqual(whole['native_energy_mJ'],82.5)
            for a,b,total in zip(early['metrics'],late['metrics'],whole['metrics'],strict=True):
                self.assertAlmostEqual(a['total_energy_mJ']+b['total_energy_mJ'],total['total_energy_mJ'],places=10)
            result_page = client.get(result.location+'?start_ms=0&stop_ms=5')
            self.assertEqual(result_page.status_code,200)
            self.assertIn('下载区间时序、能量及原对照',result_page.get_data(as_text=True))
            for query in ('start_ms=0','start_ms=1&stop_ms=4','start_ms=5&stop_ms=5','start_ms=nan&stop_ms=5',
                          'start_ms=-10&stop_ms=5','start_ms=0&stop_ms=30'):
                bad=client.get(result.location+'/window.zip?'+query)
                self.assertEqual(bad.status_code,400)
                self.assertNotIn('Content-Disposition',bad.headers)
            self.assertEqual(len(packages.records()),2)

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
