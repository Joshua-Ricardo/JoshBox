import unittest

from tools.nexus_probe import exports


class NexusExportTests(unittest.TestCase):
    def test_only_callable_export_candidates_are_listed(self):
        rows = """
    1: 00010200 8 FUNC GLOBAL DEFAULT 9 NEXUS_Test@@ABI_1
    2: 00000000 0 FUNC GLOBAL DEFAULT UND NEXUS_Import
    3: 00010210 4 FUNC WEAK PROTECTED 9 NxClient_Test
    4: 00010214 4 OBJECT GLOBAL DEFAULT 9 NEXUS_Data
    5: 00010218 8 FUNC GLOBAL HIDDEN 9 NEXUS_Hidden
    6: 00010220 8 FUNC LOCAL DEFAULT 9 NEXUS_Local
"""
        self.assertEqual(exports(rows), {"NEXUS_Test", "NxClient_Test"})
