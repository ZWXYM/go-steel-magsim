import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

from flask import Blueprint, Flask, jsonify

from modules.motor_waveforms import FILES as WAVEFORMS
from modules.motor_optimization import DEFAULT_CONFIG, MotorOptimization, screen_rows
from modules.motor_screening_comparison import MotorScreeningComparison, create_screening_comparison_routes
from modules.system_data import json_bytes, sha256, verify_package
from modules.system_data_optimization import FILES


LEFT = 'opt_aaaaaaaaaaaa'
RIGHT = 'opt_bbbbbbbbbbbb'
API = '/api/workbench/optimization/screening-comparison'


def input_row(case, material, torque, ripple, iron, accepted=True):
    return dict(case=case, material=material, input_accepted=accepted, input_source='official_CSV_verified',
                input_error=None if accepted else '原数值未通过',
                metrics=dict(T_avg_Nm=torque, K_T_ripple_pct=ripple, P_Fe_W=iron, eta_estimate_pct=93.0))


class MotorScreeningComparisonTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.optimization = MotorOptimization(self.root, self.root / 'optimization', None)
        self.compare = MotorScreeningComparison(self.optimization)
        self.compare.author_catalog.parent.mkdir(parents=True)
        self.compare.author_catalog.write_bytes(json_bytes(dict(cases=[
            {'case': 'ak_ref', 'material': 'AK Reference'}, {'case': 'ns_candidate', 'material': 'NS Candidate'}])))
        a = [input_row('ak_ref', 'ak_ref', 2.0, 50, 20), input_row('ns_candidate', 'ns_candidate', 1.995, 25, 19),
             input_row('failed', 'Unknown', 0, 0, 0, False)]
        b = [input_row('case_01', 'AK Reference', 2.0, 50, 20), input_row('case_02', 'NS Candidate', 2.04, 49, 16)]
        self.save(LEFT, 'v8_2_bound_archive', a)
        self.save(RIGHT, 'scan_dddddddddddd', b)

    def save(self, record_id, dataset, rows, config=None, protocol='v8_2_cycle1', refs=None, torque_ref=None):
        config = DEFAULT_CONFIG | {'min_torque_change_pct': -.5} | (config or {})
        refs = rows if refs is None else refs
        torque_ref = refs[0] if torque_ref is None else torque_ref
        ranked = screen_rows(rows, refs[0], torque_ref, config)
        report = dict(id=record_id, created_utc='2026-12-04T16:00:00Z',
                      dataset=dict(id=dataset, version=dataset+'_v1', measurement_protocol=protocol,
                                   references=refs, rows=rows, scope='原报告范围'),
                      reference=refs[0]['case'], torque_reference=torque_ref['case'], config=config,
                      ranked=ranked, meets_limits_count=sum(row['meets_limits'] for row in ranked),
                      best_case=next((row['case'] for row in ranked if row['meets_limits']), None))
        self.write_report(report)
        return report

    def write_report(self, report):
        folder = self.optimization.storage / report['id']
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'analysis.json').write_bytes(json_bytes(report))
        (folder / 'analysis.md').write_bytes(b'# Original screening')
        (folder / 'ranking.csv').write_bytes(b'case,score\n')
        with ZipFile(folder / 'analysis_bundle.zip', 'w') as bundle:
            for file in FILES[:-1]:
                bundle.writestr(file, (folder / file).read_bytes())

    def test_exact_saved_limits_alias_and_failed_case(self):
        result, _ = self.compare.compare(LEFT, RIGHT)
        self.assertTrue(result['can_align_rules'])
        self.assertFalse(result['same_model_version'])
        self.assertEqual(result['left']['reference_material'], 'AK Reference')
        row, = result['material_pairs']
        self.assertEqual(row['material'], 'NS Candidate')
        self.assertTrue(row['decision_changed'])
        self.assertEqual(row['left']['gates']['ripple']['margin_pctpt'], 20.)
        self.assertEqual(row['right']['gates']['ripple']['margin_pctpt'], -28.)
        self.assertEqual(row['left']['gates']['iron_loss']['actual_pct'], -5.)
        self.assertEqual(row['left']['gates']['iron_loss']['margin_pctpt'], 5.)
        self.assertAlmostEqual(row['right']['gates']['torque']['margin_pctpt'], 2.5)
        failed = next(case for case in result['left']['rows'] if case['case'] == 'failed')
        self.assertIsNone(failed['gates']['ripple']['margin_pctpt'])
        self.assertEqual(failed['reasons'], ['原数值未通过', '指标缺失、非有限或不能用于相对工程评分'])

    def test_distinct_torque_reference_outside_ranked_rows_is_read(self):
        control = input_row('control', 'Control', 2, 50, 21)
        baseline = input_row('baseline', 'Baseline', 1.8, 47, 20)
        row = input_row('variant', 'NS Candidate', 1.9, 35, 18)
        self.save(LEFT, 'v8_1', [row], refs=[control, baseline], torque_ref=baseline)
        view, _ = self.compare.compare(LEFT, RIGHT)
        self.assertEqual(view['left']['torque_reference_material'], 'Baseline')
        self.assertFalse(view['can_align_rules'])
        self.assertEqual(view['material_pairs'], [])
        self.assertGreater(view['left']['rows'][0]['gates']['torque']['actual_pct'], 0)

    def test_different_rule_or_protocol_preserves_both_source_decisions(self):
        rows = [input_row('ref', 'AK Reference', 2, 50, 20), input_row('new', 'NS Candidate', 2, 49, 19)]
        self.save(RIGHT, 'scan_dddddddddddd', rows, config={'min_ripple_reduction_pct': 1}, protocol='periodic_cycle3_v1')
        view, _ = self.compare.compare(LEFT, RIGHT)
        self.assertFalse(view['requirements']['same_config'])
        self.assertFalse(view['requirements']['same_measurement_protocol'])
        self.assertEqual(view['material_pairs'], [])
        self.assertEqual(view['right']['feasible_count'], 1)

    def test_ambiguous_material_is_kept_as_separate_rows(self):
        rows = [input_row('ref', 'AK Reference', 2, 50, 20), input_row('v1', 'NS Candidate', 2, 49, 19),
                input_row('v2', 'NS Candidate', 2, 25, 19)]
        self.save(RIGHT, 'scan_dddddddddddd', rows)
        comparison, _ = self.compare.compare(LEFT, RIGHT)
        self.assertEqual(comparison['ambiguous_materials'], ['NS Candidate'])
        self.assertEqual(comparison['material_pairs'], [])
        self.assertEqual(len(comparison['right']['rows']), 3)

    def test_present_gates_match_original_and_package_binds_both_originals(self):
        report, sources = self.compare.compare(LEFT, RIGHT)
        data = self.compare.bundle(LEFT, RIGHT, report['source_pair_sha256']).read()
        self.assertTrue(verify_package(data)['integrity_verified'])
        with ZipFile(io.BytesIO(data)) as bundle:
            self.assertEqual(json.loads(bundle.read('comparison.json')), report)
            detail = list(csv.DictReader(io.StringIO(bundle.read('constraint_margins.csv').decode('utf-8-sig'))))
            self.assertEqual(len(detail), 15)
            for side in ('left', 'right'):
                for name in FILES:
                    self.assertEqual(bundle.read(f'{side}/{name}'), sources[side][name])
        self.save(RIGHT, 'scan_dddddddddddd', [input_row('ref', 'AK Reference', 2, 50, 20),
                  input_row('new', 'NS Candidate', 2, 47, 19)])
        with self.assertRaisesRegex(ValueError, '来源已变化'):
            self.compare.bundle(LEFT, RIGHT, report['source_pair_sha256'])

    def test_original_pass_flag_with_wrong_gate_is_rejected(self):
        path = self.optimization.artifact(LEFT, 'analysis.json')
        report = json.loads(path.read_bytes())
        report['ranked'][0]['ripple_reduction_pct'] = 28
        self.write_report(report)
        with self.assertRaisesRegex(ValueError, '门限余量不一致'):
            self.compare.compare(LEFT, RIGHT)

    def test_torque_pair_uses_frozen_sources_and_deduplicates_same_baseline(self):
        report = json.loads(self.optimization.artifact(RIGHT, 'analysis.json').read_bytes())
        torque = {'case_01': b'time,torque\n0,1.25\n', 'case_02': b'time,torque\n0,1.5\n'}
        report['dataset']['source_hashes'] = {
            case + '/reports' + chr(92) + 'Torque Plots.csv': sha256(blob) for case, blob in torque.items()}
        self.write_report(report)
        self.compare.waveforms = Mock()
        wave = dict(time_ms=[0], selected_window_ms=[0, 10], accepted=True,
                    measurement_protocol='v8_2_cycle1')
        self.compare.waveforms.torque_source.side_effect = lambda dataset, case: (wave, torque[case])
        _, _, binding = self.compare.saved.read(RIGHT)

        bundle = self.compare.torque_pair(RIGHT, 'case_02', binding).read()
        verify_package(bundle)
        with ZipFile(io.BytesIO(bundle)) as archive:
            self.assertEqual(archive.read('official/candidate.csv'), torque['case_02'])
            self.assertEqual(archive.read('official/ripple_reference.csv'), torque['case_01'])
            self.assertEqual(archive.read('source/analysis.json'), self.optimization.artifact(RIGHT, 'analysis.json').read_bytes())
            metadata = json.loads(archive.read('index.json'))
            self.assertEqual(metadata['roles']['ripple_reference'], metadata['roles']['torque_reference'])
            self.assertEqual(len(archive.namelist()), 5)

        with self.assertRaisesRegex(ValueError, '筛选来源已变化'):
            self.compare.torque_pair(RIGHT, 'case_02', 'stale')
        with self.assertRaisesRegex(ValueError, '缺少已绑定'):
            self.compare.torque_pair(RIGHT, 'case_03', binding)
        with self.assertRaisesRegex(ValueError, '缺少已绑定'):
            self.compare.torque_pair(RIGHT, 'case_01', binding)
        torque['case_02'] = b'time,torque\n0,1.75\n'
        with self.assertRaisesRegex(ValueError, '源哈希或协议不符'):
            self.compare.torque_pair(RIGHT, 'case_02', binding)


    def waveform_fixture(self):
        report = json.loads(self.optimization.artifact(RIGHT, 'analysis.json').read_bytes())
        blobs = {case: {signal: f'{case},{signal}\n'.encode() for signal in WAVEFORMS}
                 for case in ('case_01', 'case_02')}
        report['dataset']['source_hashes'] = {
            case + '/' + WAVEFORMS[signal].replace('/', chr(92)): sha256(blob)
            for case, waves in blobs.items() for signal, blob in waves.items()
        }
        # One file belongs to the current scan but was never bound to this saved analysis.
        report['dataset']['source_hashes'].pop('case_01/maxwell_reports'+chr(92)+'SolidLoss.csv')
        self.write_report(report)
        self.compare.waveforms = Mock()
        native = dict(time_ms=[0, 10], selected_window_ms=[0, 10], accepted=True,
                      model_version='native_model', measurement_protocol='v8_2_cycle1')
        self.compare.waveforms.original_sources.side_effect = lambda dataset, case: (native, blobs[case])
        return report, native, blobs

    def test_waveform_pair_binds_each_source_and_explains_missing_optional_files(self):
        _, native, blobs = self.waveform_fixture()
        native['drive_current_error'] = '原生三相电流与转矩的时间网格不同'
        blobs['case_02'].pop('drive_current')
        _, _, binding = self.compare.saved.read(RIGHT)
        data = self.compare.waveform_pair(RIGHT, 'case_02', binding).read()
        verify_package(data)
        with ZipFile(io.BytesIO(data)) as bundle:
            metadata = json.loads(bundle.read('index.json'))
            self.assertTrue(metadata['shared_time_grid'])
            self.assertEqual(metadata['new_native_solves'], 0)
            self.assertEqual(metadata['source_scope'], '原报告范围')
            self.assertEqual(metadata['roles']['ripple_reference'], metadata['roles']['torque_reference'])
            for role in ('candidate', 'ripple_reference'):
                case = metadata['roles'][role]
                self.assertEqual(case['sample_count'], 2)
                for signal, source in case['files'].items():
                    self.assertEqual(bundle.read(source['package_path']), blobs[case['case']][signal])
                    self.assertEqual(sha256(blobs[case['case']][signal]), source['sha256'])
            self.assertIn('时间网格', metadata['roles']['candidate']['omitted']['drive_current'])
            self.assertIn('未绑定', metadata['roles']['ripple_reference']['omitted']['solid_loss'])
            self.assertEqual(len(bundle.namelist()), 11)
        self.assertEqual(self.compare.waveforms.original_sources.call_count, 2)

    def test_waveform_pair_rejects_modified_sources_or_incomplete_required_binding(self):
        report, _, blobs = self.waveform_fixture()
        _, _, binding = self.compare.saved.read(RIGHT)
        with self.assertRaisesRegex(ValueError, '筛选来源已变化'):
            self.compare.waveform_pair(RIGHT, 'case_02', 'bad')
        blobs['case_02']['core_loss'] = b'changed CSV'
        with self.assertRaisesRegex(ValueError, '源哈希不符'):
            self.compare.waveform_pair(RIGHT, 'case_02', binding)
        report['dataset']['source_hashes'].pop('case_01/maxwell_reports'+chr(92)+'CoreLoss.csv')
        self.write_report(report)
        _, _, binding = self.compare.saved.read(RIGHT)
        with self.assertRaisesRegex(ValueError, '缺少已绑定'):
            self.compare.waveform_pair(RIGHT, 'case_02', binding)

    def test_page_and_read_only_endpoints_use_an_exact_pair(self):
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'templates'))
        parent = Blueprint('workbench', __name__)

        @parent.errorhandler(ValueError)
        def invalid(error):
            return jsonify(error=str(error)), 400

        parent.register_blueprint(create_screening_comparison_routes(self.compare))
        app.register_blueprint(parent)
        client = app.test_client()
        query = {'left': LEFT, 'right': RIGHT}
        page = client.get('/motor-screening-comparison', query_string=query)
        self.assertEqual(page.status_code, 200)
        self.assertIn('NS Candidate', page.get_data(as_text=True))
        self.assertIn('下载原筛选与余量 CSV', page.get_data(as_text=True))
        single = client.get('/motor-screening-comparison', query_string={'left': RIGHT, 'right': ''})
        self.assertEqual(single.status_code, 200)
        markup = single.get_data(as_text=True)
        self.assertIn('保存筛选 · 0 项满足', markup)
        self.assertIn('case_02', markup)
        self.assertNotIn('同牌号判定表', markup)
        self.assertNotIn('ak_ref', markup)
        self.assertEqual(client.get('/motor-screening-comparison',
                                    query_string={'left': [RIGHT, LEFT]}).status_code, 400)
        data = client.get(API, query_string=query).json
        self.assertEqual(client.get(API+'.zip', query_string=dict(query, source=data['source_pair_sha256'])).status_code, 200)
        self.assertEqual(client.get(API+'.zip', query_string=query).status_code, 400)
        self.assertEqual(client.get(API, query_string={'left': LEFT, 'right': LEFT}).status_code, 400)
        self.assertEqual(client.get(API, query_string={'left': [LEFT, RIGHT], 'right': RIGHT}).status_code, 400)
        self.waveform_fixture()
        refresh = client.get('/motor-screening-comparison', query_string={'left': RIGHT})
        self.assertIn('原波形 ZIP', refresh.get_data(as_text=True))
        _, _, binding = self.compare.saved.read(RIGHT)
        wave_url = f'/api/workbench/optimization/{RIGHT}/official-waveforms.zip'
        wave_params = dict(case='case_02', source=binding)
        response = client.get(wave_url, query_string=wave_params)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_store)
        self.assertTrue(verify_package(response.data)['integrity_verified'])
        self.assertEqual(client.get(wave_url, query_string={'case': 'case_02'}).status_code, 400)
        self.assertEqual(client.get(wave_url, query_string=dict(wave_params, case=['case_02', 'case_01'])).status_code, 400)
        self.assertEqual(client.post(wave_url, json=wave_params).status_code, 405)
        self.assertEqual(client.post(API, json=query).status_code, 405)


if __name__ == '__main__':
    unittest.main()
