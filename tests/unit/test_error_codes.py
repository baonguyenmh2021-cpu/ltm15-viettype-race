import unittest

from common.error_codes import DraftErrorCode, ERROR_CODES_FINALIZED, ErrorCode


class TestErrorCodes(unittest.TestCase):
    def test_finalized_flag(self):
        self.assertIs(ERROR_CODES_FINALIZED, True)

    def test_wire_number_assignments(self):
        groups = (
            (1, "INVALID_MESSAGE UNKNOWN_COMMAND INVALID_STATE INVALID_ARGUMENT "
                "MESSAGE_TOO_LARGE INVALID_UTF8 VERSION_MISMATCH SERVER_FULL "
                "INTERNAL_ERROR FEATURE_DISABLED"),
            (101, "UNAUTHENTICATED FORBIDDEN INVALID_CREDENTIALS USERNAME_EXISTS "
                  "NICKNAME_EXISTS ALREADY_LOGGED_IN ACCOUNT_LOCKED INVALID_PASSWORD"),
            (201, "ROOM_NOT_FOUND ROOM_FULL WRONG_ROOM_PASSWORD ALREADY_IN_ROOM "
                  "NOT_IN_ROOM NOT_ROOM_HOST INVALID_CAPACITY INVALID_DIFFICULTY "
                  "INSUFFICIENT_PLAYERS NO_AVAILABLE_TEXT"),
            (301, "RACE_NOT_FOUND INVALID_RACE_ID ALREADY_FINISHED RACE_TIMEOUT "
                  "INVALID_PROGRESS INVALID_FINISH_LENGTH INVALID_DURATION "
                  "PARTICIPANT_DNF RESULT_NOT_READY"),
            (401, "EMPTY_MESSAGE CHAT_TOO_LONG RECIPIENT_OFFLINE CHAT_DISABLED"),
            (501, "DATABASE_UNAVAILABLE PERSISTENCE_FAILED RESULT_NOT_FOUND "
                  "INVALID_DATE_RANGE INVALID_PAGINATION"),
            (601, "TEXT_NOT_FOUND INVALID_TEXT_CONTENT INVALID_TEXT_LENGTH "
                  "TEXT_VERSION_CONFLICT FILE_STORAGE_ERROR CHECKSUM_MISMATCH ACCOUNT_NOT_FOUND"),
            (701, "PRACTICE_ALREADY_ACTIVE PRACTICE_NOT_FOUND INVALID_PRACTICE_ID "
                  "PRACTICE_TIMEOUT PRACTICE_ALREADY_FINISHED"),
        )
        expected = {
            name: number
            for start, names in groups
            for number, name in enumerate(names.split(), start=start)
        }
        self.assertEqual(len(expected), 58)
        self.assertEqual(
            {name: int(code) for name, code in ErrorCode.__members__.items()},
            expected,
        )

    def test_confirmed_state_code(self):
        self.assertEqual(int(ErrorCode.INVALID_STATE), 3)
        self.assertIs(ErrorCode(3), ErrorCode.INVALID_STATE)

    def test_lookup(self):
        self.assertIs(ErrorCode(202), ErrorCode.ROOM_FULL)
        with self.assertRaises(ValueError):
            ErrorCode(9999)

    def test_legacy_enum_name_is_an_alias(self):
        self.assertIs(DraftErrorCode, ErrorCode)
        self.assertIs(DraftErrorCode.INVALID_CREDENTIALS, ErrorCode.INVALID_CREDENTIALS)
