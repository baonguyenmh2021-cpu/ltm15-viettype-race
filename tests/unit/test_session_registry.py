"""State and identity checks for the application session registry."""

import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import Mock

from common.enums import ActivityState, ConnectionState, Role
from common.error_codes import ErrorCode
from common.validators import is_identifier
from server.application.command_dispatcher import CommandRejected, DispatchContractError
from server.application.session_registry import SessionRegistry


class TestSessionRegistry(unittest.TestCase):
    def setUp(self):
        self.assert_owner = Mock(return_value=None)
        self.registry = SessionRegistry(assert_owner=self.assert_owner)

    def negotiate(self, connection_id):
        self.registry.connected(connection_id)
        return self.registry.complete_hello(connection_id)

    def assert_rejected(self, code, operation, *args, **kwargs):
        with self.assertRaises(CommandRejected) as raised:
            operation(*args, **kwargs)
        self.assertIs(raised.exception.code, code)

    def test_guest_logout_and_new_session_keep_connection(self):
        initial = self.registry.connected("tcp-1")
        self.assertIs(initial.connection_state, ConnectionState.NEGOTIATING)
        self.assertIsNone(initial.session_id)

        negotiated = self.registry.complete_hello("tcp-1")
        self.assertIs(negotiated.connection_state, ConnectionState.CONNECTED)
        self.assertIsNone(negotiated.role)

        guest = self.registry.open_session("tcp-1", role=Role.GUEST)
        self.assertIs(guest.connection_state, ConnectionState.AUTHENTICATED)
        self.assertIs(guest.role, Role.GUEST)
        self.assertIs(guest.activity, ActivityState.LOBBY)
        self.assertTrue(is_identifier(guest.session_id))
        self.assertIs(self.registry.lookup_session(guest.session_id), guest)

        logged_out = self.registry.logout("tcp-1")
        self.assertEqual(logged_out, negotiated)
        self.assertIs(self.registry.lookup_connection("tcp-1"), logged_out)
        self.assertIsNone(self.registry.lookup_session(guest.session_id))

        player = self.registry.open_session("tcp-1", role=Role.PLAYER, player_id=21)
        self.assertNotEqual(player.session_id, guest.session_id)
        self.assertEqual(player.connection_id, guest.connection_id)

    def test_login_before_hello_and_repeated_hello_are_rejected(self):
        initial = self.registry.connected("tcp-1")
        self.assert_rejected(ErrorCode.INVALID_STATE, self.registry.open_session,
                             "tcp-1", role=Role.PLAYER, player_id=21)
        self.assertIs(self.registry.lookup_connection("tcp-1"), initial)
        ready = self.registry.complete_hello("tcp-1")
        self.assert_rejected(ErrorCode.INVALID_STATE, self.registry.complete_hello, "tcp-1")
        self.assertIs(self.registry.lookup_connection("tcp-1"), ready)

    def test_active_connection_cannot_replace_its_session(self):
        self.negotiate("tcp-1")
        original = self.registry.open_session("tcp-1", role=Role.GUEST)
        self.assert_rejected(ErrorCode.INVALID_STATE, self.registry.open_session,
                             "tcp-1", role=Role.PLAYER, player_id=21)
        with self.assertRaises(DispatchContractError):
            self.registry.connected("tcp-1")
        self.assertIs(self.registry.lookup_session(original.session_id), original)

    def test_second_connection_can_login_after_first_logs_out(self):
        self.negotiate("tcp-1")
        second = self.negotiate("tcp-2")
        first = self.registry.open_session("tcp-1", role=Role.PLAYER, player_id=21)
        self.assert_rejected(ErrorCode.ALREADY_LOGGED_IN, self.registry.open_session,
                             "tcp-2", role=Role.PLAYER, player_id=21)
        self.assertIs(self.registry.lookup_connection("tcp-2"), second)
        self.assertIs(self.registry.lookup_session(first.session_id), first)
        self.registry.logout("tcp-1")
        self.assertIsNone(self.registry.lookup_session(first.session_id))
        new = self.registry.open_session("tcp-2", role=Role.PLAYER, player_id=21)
        self.assertIs(self.registry.lookup_session(new.session_id), new)

    def test_disconnect_removes_indices_once_and_releases_account(self):
        self.negotiate("tcp-1")
        self.negotiate("tcp-2")
        account = self.registry.open_session("tcp-1", role=Role.ADMIN, player_id=7)
        self.assertIs(account.activity, ActivityState.ADMIN_DASHBOARD)
        self.assertIs(self.registry.disconnected("tcp-1"), account)
        self.assertIsNone(self.registry.disconnected("tcp-1"))
        self.assertIsNone(self.registry.lookup_connection("tcp-1"))
        self.assertIsNone(self.registry.lookup_session(account.session_id))
        next_session = self.registry.open_session("tcp-2", role=Role.ADMIN, player_id=7)
        self.assertEqual(next_session.connection_id, "tcp-2")

    def test_disconnect_before_hello_and_logout_without_session(self):
        initial = self.registry.connected("tcp-1")
        self.assertIs(self.registry.disconnected("tcp-1"), initial)
        self.assert_rejected(ErrorCode.INVALID_STATE, self.registry.complete_hello, "tcp-1")
        ready = self.negotiate("tcp-2")
        self.assert_rejected(ErrorCode.INVALID_STATE, self.registry.logout, "tcp-2")
        self.assertIs(self.registry.lookup_connection("tcp-2"), ready)

    def test_bad_identity_does_not_change_state(self):
        ready = self.negotiate("tcp-1")
        for role, player_id in ((Role.GUEST, 1), (Role.PLAYER, None),
                                (Role.PLAYER, True), (Role.ADMIN, 0), ("PLAYER", 1)):
            with self.subTest(role=role, player_id=player_id), self.assertRaises(ValueError):
                self.registry.open_session("tcp-1", role=role, player_id=player_id)
            self.assertIs(self.registry.lookup_connection("tcp-1"), ready)
        with self.assertRaises(ValueError):
            self.registry.connected(" ")
        self.assertIsNone(self.registry.lookup_connection(" "))

    def test_snapshots_are_immutable(self):
        snapshot = self.negotiate("tcp-1")
        with self.assertRaises(FrozenInstanceError):
            snapshot.role = Role.ADMIN
        self.assertIs(self.registry.lookup_connection("tcp-1"), snapshot)

    def test_owner_guard_rejects_all_access_before_side_effects(self):
        snapshot = self.negotiate("tcp-1")
        self.assert_owner.side_effect = RuntimeError("wrong thread")
        operations = (
            (self.registry.lookup_connection, "tcp-1"),
            (self.registry.lookup_session, "unknown"),
            (self.registry.connected, "tcp-2"),
            (self.registry.complete_hello, "tcp-1"),
            (lambda cid: self.registry.open_session(cid, role=Role.GUEST), "tcp-1"),
            (self.registry.logout, "tcp-1"),
            (self.registry.disconnected, "tcp-1"),
        )
        for operation, connection_id in operations:
            with self.assertRaisesRegex(RuntimeError, "wrong thread"):
                operation(connection_id)
        self.assert_owner.side_effect = None
        self.assertIs(self.registry.lookup_connection("tcp-1"), snapshot)
        self.assertIsNone(self.registry.lookup_connection("tcp-2"))
