"""Texture/motor co-design subsystem: models, materials, motor cases, queue, studies and routes.

Uses a small synthetic grain library (built in setUpClass, a few seconds on CPU) and synthetic
Maxwell exports. The thesis-data checks at the end run only when MAGSIM_CODESIGN_LIBRARY points
to the thesis library.npz (and optionally MAGSIM_CODESIGN_CASES to review/maxwell_runs/cases).
"""
import json
import math
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from modules.codesign_compare import Comparisons  # noqa: E402
from modules.codesign_design import run_study, texture_line  # noqa: E402
from modules.codesign_equilibrium import MU0  # noqa: E402
from modules.codesign_library import GrainLibrary, build_library  # noqa: E402
from modules.codesign_materials import (TextureEvaluator, TextureMaterials, aedt_bh, parse_texture,  # noqa: E402
                                        straight_start)
from modules.codesign_metrics import case_metrics, cycle_metrics, loss_cycles  # noqa: E402
from modules.codesign_model import GRADES, CorrelationModel, ReferenceSet, guard_B  # noqa: E402
from modules.codesign_motor import (CodesignMotor, b800_of, read_aedt_material_bh,  # noqa: E402
                                    read_aedt_object_material, read_bh, valid_cycles)
from modules.codesign_objective import (MOTOR_REF_PCT, improvements, material_weights, motor_weights,  # noqa: E402
                                        objective, relation, round3)
from modules.codesign_pareto import recommend  # noqa: E402

FAKE_WORKER = '''
import json, math, sys
from pathlib import Path
folder = Path(sys.argv[1])
cfg = json.loads((folder / 'case.json').read_text(encoding='utf-8'))
P = cfg['period_ms']; n = cfg['steps'] * cfg['cycles']
(folder / 'reports').mkdir(exist_ok=True); (folder / 'maxwell').mkdir(exist_ok=True)
with open(folder / 'reports' / 'Torque Plots.csv', 'w', encoding='utf-8') as f:
    f.write('Time [ms],Moving1.Torque [NewtonMeter]\\n')
    for i in range(n + 1):
        t = i * P / cfg['steps']
        f.write(f'{t},{2.5 + 0.3 * math.sin(2 * math.pi * 6 * t / P)}\\n')
with open(folder / 'maxwell' / 'CoreLoss.csv', 'w', encoding='utf-8') as f:
    f.write('Time [ms],CoreLoss [W]\\n')
    for i in range(n + 1):
        f.write(f'{i * P / cfg["steps"]},{0 if i == 0 else 10}\\n')
(folder / 'worker_result.json').write_text(json.dumps(dict(ok=True)), encoding='utf-8')
'''


def write_torque(path, t_ms, T, unit='NewtonMeter', time_unit='ms'):
    path.parent.mkdir(parents=True, exist_ok=True)
    scale = {'ms': 1.0, 's': 1e-3, 'us': 1e3}[time_unit]
    with open(path, 'w', encoding='utf-8') as f:
        f.write(f'Time [{time_unit}],-Moving1.Torque [{unit}]\n')
        for t, v in zip(t_ms, T):
            f.write(f'{t * scale},{v}\n')


def fake_aedt(path, material, bh_points):
    pts = ', '.join(f'{h}, {b}' for h, b in bh_points)
    path.write_text('\n'.join([
        "$begin 'AnsoftProject'", "\t$begin 'Materials'", f"\t\t$begin '{material}'",
        "\t\t\t$begin 'CoreLossMultiCurveData'", "\t\t\t\tFrequency='50Hz'", "\t\t\t\tPoints[4: 0, 0, 1, 0.5]",
        "\t\t\t$end 'CoreLossMultiCurveData'", "\t\t\t$begin 'permeability'", f"\t\t\t\tPoints[{2 * len(bh_points)}: {pts}]",
        "\t\t\t$end 'permeability'", f"\t\t$end '{material}'", "\t$end 'Materials'",
        "\t$begin 'GeometryPart'", "\t\tName='GOES_V3_01'", f"\t\tMaterialValue='\"{material}\"'", "\t$end 'GeometryPart'",
        "$end 'AnsoftProject'", '']), encoding='utf-8')


class Synthetic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.lib_path = Path(cls.tmp.name) / 'lib.npz'
        build_library(cls.lib_path, n_uniform=300, n_ball=600, n_iter=60, n_grid=200, use_torch=False)
        cls.library = GrainLibrary(cls.lib_path)
        cls.reference = ReferenceSet.load(PROJECT)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)


class MetricTests(unittest.TestCase):
    def test_cycle_metrics_harmonics_ripple_and_units(self):
        P, steps = 10.0, 90
        t = np.arange(3 * steps + 1) * P / steps
        T = 2.0 + 0.2 * np.sin(2 * np.pi * 18 * t / P)
        rows = cycle_metrics(t, T, P)
        self.assertEqual([r['cycle'] for r in rows], [1, 2, 3])
        self.assertTrue(all(r['n'] == 90 for r in rows))
        for r in rows:
            self.assertAlmostEqual(r['T_avg'], 2.0, places=9)
            self.assertAlmostEqual(r['H18'], 0.2, places=9)
            self.assertAlmostEqual(r['rms_pct'], 100 * 0.2 / math.sqrt(2) / 2.0, places=6)
            self.assertEqual(r['outliers'], 0)
        with tempfile.TemporaryDirectory() as d:
            write_torque(Path(d) / 'reports' / 'Torque Plots.csv', t, T * 1000, unit='mNewtonMeter', time_unit='s')
            m = case_metrics(d, P)
            self.assertAlmostEqual(m['cycles'][1]['T_avg'], 2.0, places=9)

    def test_isolated_spike_is_flagged_and_left_out(self):
        P = 10.0
        t = np.arange(181) * P / 90
        T = 2.0 + 0.1 * np.sin(2 * np.pi * 18 * t / P)
        T[100] = 6.0
        rows = cycle_metrics(t, T, P)
        self.assertEqual(rows[0]['outliers'], 0)
        self.assertEqual(rows[1]['outliers'], 1)
        self.assertEqual([c['cycle'] for c in valid_cycles(rows)], [1])
        self.assertEqual([c['cycle'] for c in valid_cycles(rows, 'last')], [])
        peaky = [dict(cycle=k, outliers=6, T_avg=0.63, rms_pct=16.3) for k in (1, 2, 3)]  # periodic: not a failed step
        self.assertEqual([c['cycle'] for c in valid_cycles(peaky, 'last')], [3])

    def test_core_loss_cycle_excludes_time_zero_placeholder(self):
        t = np.arange(91) * 10.0 / 90
        P = np.full(91, 20.0)
        P[0] = 0.0
        self.assertAlmostEqual(loss_cycles(t, P, 10.0)[0]['P_core_W'], 20.0)


class AedtTextTests(unittest.TestCase):
    def test_reads_bh_after_core_loss_curves_and_object_material(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'm.aedt'
            fake_aedt(p, 'Nippon Steel - 23ZDKH75', [(0, 0), (100, 1.5), (1000, 1.9), (10000, 2.0)])
            self.assertEqual(read_aedt_object_material(p, 'GOES_V3_01'), 'Nippon Steel - 23ZDKH75')
            pts = read_aedt_material_bh(p, 'Nippon Steel - 23ZDKH75')
            self.assertEqual(pts[1], (100.0, 1.5))
            self.assertAlmostEqual(b800_of(pts), 1.5 + 0.4 * 700 / 900)
            self.assertIsNone(read_aedt_material_bh(p, 'missing'))

    def test_aedt_curve_rule(self):
        a = aedt_bh([0, 10, 10, 100, 1000, 50000], [0.1, 1.0, 1.0, 1.5, 1.96, 1.96])
        self.assertEqual(tuple(a[0]), (0.0, 0.0))
        self.assertTrue(np.all(np.diff(a[:, 0]) > 0))
        slope = np.diff(a[:, 1]) / np.diff(a[:, 0])
        self.assertTrue(np.all(slope >= 1.0001 * MU0 * (1 - 1e-9)))


class ModelTests(Synthetic):
    def test_guard_and_correlation_model_shapes(self):
        model = CorrelationModel(self.reference, self.library)
        B, details = model.predict(self.reference.params['B27R090'], with_details=True)
        self.assertEqual(B.shape, (2, 26))
        self.assertEqual(B[0, 0], 0.0)
        J = B - MU0 * self.reference.H
        self.assertTrue(np.all(np.diff(J, axis=1) >= -1e-12))
        self.assertTrue(np.all(J <= MU0 * 1.56e6 + 1e-9))
        self.assertIn('RD', details['weights'])
        np.testing.assert_allclose(guard_B(self.reference.H, B[0]), B[0])

    def test_texture_validation(self):
        self.assertEqual(parse_texture({'q': 0.9, 'theta0_deg': 3, 's_deg': 5, 'Si_pct': 3.1}), (0.9, 3.0, 5.0, 3.1))
        for bad in ({'q': 1.5, 'theta0_deg': 3, 's_deg': 5, 'Si_pct': 3}, [0.9, 3, 5], [True, 3, 5, 3], ['a', 3, 5, 3]):
            with self.assertRaises(ValueError):
                parse_texture(bad)

    def test_texture_line_follows_grade_trend(self):
        line = texture_line(self.reference)
        x3 = line[2]
        self.assertEqual(x3['name'], 'X3')
        self.assertAlmostEqual(x3['theta0_deg'], 3.801, places=3)
        self.assertAlmostEqual(x3['s_deg'], 5.801, places=3)


class MaterialCaseStudyTests(Synthetic):
    def make_motor(self):
        mats = TextureMaterials(self.dir / 'materials')
        motor = CodesignMotor(self.dir / 'root', self.dir / 'wb' / 'codesign' / 'motor', PROJECT, mats)
        return mats, motor

    def imported_case1(self, motor, name, material, b_points, T_mean, rms_amp, spike=False):
        d = self.dir / 'runs' / name
        t = np.arange(271) * 10.0 / 90
        T = T_mean + rms_amp * np.sin(2 * np.pi * 18 * t / 10.0)
        if spike:
            T[120] += 5
        write_torque(d / 'reports' / 'Torque Plots.csv', t, T)
        meta = dict(case=name, steps=90, cycles=3, cores=4, insert_material='vacuum' if material == 'vacuum' else 'keep',
                    smooth_bh=True)
        (d / 'case_meta.json').write_text(json.dumps(meta), encoding='utf-8')
        if material != 'vacuum':
            fake_aedt(d / f'{name}.aedt', material, b_points)
        return motor.import_existing(d)

    def test_material_record_and_case_preparation(self):
        mats, motor = self.make_motor()
        ev = TextureEvaluator(self.reference, self.library)
        m = mats.create(ev, texture_line(self.reference)[2], 'X3_test')
        self.assertEqual(set(m['files']), {'curves.csv', 'bh_RD.csv', 'bh_TD.csv', 'material.amat'})
        self.assertEqual(m['nearest_grade'], 'B27R090')
        self.assertIn('engine_identity', m)
        amat = mats.store.file(m['id'], 'material.amat').read_text(encoding='utf-8')
        self.assertIn("$begin 'X3_test'", amat)
        self.assertEqual(amat.count('BHCoordinates') // 2, 2)
        self.assertNotIn('core_loss', amat)
        for name in ('curves.csv', 'bh_RD.csv', 'bh_TD.csv', 'material.amat', 'manifest.json'):
            self.assertNotIn(b'\r', mats.store.file(m['id'], name).read_bytes())
        with self.assertRaises(ValueError):
            mats.create(ev, texture_line(self.reference)[2], 'X3_test')
        with self.assertRaises(ValueError):
            mats.create(ev, texture_line(self.reference)[2], 'bad name')
        with self.assertRaises(ValueError):
            motor.prepare(dict(machine='case2', name='c2', fill=dict(kind='curve', material_id=m['id'])))
        tpl = self.dir / 'tpl.aedt'
        tpl.write_text('$begin x\n$end x\n', encoding='utf-8')
        motor.set_template('case2', tpl)
        c = motor.prepare(dict(machine='case2', name='c2', fill=dict(kind='curve', material_id=m['id'])))
        self.assertEqual(c['config']['ipeak'], '4.9707A')
        self.assertEqual(c['config']['phase'], '-35deg')
        self.assertEqual(c['state']['status'], 'prepared')
        folder = motor.cases.path(c['id'])
        rd = read_bh(mats.store.file(m['id'], 'bh_RD.csv'))
        pts = read_bh(folder / 'insert_bh.csv')
        mu = [b / h for h, b in pts[1:]]
        self.assertEqual(mu, sorted(mu, reverse=True))              # straight start: permeability never rises
        self.assertEqual([p for p in rd if p[0] >= pts[1][0]], pts[1:])  # unchanged above it
        self.assertFalse((folder / 'insert_bh_TD.csv').exists())
        two = motor.prepare(dict(machine='case2', name='c2two', fill=dict(kind='curve2', material_id=m['id'])))
        self.assertTrue((motor.cases.path(two['id']) / 'insert_bh_TD.csv').is_file())
        self.assertIn('insert_bh_TD.csv', two['files'])
        self.assertTrue((folder / 'inserts.json').is_file())
        tpl.write_text('changed', encoding='utf-8')
        self.assertEqual((folder / 'model.aedt').read_text(encoding='utf-8'), '$begin x\n$end x\n')
        for bad in (dict(steps=20), dict(cycles=0), dict(ipeak='5'), dict(phase='35')):
            with self.assertRaises(ValueError):
                motor.prepare(dict(machine='case2', name='c3', fill=dict(kind='vacuum'), **bad))
        with self.assertRaises(ValueError):
            motor.prepare(dict(machine='case2', name='c4', fill=dict(kind='keep')))

    def test_queue_runs_worker_and_computes_metrics(self):
        mats, motor = self.make_motor()
        tpl = self.dir / 'tpl.aedt'
        tpl.write_text('$begin x\n$end x\n', encoding='utf-8')
        motor.set_template('case2', tpl)
        c = motor.prepare(dict(machine='case2', name='q1', fill=dict(kind='vacuum')))
        fake = self.dir / 'fake_worker.py'
        fake.write_text(FAKE_WORKER, encoding='utf-8')
        with patch.object(CodesignMotor, 'aedt_python', return_value=Path(sys.executable)), \
                patch.object(CodesignMotor, '_worker_cmd', lambda self, folder: [sys.executable, str(fake), str(folder)]):
            motor.submit(c['id'])
            with self.assertRaises(ValueError):
                motor.submit(c['id'])
            for _ in range(200):
                if (motor.cases.state(c['id']) or {}).get('status') in ('completed', 'failed'):
                    break
                time.sleep(0.05)
        done = motor.case(c['id'])
        self.assertEqual(done['state']['status'], 'completed', done['state'])
        self.assertEqual(len(done['metrics']['cycles']), 3)
        self.assertAlmostEqual(done['metrics']['cycles'][2]['T_avg'], 2.5, places=6)
        self.assertAlmostEqual(done['metrics']['cycles'][2]['H6'], 0.3, places=6)
        self.assertAlmostEqual(done['metrics']['loss_cycles'][0]['P_core_W'], 10.0)
        for name in ('case.json', 'manifest.json', 'metrics.json'):
            self.assertNotIn(b'\r', (motor.cases.path(c['id']) / name).read_bytes())
        clone = motor.clone(c['id'], 'q1_try2')
        self.assertEqual(clone['state']['status'], 'prepared')

    def test_all_zero_core_loss_is_reported_as_not_computed(self):
        mats, motor = self.make_motor()
        d = self.dir / 'runs' / 'M2L_x1_zero'
        t = np.arange(271) * (1000 / 60) / 90
        write_torque(d / 'reports' / 'Torque Plots.csv', t, 2.5 + 0.1 * np.sin(2 * np.pi * 6 * t / (1000 / 60)))
        (d / 'maxwell').mkdir()
        (d / 'maxwell' / 'CoreLoss.csv').write_text('Time [ms],CoreLoss [W]\n' + ''.join(f'{x},0\n' for x in t), encoding='utf-8')
        (d / 'run.log').write_text('2026-12-10T09:56:53 args ' + json.dumps(dict(fill='vacuum', ipeak='4.9707A', phase='-35deg', steps=90, cycles=3)) + '\n', encoding='utf-8')
        c = motor.import_existing(d)
        self.assertNotIn('loss_cycles', c['metrics'])
        self.assertIn('未计算', c['metrics']['loss_note'])
        self.assertIsNone(motor.summary(c['id'])['P_core_W'])

    def test_failed_worker_marks_case_failed(self):
        mats, motor = self.make_motor()
        tpl = self.dir / 'tpl.aedt'
        tpl.write_text('x', encoding='utf-8')
        motor.set_template('case2', tpl)
        c = motor.prepare(dict(machine='case2', name='f1', fill=dict(kind='vacuum')))
        with patch.object(CodesignMotor, 'aedt_python', return_value=Path(sys.executable)), \
                patch.object(CodesignMotor, '_worker_cmd', lambda self, folder: [sys.executable, '-c', 'raise SystemExit(1)']):
            motor.submit(c['id'])
            for _ in range(200):
                if (motor.cases.state(c['id']) or {}).get('status') in ('completed', 'failed'):
                    break
                time.sleep(0.05)
        self.assertEqual(motor.cases.state(c['id'])['status'], 'failed')

    def test_import_and_study_reproduce_scoring_rules(self):
        mats, motor = self.make_motor()
        bh = lambda b8: [(0, 0), (100, b8 - 0.3), (800, b8), (10000, b8 + 0.1)]
        base = [self.imported_case1(motor, 'nofill_a', 'vacuum', None, 1.84, 0.22),
                self.imported_case1(motor, 'nofill_b', 'vacuum', None, 1.84, 0.22, spike=True)]
        cands = [self.imported_case1(motor, 'g1', 'Grade A', bh(1.82), 1.87, 0.17),
                 self.imported_case1(motor, 'g2', 'Grade B', bh(1.90), 1.875, 0.18),
                 self.imported_case1(motor, 'g3', 'Grade C', bh(1.98), 1.872, 0.19),
                 self.imported_case1(motor, 'no', 'M350', bh(1.45), 1.86, 0.18)]
        self.assertEqual(base[1]['state']['flagged_cycles'], [2])
        self.assertEqual(motor.summary(base[1]['id'])['cycles_used'], [1, 3])
        self.assertAlmostEqual(motor.summary(cands[1]['id'])['B800_RD_T'], 1.90)
        ev = TextureEvaluator(self.reference, self.library)
        res = run_study(motor, ev, dict(baseline=[b['id'] for b in base], candidates=[c['id'] for c in cands],
                                        textures=texture_line(self.reference), engine='generator'))
        rms0 = 100 * 0.22 / math.sqrt(2) / 1.84
        self.assertAlmostEqual(res['baseline']['T_avg'], 1.84, places=9)
        self.assertAlmostEqual(res['baseline']['rms_pct'], rms0, places=6)
        g1 = res['candidates'][0]
        self.assertAlmostEqual(g1['delta']['T_avg'], 100 * (1.87 / 1.84 - 1), places=6)
        self.assertAlmostEqual(g1['delta']['rms_pct'], 100 * (1 - 0.17 / 1.87 / (0.22 / 1.84)), places=6)
        self.assertAlmostEqual(g1['delta']['slot2'], 100 * (1 - 0.17 / 0.22), places=6)
        self.assertAlmostEqual(g1['F']['balanced'], sum(g1['delta'][k] / MOTOR_REF_PCT[k] for k in MOTOR_REF_PCT) / 4, places=9)
        self.assertTrue(g1['F_min']['balanced'] <= g1['F']['balanced'] <= g1['F_max']['balanced'])
        self.assertEqual(len(res['basis_case_ids']), 3)  # non-oriented M350 (B800 < 1.7 T) is not a basis
        self.assertEqual(res['trusted_range']['B800_RD_T'], [1.82, 1.98])
        self.assertEqual(len(res['hypothetical']), 5)
        rec = res['recommendation']['most_trusted']
        if rec:
            h = next(x for x in res['hypothetical'] if x['name'] == rec)
            self.assertTrue(h['trusted'] and h['passes'])
            self.assertEqual(h['support_distance'], min(x['support_distance'] for x in res['hypothetical']
                                                        if x['trusted'] and x['passes']))
        with self.assertRaises(ValueError):
            run_study(motor, ev, dict(baseline=[cands[0]['id']], candidates=[cands[1]['id']]))
        with self.assertRaises(ValueError):
            run_study(motor, ev, dict(baseline=[base[0]['id']], candidates=[cands[1]['id']], focus=12))


    def test_comparison_reuses_finished_cases_and_solves_only_the_missing_ones(self):
        mats, motor = self.make_motor()
        ev = TextureEvaluator(self.reference, self.library)
        m = mats.create(ev, texture_line(self.reference)[2], 'GO_X3')
        self.imported_case1(motor, 'nofill', 'vacuum', None, 1.84, 0.22)
        self.imported_case1(motor, 'nofill_rep', 'vacuum', None, 1.84, 0.22)
        self.imported_case1(motor, 'no', 'M350-50A_20C', [(0, 0), (100, 1.0), (800, 1.45), (10000, 1.7)], 1.86, 0.18)
        tpl = self.dir / 'tpl.aedt'
        tpl.write_text('$begin x\n$end x\n', encoding='utf-8')
        motor.set_template('case1', tpl)
        comp = Comparisons(self.dir / 'cmp', motor)
        ask = dict(kind='four_groups', machine='case1', loads=['5A'], material_id=m['id'])
        plan = comp.plan(ask)
        self.assertEqual([i['status'] for i in plan['items']], ['reuse', 'reuse', 'new', 'new'])
        self.assertEqual(len(plan['items'][0]['case_ids']), 2)
        self.assertEqual(plan['n_new'], 2)
        self.assertGreater(plan['items'][3]['hours'], plan['items'][2]['hours'])
        self.assertEqual(len(motor.cases.ids()), 3)                 # planning creates nothing
        fake = self.dir / 'fake_worker.py'
        fake.write_text(FAKE_WORKER, encoding='utf-8')
        with patch.object(CodesignMotor, 'aedt_python', return_value=Path(sys.executable)), \
                patch.object(CodesignMotor, '_worker_cmd', lambda self, folder: [sys.executable, str(fake), str(folder)]):
            for wrong in (None, 0, 3):
                with self.assertRaises(ValueError):
                    comp.create(dict(ask, confirm_new=wrong))
            self.assertEqual(len(motor.cases.ids()), 3)
            v = comp.create(dict(ask, confirm_new=2))
            for _ in range(400):
                v = comp.get(v['id'])
                if v['done']:
                    break
                time.sleep(0.05)
        self.assertTrue(v['done'], v)
        kinds = [motor.case(r['case_ids'][0])['config']['fill']['kind'] for r in v['rows']]
        self.assertEqual(kinds, ['vacuum', 'keep', 'curve', 'curve2'])
        self.assertNotIn('F', v['rows'][0])
        self.assertEqual(v['rows'][0]['n_cycles'], 6)               # both repeats are pooled
        self.assertAlmostEqual(v['rows'][1]['delta']['T_avg'], 100 * (1.86 / 1.84 - 1), places=6)
        again = comp.plan(ask)
        self.assertEqual((again['n_new'], again['hours']), (0, 0))
        with self.assertRaises(ValueError):
            comp.plan(dict(kind='grades', machine='case1', loads=['5A']))
        with self.assertRaises(ValueError):
            comp.plan(dict(ask, loads=['5A', '']))                  # the same current twice


class ObjectiveTests(unittest.TestCase):
    def test_weights_objective_and_relation(self):
        for w in list(motor_weights().values()) + list(material_weights().values()):
            self.assertAlmostEqual(sum(w.values()), 1)
        self.assertAlmostEqual(motor_weights()['torque']['T_avg'], 0.5)
        self.assertAlmostEqual(motor_weights()['slot']['slot1'], 0.375)
        self.assertAlmostEqual(material_weights()['permeability']['B800_RD'], 0.6)
        base = dict(T_avg=2.0, rms_pct=10.0, slot1=0.2, slot2=0.1)
        d = improvements(dict(T_avg=2.02, rms_pct=9.0, slot1=0.1, slot2=0.11), base)
        for k, v in dict(T_avg=1, rms_pct=10, slot1=50, slot2=-10).items():
            self.assertAlmostEqual(d[k], v)
        self.assertEqual(relation(d), 'trade_off')
        self.assertEqual(relation(improvements(base, base)), 'trade_off')
        self.assertAlmostEqual(objective(MOTOR_REF_PCT, motor_weights()['ripple']), 1)
        self.assertEqual(round3(1.23456), 1.235)

    def test_straight_start_keeps_higher_fields(self):
        t = [(0, 0), (1, 0.001), (10, 0.5), (20, 1.2), (100, 1.5)]
        self.assertEqual(straight_start(t), [(0, 0), (20, 1.2), (100, 1.5)])

    def test_texture_range_and_front(self):
        reference = ReferenceSet.load(PROJECT)

        class Toy:
            H, sha256 = reference.H, 'toy'

            def predict(self, X):
                from modules.codesign_surrogate import support_distance
                X = np.atleast_2d(X)
                P = [reference.params[g] for g in GRADES]
                rd = 1.5 + 0.5 * X[:, 0]
                td = rd - 0.3 * (1 - 0.8 * X[:, 0]) - 0.1
                return np.stack([np.repeat(v[:, None], len(self.H), 1) for v in (rd, td)], 1), [support_distance(x, P) for x in X]

        ev = TextureEvaluator(reference, None, Toy())
        r = recommend(ev, dict(n_samples=300, population=20, generations=5))
        by = {x['preference']: x for x in r['ranges']}
        self.assertEqual(set(by), {'balanced', 'permeability', 'directional', 'credible'})
        self.assertGreater(by['permeability']['q'][0], by['directional']['q'][1])
        self.assertTrue(all(x['n'] >= 15 and x['support_distance_max'] <= 0.2 for x in r['ranges']))
        self.assertTrue(r['front'] and all(p['support_distance'] <= 0.2 + 1e-9 for p in r['front']))
        for bad in (dict(focus=0), dict(n_samples=10), dict(generations=1.5)):
            with self.assertRaises(ValueError):
                recommend(ev, bad)
        with self.assertRaises(ValueError):
            recommend(ev, dict(engine='generator'))


class ReferenceRootTests(unittest.TestCase):
    def test_reference_found_in_program_copy_or_thesis_root(self):
        from modules.codesign_model import reference_root
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(reference_root(PROJECT, d), PROJECT)
            self.assertEqual(reference_root(d, PROJECT), PROJECT)
            with self.assertRaises(ValueError):
                reference_root(d, d)


class RouteTests(Synthetic):
    def client(self, cpu_only=False):
        from flask import Flask
        from modules.workbench_routes import create_workbench
        app = Flask('cd', template_folder=str(PROJECT / 'templates'), static_folder=str(PROJECT / 'static'))
        env = {'MAGSIM_AUTO_RESUME_QUEUE': '0', 'MAGSIM_CPU_ONLY': '1' if cpu_only else '0'}
        with patch.dict(os.environ, env), patch('modules.workbench_routes.OptimizationPlans.start_monitor'):
            app.register_blueprint(create_workbench(PROJECT, self.dir / 'records', self.dir / 'root'))
        return app.test_client()

    def test_page_status_and_material_flow(self):
        c = self.client()
        self.assertEqual(c.get('/codesign').status_code, 200)
        self.assertIn('/codesign', c.get('/system').text)
        s = c.get('/api/workbench/codesign/status').get_json()
        self.assertFalse(s['library']['available'])
        self.assertEqual(s['engines'], [])
        r = c.post('/api/workbench/codesign/evaluate', json={'texture': [0.88, 3.8, 5.8, 3.1]})
        self.assertEqual(r.status_code, 400)
        r = c.post('/api/workbench/codesign/library/import', json={'path': str(self.lib_path)})
        self.assertEqual(r.status_code, 200, r.get_json())
        v = c.post('/api/workbench/codesign/evaluate', json={'texture': [0.88, 3.8, 5.8, 3.1]}).get_json()
        self.assertEqual(v['engine'], 'generator')
        self.assertEqual(len(v['B_T']['RD']), 26)
        m = c.post('/api/workbench/codesign/materials', json={'texture': [0.88, 3.8, 5.8, 3.1], 'name': 'T1'}).get_json()
        r = c.get(f"/api/workbench/codesign/materials/{m['id']}/files/bh_RD.csv")
        self.assertTrue(r.data.startswith(b'H_A_per_m,B_T\n0,0\n'))
        r.close()
        self.assertEqual(c.get(f"/api/workbench/codesign/materials/{m['id']}/files/manifest.json").status_code, 400)
        self.assertEqual(c.get('/api/workbench/codesign/materials/tmat_zzz').status_code, 400)

    def test_cpu_only_window_allows_preparation_but_not_solve_or_training(self):
        c = self.client(cpu_only=True)
        r = c.post('/api/workbench/codesign/library/import', json={'path': str(self.lib_path)})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(c.post('/api/workbench/codesign/evaluate', json={'texture': [0.88, 3.8, 5.8, 3.1]}).status_code, 200)
        self.assertEqual(c.post('/api/workbench/codesign/surrogates/train', json={}).status_code, 423)
        self.assertEqual(c.post('/api/workbench/codesign/cases/tcase_000000000000/submit', json={}).status_code, 423)
        self.assertEqual(c.post('/api/workbench/codesign/compare', json={}).status_code, 423)
        self.assertEqual(c.post('/api/workbench/codesign/compare/plan', json={}).status_code, 400)
        r = c.post('/api/workbench/codesign/ranges', json={})
        self.assertEqual((r.status_code, '快速预测器' in r.get_json()['error']), (400, True))

    def test_one_step_review_import_is_repeatable(self):
        review = self.dir / 'review'
        (review / '补算' / 'A1_晶粒响应库').mkdir(parents=True)
        shutil.copyfile(self.lib_path, review / '补算' / 'A1_晶粒响应库' / 'library.npz')
        (review / 'maxwell_runs' / 'motor2').mkdir(parents=True)
        fake_aedt(review / 'maxwell_runs' / 'motor2' / 'M2_SynRRotor_probe.aedt', 'vacuum', [(0, 0), (100, 1.0)])
        d = review / 'maxwell_runs' / 'cases' / 'M2L_x1_vac'
        t = np.arange(271) * (1000 / 60) / 90
        write_torque(d / 'reports' / 'Torque Plots.csv', t, 2.5 + 0.1 * np.sin(2 * np.pi * 6 * t / (1000 / 60)))
        (d / 'run.log').write_text('2026-12-10T09:56:53 args ' + json.dumps(dict(fill='vacuum', ipeak='4.9707A', phase='-35deg', steps=90, cycles=3)) + '\n', encoding='utf-8')
        c = self.client(cpu_only=True)
        self.assertEqual(c.post('/api/workbench/codesign/setup/import-review', json={'path': str(self.dir / 'nothing')}).status_code, 400)

        def run():
            r = c.post('/api/workbench/codesign/setup/import-review', json={'path': str(review)})
            self.assertEqual(r.status_code, 200, r.get_json())
            for _ in range(600):
                st = c.get('/api/workbench/codesign/setup').get_json()
                if st['status'] != 'running':
                    return st
                time.sleep(0.05)
            self.fail('import did not finish')

        st = run()
        self.assertEqual(st['status'], 'done', st)
        rows = {r['item']: r for r in st['rows']}
        self.assertEqual(rows['library']['status'], 'imported')
        self.assertEqual(rows['surrogate']['status'], 'missing')
        self.assertEqual(rows['case2_template']['status'], 'imported')
        self.assertEqual(rows['cases']['imported'], 1)
        s = c.get('/api/workbench/codesign/status').get_json()
        self.assertTrue(s['library']['available'])
        self.assertEqual(s['cases'], 1)
        self.assertEqual(s['review_folders'][0], str(review))
        self.assertEqual(s['texture_limits']['q'], [0.0, 1.0])
        rows = {r['item']: r for r in run()['rows']}
        self.assertEqual([rows[k]['status'] for k in ('library', 'case2_template', 'cases')], ['exists', 'exists', 'exists'])
        self.assertEqual(rows['cases']['existing'], 1)

    def test_new_work_paths_are_guarded_against_stale_source(self):
        from modules.runtime_source_guard import starts_new_work
        self.assertTrue(starts_new_work('/api/workbench/codesign/cases/tcase_0123456789ab/submit'))
        self.assertTrue(starts_new_work('/api/workbench/codesign/surrogates/train'))
        self.assertTrue(starts_new_work('/api/workbench/codesign/compare'))
        self.assertFalse(starts_new_work('/api/workbench/codesign/compare/plan'))
        self.assertFalse(starts_new_work('/api/workbench/codesign/evaluate'))


@unittest.skipUnless(os.environ.get('MAGSIM_CODESIGN_LIBRARY'), 'set MAGSIM_CODESIGN_LIBRARY to the thesis library.npz')
class ThesisDataTests(unittest.TestCase):
    def test_nested_holdout_matches_thesis(self):
        from modules.codesign_model import nested_holdout
        lib = GrainLibrary(os.environ['MAGSIM_CODESIGN_LIBRARY'])
        res = nested_holdout(ReferenceSet.load(PROJECT), lib)
        self.assertAlmostEqual(res['summary']['mean_rmse16_T'], 0.0131991, places=6)
        self.assertAlmostEqual(res['summary']['max_abs_B800_error_T'], 0.01623, places=4)

    @unittest.skipUnless(os.environ.get('MAGSIM_CODESIGN_CASES'), 'set MAGSIM_CODESIGN_CASES to maxwell_runs/cases')
    def test_objective_values_and_recommendation_of_chapter_4(self):
        cases = Path(os.environ['MAGSIM_CODESIGN_CASES'])
        with tempfile.TemporaryDirectory() as d:
            mats = TextureMaterials(Path(d) / 'm')
            motor = CodesignMotor(d, Path(d) / 'motor', PROJECT, mats)
            ids = {}
            for name in ('A5_nofill_s90_c3_smooth', 'A5_nofill_s90_c3_smooth_rep', 'A4_m6_s90_c3_smooth',
                         'A4_m6_s90_c3_smooth_rep', 'A6_23zdkh75_s90_c3_smooth', 'A6_23zdkh80_s90_c3_smooth',
                         'A6_23zh90_s90_c3_smooth_try2', 'A6_27zdkh85_s90_c3_smooth'):
                ids[name] = motor.import_existing(cases / name)['id']
            ref = ReferenceSet.load(PROJECT)
            ev = TextureEvaluator(ref, GrainLibrary(os.environ['MAGSIM_CODESIGN_LIBRARY']))
            res = run_study(motor, ev, dict(baseline=[ids['A5_nofill_s90_c3_smooth'], ids['A5_nofill_s90_c3_smooth_rep']],
                                            candidates=[i for n, i in ids.items() if 'nofill' not in n],
                                            textures=texture_line(ref), engine='generator'))
            self.assertAlmostEqual(res['baseline']['T_avg'], 1.840670917961043, places=9)
            self.assertAlmostEqual(res['baseline']['rms_pct'], 8.513503783474963, places=9)
            F = {r['name']: r['F']['balanced'] for r in res['candidates'] + res['hypothetical']}
            for name, v in dict(A6_23zdkh75_s90_c3_smooth=0.940, A6_23zdkh80_s90_c3_smooth=0.550, A6_23zh90_s90_c3_smooth_try2=0.597,
                                A6_27zdkh85_s90_c3_smooth=0.742, X1=0.718, X2=0.702, X3=0.687, X4=0.679, X5=0.679).items():
                self.assertAlmostEqual(F[name], v, delta=0.0015, msg=name)
            self.assertAlmostEqual(res['hypothetical'][0]['F_sigma']['balanced'], 0.168, delta=0.0015)
            self.assertTrue(res['decision']['fill'])
            self.assertEqual(res['recommendation']['most_trusted'], 'X3')
            self.assertEqual(res['inherit']['nearest_reference_grade'], 'B27R090')


    @unittest.skipUnless(os.environ.get('MAGSIM_CODESIGN_CASES'), 'set MAGSIM_CODESIGN_CASES to maxwell_runs/cases')
    def test_table_4_9_objective_of_both_motors(self):
        cases = Path(os.environ['MAGSIM_CODESIGN_CASES'])
        table = {('case1', 5): (0.743, 0.670, 0.829, 0.734), ('case1', 15): (0.234, 0.136, 0.244, 0.300),
                 ('case1', 20): (0.280, 0.218, 0.228, 0.366), ('case2', 2.4854): (-0.053, -0.066, -0.051, -0.044),
                 ('case2', 4.9707): (-0.195, -0.256, -0.198, -0.148), ('case2', 7.4561): (-0.224, -0.328, -0.266, -0.114),
                 ('case2', 9.9414): (-0.315, -0.437, -0.378, -0.177)}
        with tempfile.TemporaryDirectory() as d:
            motor = CodesignMotor(d, Path(d) / 'motor', PROJECT, TextureMaterials(Path(d) / 'm'))
            for p in sorted(cases.iterdir()):
                if p.name.startswith(('A4_m6_s90', 'A5_nofill_s90', 'L15_', 'L20_', 'M2L_x')) and (p / 'reports/Torque Plots.csv').is_file():
                    motor.import_existing(p)
            comp = Comparisons(Path(d) / 'cmp', motor)
            for machine in ('case1', 'case2'):
                loads = [f'{a}A' for m, a in table if m == machine]
                v = comp.create(dict(kind='grades', machine=machine, loads=loads, library=['AK Steel - M-6 Carlite'], confirm_new=0))
                rows = {r['load_A']: r for r in v['rows'] if 'F' in r}
                for (m, a), want in table.items():
                    if m == machine:
                        for got, w in zip(rows[a]['F'].values(), want):
                            self.assertAlmostEqual(got, w, delta=0.0006, msg=f'{m} {a} A')


if __name__ == '__main__':
    unittest.main()
