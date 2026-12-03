"""The read-only pair view binds both official tables and preserves their original samples."""
import copy
import csv
import io
import json
import math
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

from modules.material_library import sha
from modules.torque_replicates import PHYSICAL_INPUTS, TORQUE_CSV, compare_replicates, replicate_bundle


class TorqueReplicateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.baseline = 'bhexec_aaaaaaaaaaaa'
        self.repeat = 'bhexec_bbbbbbbbbbbb'
        self.records = {}
        self.manager = SimpleNamespace(get=self.records.__getitem__, path=lambda name: self.root / name)
        for ident, torque in ((self.baseline, [1, 2, 3]), (self.repeat, [1, 5, 2])):
            path = self.root / ident / TORQUE_CSV
            path.parent.mkdir(parents=True)
            times = [0, 1, 3]
            raw = ''.join(f'{t},{v}\r\n' for t, v in zip(times, torque))
            path.write_bytes(('Time [ms],-Moving1.Torque [Nm]\r\n'+raw).encode('ascii'))
            self.records[ident] = dict(
                id=ident, status='completed', result_available=True, analysis_plan_id='bhanalysis_aaaaaaaaaaaa',
                measurement_protocol='fixture', requested_protocol={'source_samples': 3},
                aedt_version='2025.1', aedt_transport='com', cores=2, design='Motor-CAD 2', setup='Setup1',
                input_hashes={**{name: 'a'*64 for name in PHYSICAL_INPUTS}, 'inputs/source_bundle.zip':sha(ident.encode())},
                producer_hashes={'worker.py':sha(ident.encode())},
                result={'metrics': dict(time_ms=times, torque_Nm=torque, torque_csv_sha256=sha(path.read_bytes()),
                                        torque_numerical_acceptance=ident==self.baseline)},
            )

    def snapshot(self):
        return {path: path.read_bytes() for path in self.root.rglob('*.csv')}

    def compare(self):
        return compare_replicates(self.manager, self.baseline, self.repeat)

    def test_duration_weights_and_original_csv_bytes(self):
        original = self.snapshot()
        report, sources = self.compare()
        self.assertEqual(report['difference_Nm'], [0, 3, -1])
        self.assertEqual((report['max_abs_difference_Nm'], report['time_of_max_abs_difference_ms']), (3, 1))
        self.assertAlmostEqual(report['time_weighted_mean_difference_Nm'], 3.5/3)
        self.assertAlmostEqual(report['time_weighted_rms_difference_Nm'], math.sqrt(14.5/3))
        self.assertFalse(report['producer_hashes_equal'])
        self.assertFalse(report['repeat']['original_screen_passed'])
        self.assertEqual(report['new_native_solves'], 0)
        with zipfile.ZipFile(replicate_bundle(report, sources)) as archive:
            self.assertEqual(json.loads(archive.read('comparison.json')), report)
            with io.StringIO(archive.read('paired_torque.csv').decode('utf-8')) as stream:
                self.assertEqual([int(row['repeat_minus_baseline_Nm']) for row in csv.DictReader(stream)], [0, 3, -1])
            for path, raw in original.items():
                self.assertEqual(archive.read(path.relative_to(self.root).as_posix()), raw)
        self.assertEqual(self.snapshot(), original)

    def test_rejects_different_input_plan_settings_grid_and_missing_result(self):
        saved = self.records[self.repeat]
        changes = [
            ('result_available', False, '可用'),
            ('analysis_plan_id', 'bhanalysis_bbbbbbbbbbbb', '同一分析计划'),
            ('aedt_transport', 'grpc', '同一分析计划'),
            ('input_hashes', dict(saved['input_hashes'], **{'inputs/motor.aedt':'b'*64}), '原工程或材料'),
            ('catalog_loss', {'reference_version':'fixture'}, '损耗设置'),
            ('result', dict(metrics=dict(saved['result']['metrics'], time_ms=[0, 1.01, 3])), '相同的时间点'),
        ]
        for key, value, message in changes:
            with self.subTest(key=key):
                record = copy.deepcopy(saved)
                self.records[self.repeat] = record
                record[key] = value
                with self.assertRaisesRegex(ValueError, message):
                    self.compare()

    def test_rejects_duplicate_or_mutated_csv(self):
        with self.assertRaisesRegex(ValueError, '不同'):
            compare_replicates(self.manager, self.baseline, self.baseline)
        (self.root / self.repeat / TORQUE_CSV).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, '原表'):
            self.compare()


if __name__ == '__main__':
    unittest.main()
