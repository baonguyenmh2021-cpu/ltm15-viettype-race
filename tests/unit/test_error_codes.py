import unittest
from common.error_codes import DraftErrorCode as E, ERROR_CODES_FINALIZED

class TestDraftErrorCodes(unittest.TestCase):
    def test_draft_flag(self):
        self.assertFalse(ERROR_CODES_FINALIZED)
    def test_groups(self):
        groups=((1,10),(101,108),(201,210),(301,309),(401,404),(501,505),(601,607),(701,705))
        self.assertEqual({int(c) for c in E},{n for lo,hi in groups for n in range(lo,hi+1)})
        self.assertEqual(len(E),58)
        self.assertEqual(len(E.__members__),58)
    def test_confirmed_state_code(self):
        self.assertEqual(int(E.INVALID_STATE),3)
        self.assertIs(E(3),E.INVALID_STATE)
    def test_draft_lookup(self):
        self.assertIs(E(202),E.ROOM_FULL)
        with self.assertRaises(ValueError): E(9999)
