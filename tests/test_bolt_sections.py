import unittest

from tools.bolt_sections import decode


class BoltSectionTests(unittest.TestCase):
    def test_section_retains_virtual_offset(self):
        self.assertEqual(decode(0x02012345, 0x04000402), 0x04012345)

    def test_supersection_supports_extended_physical_base(self):
        self.assertEqual(decode(0x02512345, 0x02140402), 0x102512345)

    def test_table_and_fault_words_are_not_sections(self):
        for word in (0, 0x07008001):
            with self.subTest(word=word), self.assertRaises(ValueError):
                decode(0x02000000, word)
