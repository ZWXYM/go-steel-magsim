"""Joint-domain and physical-axis contracts of the explicit proxy candidate."""
import copy
import unittest

import numpy as np

from tools.predict_calibrated_curve_proxy import predict


class CalibratedCurveProxyTest(unittest.TestCase):
    def setUp(self):
        self.features=['f_Goss','theta_0_deg','halfwidth_deg','Si_content']
        self.training=[[.91,3,5,3.1],[.87,4,6,3.1],[.84,5,7,3.1],[.79,6,8,3.0]]
        self.model=dict(version='calibrated_anchor_curve_proxy_json_v1',features=self.features,
            feature_mean=[0,0,0,0],feature_scale=[1,1,1,1],coefficients=np.zeros((6,4)).tolist(),
            intercept=[0,1,1.5,0,.5,.9],H_A_per_m=[0,100,1000],training_parameters=self.training,
            Msat_A_per_m_prior=1.56e6,parent_calibration='cal_'+'a'*12,parent_report_sha256='b'*64)
        self.center=dict(zip(self.features,np.mean(self.training,axis=0)))

    def test_joint_support_rejects_a_combination_inside_all_individual_ranges(self):
        point=dict(self.center,halfwidth_deg=self.center['halfwidth_deg']+.1)
        self.assertTrue(all(min(r[i] for r in self.training)<=point[name]<=max(r[i] for r in self.training)
                            for i,name in enumerate(self.features)))
        with self.assertRaisesRegex(ValueError,'outside the joint support'):
            predict(self.model,point)
        diagnosis=predict(self.model,point,allow_extrapolation=True)
        self.assertFalse(diagnosis['support']['inside_joint_convex_hull'])
        self.assertTrue(diagnosis['diagnostic_only'])

    def test_supported_predictions_preserve_physical_H_and_intrinsic_guard(self):
        model=copy.deepcopy(self.model)
        model['intercept']=[1,4,2,1,-1,1]
        result=predict(model,self.center)
        self.assertEqual(result['H_A_per_m'],[0,100,1000])
        self.assertTrue(result['support']['inside_joint_convex_hull'])
        self.assertFalse(result['automatic_deployment'])
        self.assertFalse(result['independently_experimentally_validated'])
        self.assertEqual(result['new_native_solves'],0)
        h=np.array(result['H_A_per_m']);mu0=4*np.pi*1e-7
        for values in result['B_T'].values():
            self.assertEqual(values[0],0)
            j=np.array(values)-mu0*h
            self.assertTrue(np.all(np.diff(j)>=-1e-12))
            self.assertTrue(np.all(j<=mu0*model['Msat_A_per_m_prior']+1e-12))
        self.assertEqual(len(result['model_contract_sha256']),64)

    def test_invalid_feature_values_do_not_produce_a_candidate(self):
        for value in (True,float('nan'),float('inf')):
            with self.subTest(value=value),self.assertRaises(ValueError):
                predict(self.model,dict(self.center,f_Goss=value))
        with self.assertRaises(ValueError):
            predict(self.model,dict(self.center,unknown=1))


if __name__=='__main__':
    unittest.main()
