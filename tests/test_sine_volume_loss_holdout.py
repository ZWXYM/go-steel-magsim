import csv
import io
import math
import unittest

from modules.sine_volume_loss_holdout import CSV_FIELDS, fit_sine_volume_holdout


BASE = dict(Kh=5., Kc=.2, Ke=.6, Y=2, Kdc=0)
EXACT = dict(Kh=8.5, Kc=.2, Ke=.9, Y=2, Kdc=0)


def measurements():
    return [(f, b, EXACT['Kh']*b*b + EXACT['Kc']*f*b*b + EXACT['Ke']*math.sqrt(f)*b**1.5)
            for f in (80,120) for b in (.35,.8,1.4)]


def sine_csv(rows):
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(CSV_FIELDS)
    writer.writerows(rows)
    return stream.getvalue().encode('utf8')


class SineVolumeLossHoldoutTest(unittest.TestCase):
    def test_fixed_classical_fit_and_disjoint_frequency_folds(self):
        result = fit_sine_volume_holdout(sine_csv(measurements()),BASE)
        self.assertEqual(result['total_input_rows'],6)
        self.assertEqual(result['measured_peak_range_T'],[.35,1.4])
        self.assertEqual(result['loss_unit'],'J/m^3/cycle')
        for fold in result['folds']:
            self.assertNotEqual(fold['training_frequency_Hz'],fold['holdout_frequency_Hz'])
            self.assertTrue(set(fold['training_rows']).isdisjoint(fold['holdout_rows']))
            self.assertEqual(fold['coefficients']['Kc'],BASE['Kc'])
            self.assertAlmostEqual(fold['coefficients']['Kh'],EXACT['Kh'],places=10)
            self.assertAlmostEqual(fold['coefficients']['Ke'],EXACT['Ke'],places=10)
            self.assertLess(fold['fitted_MAPE_pct'],1e-10)

    def test_changing_only_test_points_leaves_this_fold_coefficients_unchanged(self):
        paper = measurements()
        first = fit_sine_volume_holdout(sine_csv(paper),BASE)['folds'][0]
        paper[4] = (120,.8,paper[4][2]*1.3)
        changed = fit_sine_volume_holdout(sine_csv(paper),BASE)['folds'][0]
        self.assertEqual(changed['coefficients'],first['coefficients'])
        self.assertGreater(changed['fitted_MAPE_pct'],5.)

    def test_rejects_wrong_units_and_unmatched_positive_grids(self):
        paper = measurements()
        bad_tables = (
            (sine_csv(paper).replace(b'energy_J_m3_per_cycle',b'power_W_kg'), '首行'),
            (sine_csv(paper + [paper[0]]), '重复'),
            (sine_csv(paper[:3]), '两个不同频率'),
            (sine_csv(paper[:-1]), '相同的磁密峰值'),
            (sine_csv(paper + [(100,.35,7)]), '两个不同频率'),
            (sine_csv(paper[:-1] + [(120,1.4,float('nan'))]), '正且有限'),
            (sine_csv(paper[:-1] + [(120,1.4,0)]), '正且有限'),
        )
        for val,error in bad_tables:
            with self.subTest(error=error), self.assertRaisesRegex(ValueError,error):
                fit_sine_volume_holdout(val,BASE)


if __name__ == '__main__':
    unittest.main()
