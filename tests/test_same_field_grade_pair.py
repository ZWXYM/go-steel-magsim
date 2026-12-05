"""Protect the common sampling and native-source requirements for grade differences."""
import copy
import unittest

from modules.same_field_grade_pair import compare_pair, pair_source


class SameFieldGradePairTest(unittest.TestCase):
    def setUp(self):
        self.comparison = dict(source_execution='base',source_solved_project_sha256='project_a',grade='A',
                               models={'solved':{}})
        self.window = dict(sample_indices=[0,1],sampled_window_ms=[0.,2.],requested_window_ms=[0.,2.],
                           n_samples=2,native_energy_mJ=16.,comparison={'id':'same','sha256':'archive'},
                           metrics=[dict(model='solved',total_energy_mJ=16.,insert_energy_mJ=4.,fixed_energy_mJ=12.)])
        cases = []
        for identity,values,numerically_accepted in [('base',[2.,4.,2.],True),('peer',[1.,4.,5.],False)]:
            insert,stator,rotor=values
            loss=dict(object_report_status='closed',electrical_frequency_Hz=100,
                     core_loss_by_object=[dict(object_name='s',group='stator'),dict(object_name='i',group='insert'),
                                         dict(object_name='r',group='rotor')],
                     core_loss_breakdown=dict(insert_mean_W=insert,stator_mean_W=stator,rotor_mean_W=rotor),
                     time_weighted_mean_W=dict(CoreLoss=sum(values)),csv_hashes={'CoreLoss.csv':identity})
            cases.append(dict(execution_id=identity,model_version='version',measurement_protocol='protocol',
                              window_statistics=dict(sample_indices=[0,1],sampled_window_ms=[0.,2.],speed_rpm=3000),
                              catalog_loss_window=loss,original_metrics=dict(torque_numerical_acceptance=numerically_accepted)))
        self.snapshot=dict(records=cases,batch='batch',snapshot_sha256='snapshot')
        self.source=dict(id='base',result=dict(solved_project_sha256='project_a'),
                         catalog_loss=dict(grade='A',reference_sha256='source'),requested_protocol={'f':100})
        self.peer=dict(id='peer',result=dict(solved_project_sha256='project_b'),
                       catalog_loss=dict(grade='B',reference_sha256='source'),requested_protocol={'f':100})

    def test_binds_cases_and_keeps_original_numerical_flags(self):
        result=compare_pair(self.comparison,self.window,self.snapshot,self.source,self.peer)
        row=result['metrics'][0]
        self.assertEqual([row[key] for key in ('peer_minus_basis_mJ','peer_minus_basis_insert_mJ',
                                               'peer_minus_basis_fixed_mJ')],[4.,-2.,6.])
        self.assertTrue(result['source_torque_numerical_acceptance'])
        self.assertFalse(result['peer_torque_numerical_acceptance'])
        self.assertEqual(result['new_native_solves'],0)
        self.assertTrue(result['independent_saved_fields'])
        self.assertEqual(result['per_object_csv_hashes']['peer'],{'CoreLoss.csv':'peer'})

    def test_rejects_other_scope_wrong_window_and_native_anchor(self):
        changes=(
            ('逐对象',lambda rows: rows[1]['catalog_loss_window'].update(object_report_status='closure_failed')),
            ('范围',lambda rows: rows[1]['catalog_loss_window']['core_loss_by_object'].pop()),
            ('时刻',lambda rows: rows[1]['window_statistics'].update(sample_indices=[1,2])),
            ('原生积分',lambda rows: rows[0]['catalog_loss_window']['time_weighted_mean_W'].update(CoreLoss=7.)),
        )
        for message,change in changes:
            snap=copy.deepcopy(self.snapshot)
            change(snap['records'])
            with self.subTest(message=message),self.assertRaisesRegex(ValueError,message):
                compare_pair(self.comparison,self.window,snap,self.source,self.peer)

    def test_rejects_unrelated_or_ambiguous_reference(self):
        source=dict(id='item_01',execution_id='base')
        self.assertEqual(pair_source(dict(items=[source]),self.comparison),source)
        for items in ([],[source,source]):
            with self.assertRaisesRegex(ValueError,'唯一'):
                pair_source(dict(items=items),self.comparison)
        other=dict(self.peer,requested_protocol={'f':200})
        with self.assertRaisesRegex(ValueError,'协议'):
            compare_pair(self.comparison,self.window,self.snapshot,self.source,other)
