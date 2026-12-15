import unittest
from moveit_api.workspace import snapshot, table_box


class WorkspaceTests(unittest.TestCase):
    def test_sim_table(self):
        joints, z = snapshot(dict(q=list(range(7)), contact_z=.23, age_sec=.05))
        self.assertEqual(joints['fr3_joint7'], 6)
        center, size = table_box(z, '.2,.8,-.4,.4,.05')
        self.assertAlmostEqual(center[2] + size[2]/2, .23)
        self.assertAlmostEqual(center[0], .5)
        self.assertIsNone(table_box(None, ''))

    def test_invalid_state(self):
        for bad in [dict(q=[]), dict(q=[float('nan')]*7), dict(age_sec=5), dict(contact_z='0')]:
            with self.assertRaises(ValueError):
                snapshot({'q': [0]*7, 'contact_z': None, 'age_sec': 0, **bad})
        with self.assertRaises(ValueError):
            table_box(.1, '.2,.1,0,1,.05')
