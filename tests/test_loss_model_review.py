import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from flask import Flask

from modules.frequency_loss_validation import FrequencyLossValidation
from modules.catalog_motor_loss import loss_contract
from modules.calibrated_motor_execution import execution_support
from modules.loss_model_review import LossModelReview, create_loss_model_review_routes
from modules.material_loss_reference import MaterialLossReference
from modules.reviewed_motor_loss import decode_snapshot, snapshot_bytes
from modules.system_data import WorkpackStore, json_bytes, workpack_bytes
from modules.system_data_reference_evidence import collect_reference_package


class LossModelReviewTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.store = WorkpackStore(Path(self.temporary.name))
        self.catalog = MaterialLossReference(Path(__file__).resolve().parents[1])
        self.frequency = FrequencyLossValidation(self.store)
        self.service = LossModelReview(self.store, self.catalog)
        self.coefficients = dict(Kh=.004, Kc=.00005, Ke=.0003)
        self.raw = ('frequency_Hz,peak_B_T,specific_loss_W_per_kg\n' + ''.join(
            f'{f},{b},{self.loss(f,b)}\n' for b in (.2,1.7) for f in (50,75,100,150,200))).encode()
        self.form = dict(source_reference='Analytic training fixture', reported_grade='B30P105', direction='RD',
                         specimen_id='fitting-specimen', one_series='yes', holdout_frequency_Hz='100',
                         shared_B_fit='yes', fixed_classical_kc='.00005')
        self.fit = self.frequency.save(self.form,'original.csv',self.raw)
        self.observation_form = dict(source_reference='Separate declared measurement fixture',reported_grade='B30P105',
                                     specimen_id='test-specimen',one_series='yes',direction='RD')

    def loss(self,f,b):
        return .004*f*b*b + .00005*f*f*b*b + .0003*(f*b)**1.5

    def observation(self, multiplier=1):
        return ('frequency_Hz,peak_B_T,specific_loss_W_per_kg\n' + ''.join(
            f'50,{b},{self.loss(50,b)*multiplier}\n' for b in (.1,.4,1.6,1.8))).encode()

    def test_preserves_coefficients_on_changed_external_values_and_excludes_extrapolation(self):
        records = [self.service.save(self.fit['id'],self.observation_form,'other.csv',self.observation(multiplier))
                   for multiplier in (1,2)]
        first, second = [self.service.read(record['id'])[1] for record in records]
        self.assertEqual(first['models'], second['models'])
        self.assertEqual(first['inside_points'],2)
        self.assertEqual(first['extrapolated_points'],2)
        for model in ('nonnegative','fixed_classical'):
            for key, expected in self.coefficients.items():
                self.assertAlmostEqual(first['models'][model]['coefficients_mass'][key],expected,places=12)
            self.assertAlmostEqual(first['summary'][model]['mean_absolute_relative_pct'],0,places=9)
            self.assertAlmostEqual(second['summary'][model]['mean_absolute_relative_pct'],50,places=9)
            self.assertEqual(first['summary'][model]['points'],2)
        with zipfile.ZipFile(io.BytesIO(self.store.read(records[0]['id'])[1])) as archive:
            self.assertEqual(archive.read('original/loss_table.csv'),self.observation())
            self.assertEqual(archive.read('source/frequency_fit.zip'),self.store.read(self.fit['id'])[1])
        meta, _ = collect_reference_package(self.store,dict(id=records[0]['id'],sha256=records[0]['sha256']))
        self.assertEqual(meta['kind'],'loss_coefficient_review')
        self.assertFalse(meta['joined_to_other_results'])
        self.assertEqual(meta['source_fit']['id'],self.fit['id'])

    def test_real_observed_B_energy_units_and_unknown_direction_survive_reopen(self):
        raw = ('frequency_Hz,peak_B_T,observed_peak_B_T,specific_energy_loss_J_per_kg\n'
               f'50,.3,.31,{self.loss(50,.31)/50}\n').encode()
        form = dict(self.observation_form,direction='unspecified',peak_tolerance_T='.02')
        record = self.service.save(self.fit['id'],form,'cycle_energy.csv',raw)
        reopened = LossModelReview(WorkpackStore(Path(self.temporary.name)),self.catalog)
        _, report = reopened.read(record['id'])
        self.assertFalse(report['direction_alignment_verified'])
        self.assertFalse(report['specimen_identity_match_verified'])
        self.assertAlmostEqual(report['points'][0]['used_B_T'],.31)
        self.assertAlmostEqual(report['summary']['fixed_classical']['mean_absolute_relative_pct'],0,places=9)
        self.assertAlmostEqual(report['points'][0]['input_energy_per_cycle'],self.loss(50,.31)/50)

    def test_prevents_repackaged_training_subset_wrong_grade_direction_and_units(self):
        subset = b'frequency_Hz,peak_B_T,specific_loss_W_per_kg\r\n'+self.raw.splitlines()[1]+b'\r\n'
        with self.assertRaisesRegex(ValueError,'重复了拟合记录的原点'):
            self.service.save(self.fit['id'],self.observation_form,'renamed.csv',subset)
        for form, expected in [(dict(self.observation_form,reported_grade='B27R090'),'牌号须一致'),
                               (dict(self.observation_form,direction='TD'),'测量方向不同')]:
            with self.assertRaisesRegex(ValueError,expected):
                self.service.save(self.fit['id'],form,'other.csv',self.observation())
        for column in (b'peak_J_T',b'volume_loss_W_per_m3'):
            original = b'peak_B_T' if column.startswith(b'peak_') else b'specific_loss_W_per_kg'
            with self.assertRaisesRegex(ValueError,'B 峰值和质量损耗'):
                self.service.save(self.fit['id'],self.observation_form,'other.csv',self.observation().replace(original,column))

    def test_normal_form_error_result_and_saved_source_are_available(self):
        app = Flask(__name__,template_folder=str(Path(__file__).resolve().parents[1]/'templates'))
        app.register_blueprint(create_loss_model_review_routes(self.service))
        client = app.test_client()
        address = '/frequency-loss-validation/'+self.fit['id']+'/review'
        self.assertEqual(client.get(address).status_code,200)
        failed = client.post(address,data=self.observation_form)
        self.assertEqual(failed.status_code,400)
        self.assertIn('请选择另一份损耗测量',failed.get_data(as_text=True))
        response = client.post(address,data=dict(self.observation_form,loss_table=(io.BytesIO(self.observation()),'review.csv')))
        self.assertEqual(response.status_code,303)
        content = client.get(response.location)
        self.assertEqual(content.status_code,200)
        self.assertIn('原目录系数',content.get_data(as_text=True))
        self.assertIn('范围外 2 点',content.get_data(as_text=True))
        with zipfile.ZipFile(io.BytesIO(self.store.read(response.location.rsplit('/',1)[1])[1])) as archive:
            self.assertIn('source/frequency_fit.zip',archive.namelist())
        _, source = self.frequency.read(self.fit['id'])
        self.assertEqual(source['original']['bytes'],len(self.raw))

    def test_motor_snapshot_preserves_mass_law_units_and_old_catalog_contract(self):
        record = self.service.save(self.fit['id'],self.observation_form,'review.csv',self.observation())
        blob = self.store.read(record['id'])[1]
        raw = snapshot_bytes(blob,'fixed_classical')
        decoded = decode_snapshot(raw)
        self.assertEqual(decoded['chosen']['coefficients_mass']['Kc'],self.coefficients['Kc'])
        grade = 'B30P105'
        metadata = dict(native_quality=dict(material_id=grade),prediction_mode='known_anchor_calibration',
                        excluded_grades=[],RD_anchor_weights={grade:1},TD_anchor_weights={grade:1},thickness_mm=.30)
        material = dict(curves=dict(mass_density_kg_per_m3=7650,conductivity_S_per_m=2e6,core_loss_equiv_cut_depth_m=.00030))
        catalog_raw, _ = self.catalog.snapshot()
        baseline = loss_contract(catalog_raw,metadata,material)
        applied = loss_contract(raw,metadata,material)
        self.assertEqual(baseline,loss_contract(catalog_raw,metadata,material))
        self.assertEqual(applied['reference_kind'],'published_multifrequency_fit_with_external_review')
        for key, expected in self.coefficients.items():
            self.assertAlmostEqual(applied['coefficients'][key],expected*7650,places=9)
        self.assertFalse(applied['frequency_extrapolated'])
        self.assertEqual(applied['review_id'],record['id'])
        self.assertEqual(applied['external_review']['inside_points'],2)
        name = 'v8_2_cycle1_RD_equivalent_intrinsic_fine100_catalog_loss_v1'
        self.assertNotIn('modules/reviewed_motor_loss.py',execution_support(name,baseline))
        self.assertIn('modules/reviewed_motor_loss.py',execution_support(name,applied))
        with self.assertRaisesRegex(ValueError,'牌号不符'):
            loss_contract(raw,dict(metadata,native_quality=dict(material_id='B27R095'),thickness_mm=.27,
                                   RD_anchor_weights={'B27R095':1},TD_anchor_weights={'B27R095':1}),material)

    def test_rehashed_external_claim_cannot_replace_the_frozen_fitted_coefficients(self):
        record = self.service.save(self.fit['id'],self.observation_form,'review.csv',self.observation())
        with zipfile.ZipFile(io.BytesIO(self.store.read(record['id'])[1])) as archive:
            files = {name:archive.read(name) for name in archive.namelist() if name!='manifest.json'}
        report = json.loads(files['loss_model_review.json'])
        report['models']['fixed_classical']['coefficients_mass']['Kh'] = 100
        files['loss_model_review.json'] = json_bytes(report)
        with self.assertRaisesRegex(ValueError,'保存拟合不同'):
            snapshot_bytes(workpack_bytes(files),'fixed_classical')


if __name__ == '__main__':
    unittest.main()
