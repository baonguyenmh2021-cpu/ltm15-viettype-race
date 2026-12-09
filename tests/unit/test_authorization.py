"""LTM15 - VietType Race: N05.5 authorization unit/component tests.
Author: Nguyen
Uses the actual application event, dispatcher, and coordinator APIs.
Registry snapshots are deliberately in-memory test fixtures, not live users.
Run: python -m unittest tests.unit.test_authorization -v
"""

import unittest
from dataclasses import FrozenInstanceError, replace
from unittest.mock import Mock

from common.commands import ClientCommand as C, requires_request_id
from common.enums import (ActivityState as A, ConnectionState as S,
                          ParticipantState as P, PracticeState as Q,
                          Role as R, RoomState as W)
from common.error_codes import DraftErrorCode as E
from common.protocol import DecodedMessage
from server.application.events import EventDraft, ApplicationEvent, EventType
from server.application.event_admission import EventAdmission
from server.application.coordinator import ApplicationCoordinator, CoordinatorState
from server.application.command_dispatcher import (
    CommandContext, CommandDispatcher, CommandOutcome, CommandRejected,
    DispatchContractError, DispatchStatus, route_for,
)
from server.application.authorization import (
    AuthorizationService, AuthorizationSnapshot, COMMAND_POLICIES,
)


def snapshot(role=R.PLAYER, activity=A.LOBBY, **changes):
    values = dict(connection_id="c1", connection_state=S.AUTHENTICATED,
                  role=role, activity=activity, session_id="s1")
    if activity is A.IN_ROOM:
        values.update(room_id="room-1", room_state=W.WAITING)
    if activity is A.IN_PRACTICE:
        values.update(practice_id="practice-1", practice_state=Q.PRACTICING)
    values.update(changes)
    return AuthorizationSnapshot(**values)


def unauth(state=S.CONNECTED, **changes):
    return AuthorizationSnapshot("c1", state, **changes)


def room(state=W.WAITING, participant=None, **changes):
    values = dict(room_state=state, is_host=True)
    if participant is not None:
        values.update(race_id="race-1", participant_state=participant)
    values.update(changes)
    return snapshot(activity=A.IN_ROOM, **values)


def body_for(command, **overrides):
    # VTRP valid examples. Do not bypass CommandPayload schema validation.
    data = {
        C.HELLO: {"version": "1.0"},
        C.REGISTER: {"username": "player01", "password": "Demo12345", "display_name": "An"},
        C.LOGIN: {"username": "player01", "password": "Demo12345"},
        C.GUEST: {"nickname": "Khach01"},
        C.PONG: {"ping_id": "ping-1"},
        C.UPDATE_PROFILE: {"display_name": "An"},
        C.CHANGE_PASSWORD: {"current_password": "Demo12345", "new_password": "Demo54321"},
        C.LIST_ROOMS: {"page": 1},
        C.CREATE: {"room_name": "Room 1", "capacity": 4, "room_type": "PUBLIC", "difficulty": "EASY"},
        C.JOIN: {"room_id": "room-1"},
        C.LEAVE: {"room_id": "room-1"},
        C.GET_ROOM: {"room_id": "room-1"},
        C.SET_DIFFICULTY: {"room_id": "room-1", "difficulty": "MEDIUM"},
        C.READY: {"room_id": "room-1"},
        C.UNREADY: {"room_id": "room-1"},
        C.REPLAY: {"room_id": "room-1"},
        C.PROGRESS: {"race_id": "race-1", "correct_chars": 10},
        C.FINISH: {"race_id": "race-1", "content": "a" * 50},
        C.GET_RESULT: {"race_id": "race-1"},
        C.CHAT_ROOM: {"room_id": "room-1", "content": "Xin chao"},
        C.CHAT_PRIVATE: {"recipient_id": "s2", "content": "Xin chao"},
        C.CHAT_GLOBAL: {"content": "Xin chao"},
        C.GET_HISTORY: {"page": 1},
        C.GET_RACE_DETAIL: {"race_id": "race-1"},
        C.GET_LEADERBOARD: {"week_start": "2026-11-30", "page": 1},
        C.GET_PERFORMANCE: {"from_date": "2026-11-30", "to_date": "2026-12-07"},
        C.LIST_TEXTS: {"page": 1},
        C.GET_TEXT: {"text_id": "TXT001", "version": 1},
        C.ADD_TEXT: {"title": "Text", "content": "a" * 50, "difficulty": "EASY"},
        C.UPDATE_TEXT: {"text_id": "TXT001", "expected_version": 1, "title": "Text", "content": "a" * 50, "difficulty": "EASY"},
        C.SET_TEXT_STATUS: {"text_id": "TXT001", "status": "INACTIVE"},
        C.GET_STATS: {"section": "NETWORK"},
        C.LIST_ACCOUNTS: {"page": 1},
        C.SET_ACCOUNT_STATUS: {"player_id": 101, "status": "LOCKED"},
        C.PRACTICE_START: {"difficulty": "EASY"},
        C.PRACTICE_FINISH: {"practice_id": "practice-1", "content": "a" * 50},
        C.PRACTICE_CANCEL: {"practice_id": "practice-1"},
        C.GET_PRACTICE_HISTORY: {"page": 1},
    }.get(command, {})
    if requires_request_id(command):
        data["req_id"] = "q1"
    data.update(overrides)
    return data


def draft(command, **overrides):
    return EventDraft.from_command("c1", DecodedMessage(command, body_for(command, **overrides)))


def context(command, **overrides):
    event = ApplicationEvent.from_draft(draft(command, **overrides), sequence=1, received_at_ns=100)
    return CommandContext(event.sequence, event.received_at_ns, event.connection_id,
                          event.payload, route_for(command))


class TestAuthorization(unittest.TestCase):
    def setUp(self):
        self.current = snapshot()
        self.recipient = snapshot(connection_id="c2", session_id="s2")
        self.connection_lookup = Mock(side_effect=lambda _: self.current)
        self.session_lookup = Mock(side_effect=lambda _: self.recipient)
        self.owner = Mock(return_value=None)
        self.auth = AuthorizationService(self.connection_lookup,
                                         lookup_session=self.session_lookup,
                                         assert_owner=self.owner)

    def allow(self, command, **overrides):
        self.assertIsNone(self.auth.authorize(context(command, **overrides)))

    def deny(self, command, code, **overrides):
        with self.assertRaises(CommandRejected) as caught:
            self.auth.authorize(context(command, **overrides))
        self.assertIs(caught.exception.code, code)

    def test_policy_coverage(self):
        self.assertEqual(len(COMMAND_POLICIES), 43)
        self.assertEqual(set(COMMAND_POLICIES), set(C))
        with self.assertRaises(TypeError):
            COMMAND_POLICIES[C.HELLO] = None
        with self.assertRaises(FrozenInstanceError):
            COMMAND_POLICIES[C.HELLO].states = frozenset()

    def test_snapshot_consistency(self):
        for factory in (
            lambda: AuthorizationSnapshot("c1", S.AUTHENTICATED),
            lambda: snapshot(role=R.ADMIN),
            lambda: snapshot(activity=A.ADMIN_DASHBOARD),
            lambda: snapshot(room_id="room-1"),
            lambda: snapshot(is_host=True),
            lambda: snapshot(activity=A.IN_ROOM, room_id=None),
            lambda: snapshot(activity=A.IN_ROOM, participant_state=P.RACING),
            lambda: snapshot(activity=A.IN_PRACTICE, practice_id=None),
            lambda: snapshot(role="PLAYER"),
            lambda: snapshot(connection_id="bad id"),
            lambda: AuthorizationSnapshot("c1", S.NEGOTIATING, role=R.PLAYER),
            lambda: unauth(S.NEGOTIATING, pending_ping_id="p1"),
        ):
            with self.subTest(factory=factory), self.assertRaises(ValueError):
                factory()
        with self.assertRaises(FrozenInstanceError):
            self.current.role = R.ADMIN

    def test_constructor_requires_adapters(self):
        with self.assertRaises(ValueError):
            AuthorizationService(self.connection_lookup, lookup_session=None, assert_owner=self.owner)

    def test_owner_before_lookup(self):
        self.owner.side_effect = RuntimeError("not owner")
        with self.assertRaises(RuntimeError):
            self.auth.authorize(context(C.GET_PROFILE))
        self.connection_lookup.assert_not_called()
        self.session_lookup.assert_not_called()

    def test_unknown_and_disconnected_connection(self):
        self.current = None
        self.deny(C.HELLO, E.INVALID_STATE)
        self.current = unauth(S.DISCONNECTED)
        for command in C:
            with self.subTest(command=command):
                self.deny(command, E.INVALID_STATE)

    def test_lookup_identity_contract(self):
        self.current = snapshot(connection_id="wrong")
        with self.assertRaises(DispatchContractError):
            self.auth.authorize(context(C.GET_PROFILE))
        self.current = {}
        with self.assertRaises(DispatchContractError):
            self.auth.authorize(context(C.GET_PROFILE))

    def test_hello_state(self):
        self.current = unauth(S.NEGOTIATING)
        self.allow(C.HELLO)
        self.deny(C.LOGIN, E.INVALID_STATE)
        self.current = unauth()
        self.deny(C.HELLO, E.INVALID_STATE)
        self.current = snapshot()
        self.deny(C.HELLO, E.INVALID_STATE)

    def test_pre_auth_commands(self):
        self.current = unauth()
        for command in (C.REGISTER, C.LOGIN, C.GUEST):
            self.allow(command)
        for command in (C.LOGOUT, C.GET_PROFILE, C.GET_LEADERBOARD, C.CREATE):
            self.deny(command, E.UNAUTHENTICATED)
        self.current = snapshot()
        for command in (C.REGISTER, C.LOGIN, C.GUEST):
            self.deny(command, E.INVALID_STATE)

    def test_quit_and_logout(self):
        for state in (S.NEGOTIATING, S.CONNECTED):
            self.current = unauth(state)
            self.allow(C.QUIT)
        for role in R:
            self.current = snapshot(role, A.ADMIN_DASHBOARD if role is R.ADMIN else A.LOBBY)
            self.allow(C.QUIT)
            self.allow(C.LOGOUT)

    def test_pong_matches_pending_ping(self):
        self.current = unauth(pending_ping_id="ping-1")
        self.allow(C.PONG)
        self.deny(C.PONG, E.INVALID_STATE, ping_id="wrong")
        self.current = snapshot(pending_ping_id="ping-1")
        self.allow(C.PONG)
        self.current = replace(self.current, pending_ping_id=None)
        self.deny(C.PONG, E.INVALID_STATE)

    def test_player_only_commands(self):
        commands = (C.GET_PROFILE, C.UPDATE_PROFILE, C.CHANGE_PASSWORD, C.GET_HISTORY,
                    C.GET_RACE_DETAIL, C.GET_RECORDS, C.GET_PERFORMANCE, C.GET_PRACTICE_HISTORY)
        for role in (R.GUEST, R.ADMIN):
            self.current = snapshot(role, A.ADMIN_DASHBOARD if role is R.ADMIN else A.LOBBY)
            for command in commands:
                self.deny(command, E.FORBIDDEN)
        self.current = snapshot()
        for command in commands:
            self.allow(command)

    def test_leaderboard_all_authenticated_roles(self):
        for role in R:
            self.current = snapshot(role, A.ADMIN_DASHBOARD if role is R.ADMIN else A.LOBBY)
            self.allow(C.GET_LEADERBOARD)

    def test_admin_only_commands(self):
        commands = (C.LIST_TEXTS, C.GET_TEXT, C.ADD_TEXT, C.UPDATE_TEXT, C.SET_TEXT_STATUS,
                    C.GET_STATS, C.LIST_ACCOUNTS, C.SET_ACCOUNT_STATUS)
        for role in (R.GUEST, R.PLAYER):
            self.current = snapshot(role)
            for command in commands:
                self.deny(command, E.FORBIDDEN)
        self.current = snapshot(R.ADMIN, A.ADMIN_DASHBOARD)
        for command in commands:
            self.allow(command)

    def test_admin_cannot_play_or_chat(self):
        self.current = snapshot(R.ADMIN, A.ADMIN_DASHBOARD)
        for command in (C.LIST_ONLINE, C.LIST_ROOMS, C.CREATE, C.JOIN, C.LEAVE,
                        C.GET_ROOM, C.SET_DIFFICULTY, C.READY, C.UNREADY, C.REPLAY,
                        C.PROGRESS, C.FINISH, C.GET_RESULT, C.CHAT_ROOM, C.CHAT_PRIVATE, C.CHAT_GLOBAL,
                        C.PRACTICE_START, C.PRACTICE_FINISH, C.PRACTICE_CANCEL):
            with self.subTest(command=command):
                self.deny(command, E.FORBIDDEN)

    def test_lobby_activity_gate(self):
        for role in (R.PLAYER, R.GUEST):
            self.current = snapshot(role)
            for command in (C.CREATE, C.JOIN, C.PRACTICE_START, C.LIST_ONLINE, C.LIST_ROOMS):
                self.allow(command)
        self.current = room()
        for command in (C.CREATE, C.JOIN, C.PRACTICE_START, C.UPDATE_PROFILE):
            self.deny(command, E.INVALID_STATE)
        self.current = snapshot(activity=A.IN_PRACTICE)
        self.deny(C.JOIN, E.INVALID_STATE)

    def test_room_membership_and_target(self):
        self.current = room()
        for command in (C.LEAVE, C.GET_ROOM, C.READY, C.UNREADY, C.SET_DIFFICULTY, C.CHAT_ROOM):
            self.allow(command)
            self.deny(command, E.NOT_IN_ROOM, room_id="other-room")
        self.current = snapshot()
        self.deny(C.GET_ROOM, E.INVALID_STATE)

    def test_host_is_context_not_role(self):
        self.current = room(is_host=False)
        self.deny(C.SET_DIFFICULTY, E.NOT_ROOM_HOST)
        self.allow(C.READY)
        self.current = room(W.FINISHED, P.COMPLETED, is_host=False)
        self.deny(C.REPLAY, E.NOT_ROOM_HOST)
        self.current = room(W.FINISHED, P.COMPLETED)
        self.allow(C.REPLAY)
        self.current = room()
        self.deny(C.REPLAY, E.INVALID_STATE)
        self.current = replace(room(), role=R.GUEST)
        self.allow(C.SET_DIFFICULTY)

    def test_room_waiting_rules_and_leave(self):
        for state in (W.COUNTDOWN, W.RACING, W.FINISHED):
            self.current = room(state)
            for command in (C.SET_DIFFICULTY, C.READY, C.UNREADY):
                self.deny(command, E.INVALID_STATE)
            self.allow(C.LEAVE)
            self.allow(C.GET_ROOM)

    def test_race_target_and_active_state(self):
        self.current = room(W.RACING, P.RACING)
        for command in (C.PROGRESS, C.FINISH):
            self.allow(command)
            self.deny(command, E.INVALID_RACE_ID, race_id="other-race")
        self.current = room(W.COUNTDOWN, P.PENDING_START)
        self.deny(C.FINISH, E.INVALID_STATE)
        self.deny(C.PROGRESS, E.INVALID_STATE)
        self.current = room(W.RACING, race_id="race-1")
        self.deny(C.FINISH, E.INVALID_STATE)

    def test_terminal_participant(self):
        for participant, code in ((P.COMPLETED, E.ALREADY_FINISHED), (P.DNF, E.PARTICIPANT_DNF)):
            self.current = room(W.RACING, participant)
            self.deny(C.PROGRESS, code)
            self.deny(C.FINISH, code)

    def test_get_result_current_finished_race(self):
        self.current = room(W.RACING, P.COMPLETED)
        self.deny(C.GET_RESULT, E.RESULT_NOT_READY)
        for participant in (P.COMPLETED, P.DNF):
            self.current = room(W.FINISHED, participant)
            self.allow(C.GET_RESULT)
            self.deny(C.GET_RESULT, E.INVALID_RACE_ID, race_id="other-race")
        self.current = room(W.FINISHED, P.PENDING_START)
        self.deny(C.GET_RESULT, E.FORBIDDEN)

    def test_room_chat_state(self):
        for state in (W.WAITING, W.FINISHED):
            self.current = room(state)
            self.allow(C.CHAT_ROOM)
        for state in (W.COUNTDOWN, W.RACING):
            self.current = room(state)
            self.deny(C.CHAT_ROOM, E.CHAT_DISABLED)

    def test_private_chat_sender_and_recipient(self):
        self.allow(C.CHAT_PRIVATE)
        self.session_lookup.assert_called_once_with("s2")
        for blocked in (room(W.COUNTDOWN), room(W.RACING, P.COMPLETED), snapshot(activity=A.IN_PRACTICE)):
            self.current = blocked
            self.session_lookup.reset_mock()
            self.deny(C.CHAT_PRIVATE, E.CHAT_DISABLED)
            self.session_lookup.assert_not_called()
        self.current = snapshot()
        for blocked in (room(W.COUNTDOWN), room(W.RACING), snapshot(activity=A.IN_PRACTICE), snapshot(R.ADMIN, A.ADMIN_DASHBOARD)):
            self.recipient = replace(blocked, connection_id="c2", session_id="s2")
            self.deny(C.CHAT_PRIVATE, E.CHAT_DISABLED)

    def test_global_chat_gate(self):
        for role in (R.PLAYER, R.GUEST):
            self.current = snapshot(role)
            self.allow(C.CHAT_GLOBAL)
            self.current = replace(room(W.WAITING), role=role)
            self.allow(C.CHAT_GLOBAL)
            self.current = replace(room(W.FINISHED, P.COMPLETED), role=role)
            self.allow(C.CHAT_GLOBAL)
        for blocked in (room(W.COUNTDOWN), room(W.RACING, P.RACING), snapshot(activity=A.IN_PRACTICE)):
            self.current = blocked
            self.deny(C.CHAT_GLOBAL, E.CHAT_DISABLED)

    def test_private_chat_offline_and_identity(self):
        self.recipient = None
        self.deny(C.CHAT_PRIVATE, E.RECIPIENT_OFFLINE)
        self.recipient = AuthorizationSnapshot("c2", S.DISCONNECTED)
        self.deny(C.CHAT_PRIVATE, E.RECIPIENT_OFFLINE)
        self.recipient = snapshot(connection_id="c2", session_id="wrong")
        with self.assertRaises(DispatchContractError):
            self.auth.authorize(context(C.CHAT_PRIVATE))
        self.recipient = object()
        with self.assertRaises(DispatchContractError):
            self.auth.authorize(context(C.CHAT_PRIVATE))

    def test_practice_target_and_state(self):
        self.current = snapshot(activity=A.IN_PRACTICE)
        self.allow(C.PRACTICE_FINISH)
        self.allow(C.PRACTICE_CANCEL)
        self.deny(C.PRACTICE_CANCEL, E.INVALID_PRACTICE_ID, practice_id="other")
        self.current = replace(self.current, practice_state=Q.COUNTDOWN)
        self.allow(C.PRACTICE_CANCEL)
        self.deny(C.PRACTICE_FINISH, E.INVALID_STATE)
        self.current = replace(self.current, practice_state=Q.COMPLETED)
        self.deny(C.PRACTICE_FINISH, E.PRACTICE_ALREADY_FINISHED)
        self.current = replace(self.current, practice_state=Q.EXPIRED)
        self.deny(C.PRACTICE_CANCEL, E.PRACTICE_TIMEOUT)
        self.current = replace(self.current, practice_state=Q.CANCELLED)
        self.deny(C.PRACTICE_CANCEL, E.INVALID_STATE)

    def test_authorization_uses_fresh_server_state(self):
        self.allow(C.GET_PROFILE)
        self.current = snapshot(R.GUEST)
        self.deny(C.GET_PROFILE, E.FORBIDDEN)
        self.current = None
        self.deny(C.GET_PROFILE, E.INVALID_STATE)
        self.assertEqual(self.connection_lookup.call_count, 3)

    def test_all_commands_have_a_positive_policy_example(self):
        # Construct a trusted allowed state independently of the policy table.
        for command in C:
            with self.subTest(command=command):
                self.current = snapshot()
                if command is C.HELLO:
                    self.current = unauth(S.NEGOTIATING)
                elif command in (C.LOGIN, C.REGISTER, C.GUEST):
                    self.current = unauth()
                elif command is C.PONG:
                    self.current = unauth(pending_ping_id="ping-1")
                elif command in (C.LIST_TEXTS, C.GET_TEXT, C.ADD_TEXT, C.UPDATE_TEXT, C.SET_TEXT_STATUS,
                                  C.GET_STATS, C.LIST_ACCOUNTS, C.SET_ACCOUNT_STATUS):
                    self.current = snapshot(R.ADMIN, A.ADMIN_DASHBOARD)
                elif command in (C.LEAVE, C.GET_ROOM, C.SET_DIFFICULTY, C.READY, C.UNREADY, C.CHAT_ROOM):
                    self.current = room()
                elif command in (C.REPLAY, C.GET_RESULT):
                    self.current = room(W.FINISHED, P.COMPLETED)
                elif command in (C.PROGRESS, C.FINISH):
                    self.current = room(W.RACING, P.RACING)
                elif command in (C.PRACTICE_FINISH, C.PRACTICE_CANCEL):
                    self.current = snapshot(activity=A.IN_PRACTICE)
                self.allow(command)

    def test_dispatcher_never_runs_denied_handler(self):
        self.current = snapshot(R.GUEST)
        handler = Mock(return_value=CommandOutcome.ok({}))
        sink = Mock()
        dispatcher = CommandDispatcher({C.GET_PROFILE: handler}, authorize=self.auth.authorize,
                                       assert_owner=self.owner, on_result=sink)
        event = ApplicationEvent.from_draft(draft(C.GET_PROFILE), sequence=1, received_at_ns=100)
        dispatcher.handle_event(event)
        handler.assert_not_called()
        self.assertEqual(sink.call_count, 1)
        result = sink.call_args.args[0]
        self.assertIs(result.outcome.status, DispatchStatus.ERR)
        self.assertIs(result.outcome.error_code, E.FORBIDDEN)
        self.assertTrue(result.should_reply)

    def test_denied_one_way_has_no_correlated_reply(self):
        handler = Mock(return_value=CommandOutcome.no_reply())
        dispatcher = CommandDispatcher({C.PROGRESS: handler}, authorize=self.auth.authorize,
                                       assert_owner=self.owner, on_result=Mock())
        event = ApplicationEvent.from_draft(draft(C.PROGRESS), sequence=1, received_at_ns=100)
        result = dispatcher.dispatch(event)
        handler.assert_not_called()
        self.assertIs(result.outcome.status, DispatchStatus.ERR)
        self.assertFalse(result.should_reply)

    def test_coordinator_rechecks_state_after_earlier_event(self):
        admission = EventAdmission()
        results = []
        holder = {}
        def owner():
            holder["coordinator"].assert_owner_thread()
        authorization = AuthorizationService(lambda _: self.current, lookup_session=self.session_lookup,
                                             assert_owner=owner)
        def logout(_):
            self.current = unauth()
            return CommandOutcome.ok({})
        profile = Mock(return_value=CommandOutcome.ok({}))
        dispatcher = CommandDispatcher({C.LOGOUT: logout, C.GET_PROFILE: profile},
                                       authorize=authorization.authorize, assert_owner=owner,
                                       on_result=results.append)
        handlers = dict.fromkeys(EventType, lambda _: None)
        handlers[EventType.COMMAND] = dispatcher.handle_event
        coordinator = ApplicationCoordinator(admission, handlers)
        holder["coordinator"] = coordinator
        admission.admit(draft(C.LOGOUT))
        admission.admit(draft(C.GET_PROFILE))
        admission.seal()
        coordinator.start()
        self.addCleanup(lambda: self.assertTrue(coordinator.join(5)))
        self.assertTrue(coordinator.join(5))
        self.assertIs(coordinator.state, CoordinatorState.STOPPED)
        self.assertEqual(coordinator.snapshot().processed_count, 2)
        self.assertEqual([r.outcome.status for r in results], [DispatchStatus.OK, DispatchStatus.ERR])
        self.assertIs(results[1].outcome.error_code, E.UNAUTHENTICATED)
        profile.assert_not_called()


if __name__ == "__main__":
    unittest.main()
