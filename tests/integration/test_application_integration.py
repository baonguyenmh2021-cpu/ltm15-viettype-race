"""LTM15 / N05.9: Application Layer integration tests. Author: Nguyen.

All eight application modules are real. Test-only business handlers, registry
and lifecycle adapters deliberately do not implement production authentication,
rooms or persistence. Real Connection/ConnectionManager and VTRP codec are
used; frames are injected at the decoded-command boundary and read from the
outbound queues, NOT sent through a running TCPServer. No external DB needed.
"""
from dataclasses import replace
import socket
import threading
import time
import unittest
from queue import Empty

from common.commands import ClientCommand as C, ServerMessage as M
from common.constants import PROTOCOL_VERSION
from common.enums import (ActivityState as A, ConnectionState as S, Role as R,
                          RoomState as W, ParticipantState as P)
from common.error_codes import DraftErrorCode as E, ERROR_CODES_FINALIZED
from common.protocol import decode_message, encode_message, ProtocolError
from server.application.authorization import AuthorizationService, AuthorizationSnapshot
from server.application.command_dispatcher import (CommandDispatcher, CommandOutcome,
                                                    DispatchResult)
from server.application.coordinator import ApplicationCoordinator, CoordinatorState
from server.application.event_admission import EventAdmission, AdmissionStatus
from server.application.event_publisher import EventPublisher, Audience
from server.application.events import (EventDraft, EventType, ConnectedPayload,
                                       DisconnectPayload, TimerPayload)
from server.application.lifecycle import ApplicationLifecycle, LifecycleState
from server.application.worker_pool import (BackgroundWorkerPool, JobDraft,
                                            WorkerJobRejected, PoolState)
from server.network.connection import Connection
from server.network.connection_manager import ConnectionManager, AdmissionResult

WAIT = 5.0


class Harness:
    """Local composition fixture, never imported by production server code."""

    def __init__(self, case, *, normal_capacity=32, control_reserve=16,
                 allow_draft_errors=True, handlers=None, job_handler=None):
        self.case = case
        self.admission = EventAdmission(normal_capacity, control_reserve)
        self.manager = ConnectionManager(max_clients=8)
        self.connections = {}
        self.initial = {}
        self.sessions = {}  # Only coordinator mutates after start.
        self.generation = {}
        self.pending_jobs = {}
        self.trace = []
        self.calls = []
        self.violations = []
        self.stale = []
        self.closed = []
        self.producer_open = False
        self.shutting_down = False
        self.quiesce_pending = None
        self.gates = []
        mapping = dict.fromkeys(EventType, self.record)
        mapping.update({EventType.CONNECTED: self.connected,
                        EventType.COMMAND: self.command,
                        EventType.DISCONNECT: self.disconnected,
                        EventType.WORKER_COMPLETED: self.completed,
                        EventType.PROTOCOL_VIOLATION: self.violation,
                        EventType.SHUTDOWN: self.shutdown_event})
        self.coordinator = ApplicationCoordinator(self.admission, mapping)
        self.pool = BackgroundWorkerPool(self.admission,
            {"verify": job_handler or (lambda job: {"verified": True})},
            assert_owner=self.coordinator.assert_owner_thread)
        self.lifecycle = ApplicationLifecycle(self.admission, self.coordinator, self.pool,
            start_producers=self.start_producers, stop_ingress=self.stop_ingress,
            quiesce_producers=self.quiesce, disconnect=self.disconnect,
            disconnect_capacity=8)
        self.publisher = EventPublisher(self.manager, resolve_audience=self.resolve,
            request_disconnect=self.lifecycle.request_disconnect,
            assert_owner=self.coordinator.assert_owner_thread,
            allow_draft_errors=allow_draft_errors)
        auth = AuthorizationService(self.sessions.get, lookup_session=self.lookup_session,
                                    assert_owner=self.coordinator.assert_owner_thread)
        routes = {C.HELLO: self.hello, C.GUEST: self.guest, C.LOGOUT: self.logout,
                  C.GET_PROFILE: self.profile, C.GET_STATS: self.stats,
                  C.CHAT_ROOM: self.chat, C.PROGRESS: self.progress,
                  C.LIST_ONLINE: self.online, C.PONG: self.pong,
                  C.LOGIN: self.login}
        routes.update(handlers or {})
        self.dispatcher = CommandDispatcher(routes, authorize=auth.authorize,
            assert_owner=self.coordinator.assert_owner_thread,
            on_result=self.publisher.handle_result)
        case.addCleanup(self.cleanup)

    def add(self, name, *, state=S.NEGOTIATING, role=None, activity=None,
            capacity=16, **extra):
        # socketpair is available on Windows and uses real connected sockets.
        # The address here is fixture metadata, not a discovered peer address.
        sock, peer = socket.socketpair()
        self.case.addCleanup(sock.close)
        self.case.addCleanup(peer.close)
        conn = Connection(sock, ("127.0.0.1", 19015), queue_capacity=capacity)
        self.case.assertIs(self.manager.register(conn), AdmissionResult.ACCEPTED)
        self.connections[name] = conn
        cid = conn.connection_id
        self.initial[cid] = AuthorizationSnapshot(cid, state, role=role,
            activity=activity, session_id=name if role is not None else None, **extra)
        return conn

    def player(self, name, **kwargs):
        return self.add(name, state=S.AUTHENTICATED, role=R.PLAYER,
                        activity=kwargs.pop("activity", A.LOBBY), **kwargs)

    def record(self, event):
        self.coordinator.assert_owner_thread()
        self.trace.append((event.sequence, event.event_type, event.connection_id))

    def connected(self, event):
        self.record(event)
        cid = event.connection_id
        self.sessions[cid] = self.initial[cid]
        self.generation[cid] = 0

    def disconnected(self, event):
        self.record(event)
        cid = event.connection_id
        self.sessions.pop(cid, None)
        self.generation.pop(cid, None)

    def violation(self, event):
        self.record(event)
        self.violations.append(event.payload.code)

    def command(self, event):
        self.record(event)
        self.dispatcher.handle_event(event)

    def start_producers(self):
        self.producer_open = True
        for cid in self.initial:
            result = self.admission.admit(EventDraft(event_type=EventType.CONNECTED,
                connection_id=cid, payload=ConnectedPayload("127.0.0.1", 19015)))
            if not result.accepted:
                raise RuntimeError("Fixture CONNECTED admission failed")

    def stop_ingress(self):
        self.producer_open = False

    def disconnect(self, cid, reason):
        # Supervisor-side fixture adapter: real close, then explicit cleanup event.
        conn = self.manager.get(cid)
        if conn is None:
            return
        conn.close(reason)
        self.manager.remove(cid)
        self.closed.append(cid)
        result = self.admission.admit(EventDraft(event_type=EventType.DISCONNECT,
                      connection_id=cid, payload=DisconnectPayload(reason)))
        if not result.accepted:
            raise RuntimeError("Fixture DISCONNECT admission failed")

    def quiesce(self, remaining):
        self.quiesce_pending = len(self.pending_jobs)
        for conn in self.manager.snapshot():
            self.disconnect(conn.connection_id, "Fixture shutdown")
        return True

    def shutdown_event(self, event):
        self.record(event)
        self.shutting_down = True
        self.publisher.publish_global(M.SERVER_SHUTDOWN, {"reason": "Test shutdown"})

    def lookup_session(self, sid):
        return next((s for s in self.sessions.values() if s.session_id == sid), None)

    def resolve(self, scope, resource, message):
        self.coordinator.assert_owner_thread()
        participants = [s for s in self.sessions.values() if s.role in (R.PLAYER, R.GUEST)]
        if scope is Audience.ROOM:
            return tuple(s.connection_id for s in participants if s.room_id == resource)
        if scope is Audience.RACE:
            return tuple(s.connection_id for s in participants if s.race_id == resource
                         and s.participant_state is not None)
        if scope is Audience.LOBBY:
            return tuple(s.connection_id for s in participants if s.activity is A.LOBBY)
        if scope is Audience.PARTICIPANTS:
            return tuple(s.connection_id for s in participants)
        raise RuntimeError("Unexpected fixture audience")

    def called(self, ctx):
        self.coordinator.assert_owner_thread()
        self.calls.append((ctx.command, ctx.connection_id, ctx.request_id))

    def hello(self, ctx):
        self.called(ctx)
        self.sessions[ctx.connection_id] = AuthorizationSnapshot(ctx.connection_id, S.CONNECTED)
        return CommandOutcome.ok({"version": PROTOCOL_VERSION})

    def guest(self, ctx):
        self.called(ctx)
        cid = ctx.connection_id
        self.generation[cid] += 1
        self.sessions[cid] = AuthorizationSnapshot(cid, S.AUTHENTICATED, R.GUEST,
                                                     A.LOBBY, "guest-" + cid)
        return CommandOutcome.ok({"role": "GUEST"})

    def logout(self, ctx):
        self.called(ctx)
        cid = ctx.connection_id
        self.generation[cid] += 1
        self.sessions[cid] = AuthorizationSnapshot(cid, S.CONNECTED)
        return CommandOutcome.ok({})

    def profile(self, ctx):
        self.called(ctx)
        return CommandOutcome.ok({"name": "Người chơi"})

    def stats(self, ctx):
        self.called(ctx)
        return CommandOutcome.ok({"count": 1})

    def chat(self, ctx):
        self.called(ctx)
        body = ctx.payload.body
        room = body["room_id"]
        self.publisher.publish_room(room, M.CHAT_MESSAGE,
                                    {"room_id": room, "content": body["content"]})
        return CommandOutcome.ok({})

    def progress(self, ctx):
        self.called(ctx)
        body = ctx.payload.body
        race = body["race_id"]
        self.publisher.publish_race(race, M.RACE, {"race_id": race,
                                    "correct_chars": body["correct_chars"]})
        return CommandOutcome.no_reply()

    def online(self, ctx):
        self.called(ctx)
        self.publisher.publish_global(M.ONLINE_UPDATE, {"users": []})
        self.publisher.publish_global(M.ROOM_LIST_CHANGED, {"revision": 1})
        return CommandOutcome.ok({})

    def pong(self, ctx):
        self.called(ctx)
        cid = ctx.connection_id
        self.sessions[cid] = replace(self.sessions[cid], pending_ping_id=None)
        return CommandOutcome.no_reply()

    def login(self, ctx):
        self.called(ctx)
        cid = ctx.connection_id
        generation = self.generation[cid]
        # No real credentials or password processing in this fixture.
        submission = self.pool.submit(JobDraft(operation="verify", connection_id=cid,
                                               session_generation=generation, data={}))
        if not submission.accepted:
            return CommandOutcome.err(E.INVALID_STATE)
        self.pending_jobs[submission.job_id] = (ctx, generation)
        return CommandOutcome.deferred(submission.job_id)

    def completed(self, event):
        self.record(event)
        result = event.payload
        ctx, generation = self.pending_jobs.pop(result.job_id)
        cid = ctx.connection_id
        if (event.connection_id != cid or result.operation != "verify"
                or result.session_generation != generation
                or self.generation.get(cid) != generation
                or self.sessions.get(cid) is None
                or self.sessions[cid].connection_state is not S.CONNECTED):
            self.stale.append(result.job_id)
            return
        if result.succeeded:
            self.generation[cid] += 1
            self.sessions[cid] = AuthorizationSnapshot(cid, S.AUTHENTICATED,
                                          R.PLAYER, A.LOBBY, "player-" + cid)
            outcome = CommandOutcome.ok({"role": "PLAYER"})
        else:
            outcome = CommandOutcome.err(result.error_code)
        self.publisher.publish_result(DispatchResult(ctx, outcome))

    def start(self):
        self.case.assertTrue(self.lifecycle.start(), self.lifecycle.report)
        self.wait_processed(self.admission.snapshot().last_sequence)

    def submit(self, name, command, req_id=None, **payload):
        if req_id is not None:
            payload["req_id"] = req_id
        frame = encode_message(command, payload)
        message = decode_message(frame[:-1], from_client=True)
        result = self.admission.admit(EventDraft.from_command(
                       self.connections[name].connection_id, message))
        self.case.assertTrue(result.accepted, result.status)
        return result.event.sequence

    def wait_for(self, predicate, *, allow_failed=False):
        deadline = time.monotonic() + WAIT
        while not predicate():
            if not allow_failed and self.coordinator.state is CoordinatorState.FAILED:
                self.case.fail(f"Coordinator failed: {self.coordinator.snapshot()}")
            if time.monotonic() >= deadline:
                self.case.fail("Integration condition timed out")
            time.sleep(0.005)

    def wait_processed(self, seq):
        self.wait_for(lambda: self.coordinator.snapshot().last_processed_sequence >= seq)

    def send(self, *args, **kwargs):
        seq = self.submit(*args, **kwargs)
        self.wait_processed(seq)
        return seq

    def frames(self, name):
        queue = self.connections[name].send_queue
        messages = []
        while True:
            try:
                frame = queue.get_nowait()
            except Empty:
                return messages
            try:
                self.case.assertTrue(frame.endswith(b"\n"))
                messages.append(decode_message(frame[:-1], from_client=False))
            finally:
                queue.task_done()

    def clean_stop(self):
        report = self.lifecycle.shutdown(WAIT)
        self.case.assertTrue(report.clean, report)
        self.case.assertIs(report.state, LifecycleState.STOPPED)
        self.case.assertFalse(report.coordinator_alive or report.workers_alive)
        self.case.assertTrue(report.producers_quiesced)
        self.case.assertEqual((report.pending_events, report.outstanding_jobs,
                         report.undelivered_completions, report.pending_disconnects), (0, 0, 0, 0))
        self.case.assertEqual(self.manager.count, 0)
        self.case.assertEqual(self.sessions, {})
        self.case.assertEqual(self.pending_jobs, {})
        return report

    def cleanup(self):
        for gate in self.gates:
            gate.set()
        try:
            if self.lifecycle.report is None:
                self.lifecycle.shutdown(WAIT)
        finally:
            # Failed lifecycle is terminal. Release/join test threads explicitly.
            self.pool.stop_accepting()
            self.admission.seal()
            self.case.assertTrue(self.pool.join(WAIT))
            if self.coordinator.state is not CoordinatorState.NEW:
                self.case.assertTrue(self.coordinator.join(WAIT))
            for conn in self.manager.snapshot():
                conn.close("Test cleanup")
                self.manager.remove(conn.connection_id)


class TestApplicationIntegration(unittest.TestCase):
    def make(self, **kwargs):
        return Harness(self, **kwargs)

    def assert_reply(self, msg, request_id, command, code=None):
        self.assertIs(msg.command, M.OK if code is None else M.ERR)
        self.assertEqual(msg.payload["req_id"], request_id)
        self.assertEqual(msg.payload["cmd"], command.value)
        self.assertEqual(msg.error_code, None if code is None else int(code))

    # AI01: complete HELLO pipeline, reply isolated, duplicate denied.
    def test_01_hello_and_origin(self):
        h = self.make(); h.add("a"); h.add("b"); h.start()
        h.send("a", C.HELLO, "q1", version=PROTOCOL_VERSION)
        h.send("a", C.HELLO, "q2", version=PROTOCOL_VERSION)
        first, second = h.frames("a")
        self.assert_reply(first, "q1", C.HELLO)
        self.assertEqual(first.payload["data"]["version"], PROTOCOL_VERSION)
        self.assert_reply(second, "q2", C.HELLO, E.INVALID_STATE)
        self.assertEqual(h.frames("b"), [])
        self.assertEqual(len(h.calls), 1)
        h.clean_stop()

    # AI02: real authorization checks, no handler side effects on denial.
    def test_02_role_guard(self):
        h = self.make(); h.player("p")
        h.add("g", state=S.AUTHENTICATED, role=R.GUEST, activity=A.LOBBY)
        h.add("admin", state=S.AUTHENTICATED, role=R.ADMIN, activity=A.ADMIN_DASHBOARD)
        h.start()
        h.send("p", C.GET_STATS, "q1", section="ALL")
        h.send("g", C.GET_PROFILE, "q2")
        h.send("admin", C.GET_STATS, "q3", section="ALL")
        self.assert_reply(h.frames("p")[0], "q1", C.GET_STATS, E.FORBIDDEN)
        self.assert_reply(h.frames("g")[0], "q2", C.GET_PROFILE, E.FORBIDDEN)
        self.assert_reply(h.frames("admin")[0], "q3", C.GET_STATS)
        self.assertEqual([c[0] for c in h.calls], [C.GET_STATS])
        h.clean_stop()

    # AI03: authorization reads fresh state after a queued logout.
    def test_03_logout_then_queued_profile(self):
        h = self.make(); h.player("a"); h.start()
        h.submit("a", C.LOGOUT, "q1")
        seq = h.submit("a", C.GET_PROFILE, "q2")
        h.wait_processed(seq)
        a, b = h.frames("a")
        self.assert_reply(a, "q1", C.LOGOUT)
        self.assert_reply(b, "q2", C.GET_PROFILE, E.UNAUTHENTICATED)
        self.assertEqual([c[0] for c in h.calls], [C.LOGOUT])
        h.clean_stop()

    # AI04: room routing + resource mismatch, Unicode preserved.
    def test_04_room_isolation(self):
        h = self.make()
        for name, room in (("a", "r1"), ("b", "r1"), ("c", "r2")):
            h.player(name, activity=A.IN_ROOM, room_id=room, room_state=W.WAITING)
        h.start()
        h.send("a", C.CHAT_ROOM, "q1", room_id="r1", content="Xin chào Việt Nam")
        event, reply = h.frames("a")
        self.assertIs(event.command, M.CHAT_MESSAGE)
        self.assertEqual(event.payload["content"], "Xin chào Việt Nam")
        self.assert_reply(reply, "q1", C.CHAT_ROOM)
        self.assertEqual(h.frames("b"), [event]); self.assertEqual(h.frames("c"), [])
        h.send("a", C.CHAT_ROOM, "q2", room_id="r2", content="Không được gửi")
        self.assert_reply(h.frames("a")[0], "q2", C.CHAT_ROOM, E.NOT_IN_ROOM)
        self.assertEqual(h.frames("b"), []); self.assertEqual(h.frames("c"), [])
        h.clean_stop()

    # AI05: race recipient set differs from room membership; no OK for PROGRESS.
    def test_05_race_audience(self):
        h = self.make()
        for name in ("a", "b"):
            h.player(name, activity=A.IN_ROOM, room_id="r1", room_state=W.RACING,
                     race_id="race-1", participant_state=P.RACING)
        h.player("observer", activity=A.IN_ROOM, room_id="r1", room_state=W.RACING)
        h.player("other", activity=A.IN_ROOM, room_id="r2", room_state=W.RACING,
                 race_id="race-2", participant_state=P.RACING)
        h.start(); h.send("a", C.PROGRESS, race_id="race-1", correct_chars=12)
        event, = h.frames("a")
        self.assertIs(event.command, M.RACE)
        self.assertEqual(h.frames("b"), [event])
        self.assertEqual(h.frames("observer"), []); self.assertEqual(h.frames("other"), [])
        h.send("a", C.PROGRESS, race_id="race-2", correct_chars=13)
        self.assertEqual(h.frames("a"), [])
        self.assertEqual(h.frames("other"), [])
        self.assertEqual(len(h.calls), 1)
        h.clean_stop()

    # AI06: lobby, participant and global scopes differ.
    def test_06_global_audiences(self):
        h = self.make(); h.player("a")
        h.player("b", activity=A.IN_ROOM, room_id="r1", room_state=W.WAITING)
        h.add("admin", state=S.AUTHENTICATED, role=R.ADMIN, activity=A.ADMIN_DASHBOARD)
        h.add("new"); h.start(); h.send("a", C.LIST_ONLINE, "q1")
        self.assertEqual([m.command for m in h.frames("a")], [M.ONLINE_UPDATE, M.ROOM_LIST_CHANGED, M.OK])
        self.assertEqual([m.command for m in h.frames("b")], [M.ONLINE_UPDATE])
        self.assertEqual(h.frames("admin"), []); self.assertEqual(h.frames("new"), [])
        h.clean_stop()
        for name in h.connections:
            self.assertEqual([m.command for m in h.frames(name)], [M.SERVER_SHUTDOWN])

    # AI07: accepted PONG clears pending ping; duplicate ignored without reply.
    def test_07_pong_one_way(self):
        h = self.make(); h.player("a", pending_ping_id="ping-1"); h.start()
        h.send("a", C.PONG, ping_id="wrong")
        h.send("a", C.PONG, ping_id="ping-1")
        h.send("a", C.PONG, ping_id="ping-1")
        self.assertEqual([c[0] for c in h.calls], [C.PONG])
        self.assertEqual(h.frames("a"), [])
        h.clean_stop()

    # AI08: deferred reply and other commands while worker is blocked.
    def test_08_deferred_login_nonblocking(self):
        entered, release = threading.Event(), threading.Event()
        def verify(job):
            entered.set()
            if not release.wait(WAIT):
                raise RuntimeError("Fixture gate timeout")
            return {"verified": True}
        h = self.make(job_handler=verify); h.gates.append(release)
        h.add("a", state=S.CONNECTED); h.player("b"); h.start()
        h.send("a", C.LOGIN, "q1", username="player1", password="FixturePassword123!")
        self.assertTrue(entered.wait(WAIT))
        self.assertEqual(h.frames("a"), [])
        h.send("b", C.GET_PROFILE, "q2")
        self.assert_reply(h.frames("b")[0], "q2", C.GET_PROFILE)
        release.set()
        h.wait_for(lambda: any(t[1] is EventType.WORKER_COMPLETED for t in h.trace))
        h.wait_for(lambda: not h.connections["a"].send_queue.empty())
        self.assert_reply(h.frames("a")[0], "q1", C.LOGIN)
        h.send("a", C.GET_PROFILE, "q3")
        self.assert_reply(h.frames("a")[0], "q3", C.GET_PROFILE)
        h.clean_stop()

    # AI09: stale completion after generation change (test registry contract).
    def test_09_stale_completion(self):
        entered, release = threading.Event(), threading.Event()
        def verify(job):
            entered.set()
            if not release.wait(WAIT):
                raise RuntimeError("Fixture gate timeout")
            return {"verified": True}
        h = self.make(job_handler=verify); h.gates.append(release)
        h.add("a", state=S.CONNECTED); h.start()
        h.send("a", C.LOGIN, "q1", username="player1", password="FixturePassword123!")
        self.assertTrue(entered.wait(WAIT))
        h.send("a", C.GUEST, "q2", nickname="Guest1")
        self.assert_reply(h.frames("a")[0], "q2", C.GUEST)
        release.set(); h.wait_for(lambda: len(h.stale) == 1)
        h.send("a", C.GET_PROFILE, "q3")
        msg, = h.frames("a")
        self.assert_reply(msg, "q3", C.GET_PROFILE, E.FORBIDDEN)
        h.clean_stop()

    # AI10: expected worker rejection is correlated, coordinator stays alive.
    def test_10_failed_job(self):
        def reject(job):
            raise WorkerJobRejected(E.INVALID_CREDENTIALS)
        h = self.make(job_handler=reject); h.add("a", state=S.CONNECTED); h.start()
        h.send("a", C.LOGIN, "q1", username="player1", password="FixturePassword123!")
        h.wait_for(lambda: not h.connections["a"].send_queue.empty())
        self.assert_reply(h.frames("a")[0], "q1", C.LOGIN, E.INVALID_CREDENTIALS)
        h.send("a", C.GUEST, "q2", nickname="Guest1")
        self.assert_reply(h.frames("a")[0], "q2", C.GUEST)
        h.wait_for(lambda: h.pool.snapshot().failed_job_count == 1)
        self.assertEqual(h.pool.snapshot().failed_job_count, 1)
        h.clean_stop()

    # AI11: one saturated connection does not stop other recipients.
    def test_11_slow_client_isolation(self):
        h = self.make()
        for name, capacity in (("slow", 1), ("fast", 16), ("other", 16)):
            h.player(name, capacity=capacity, activity=A.IN_ROOM, room_id="r1", room_state=W.WAITING)
        h.start()
        h.send("slow", C.GET_PROFILE, "q0")  # fill slow queue
        h.send("fast", C.CHAT_ROOM, "q1", room_id="r1", content="First")
        self.assertEqual(h.lifecycle.pending_disconnects, 1)
        self.assertEqual([m.command for m in h.frames("fast")], [M.CHAT_MESSAGE, M.OK])
        self.assertEqual([m.command for m in h.frames("other")], [M.CHAT_MESSAGE])
        self.assertEqual([m.command for m in h.frames("slow")], [M.OK])
        h.send("fast", C.CHAT_ROOM, "q2", room_id="r1", content="Second")
        self.assertEqual(h.frames("slow"), [])  # quarantine despite freed slot
        self.assertEqual(h.lifecycle.pending_disconnects, 1)
        self.assertTrue(h.lifecycle.poll())
        h.wait_processed(h.admission.snapshot().last_sequence)
        cid = h.connections["slow"].connection_id
        self.assertTrue(h.connections["slow"].is_closed)
        self.assertIsNone(h.manager.get(cid)); self.assertEqual(h.closed.count(cid), 1)
        self.assertEqual([m.command for m in h.frames("other")], [M.CHAT_MESSAGE])
        h.clean_stop()

    # AI12: control reserve overflow is surfaced to supervisor, never clean.
    def test_12_control_overflow(self):
        entered, release = threading.Event(), threading.Event()
        def hold(ctx):
            entered.set()
            if not release.wait(WAIT):
                raise RuntimeError("Fixture gate timeout")
            return CommandOutcome.ok({})
        h = self.make(normal_capacity=1, control_reserve=1, handlers={C.GET_PROFILE: hold})
        h.gates.append(release); h.player("a"); h.start()
        h.submit("a", C.GET_PROFILE, "q1"); self.assertTrue(entered.wait(WAIT))
        h.submit("a", C.GET_PROFILE, "q2")
        timer = EventDraft(event_type=EventType.TIMER, connection_id=None,
                     payload=TimerPayload("t1", "test", "r1", 0, 0))
        self.assertTrue(h.admission.admit(timer).accepted)
        self.assertIs(h.admission.admit(timer).status, AdmissionStatus.CONTROL_FULL)
        self.assertFalse(h.lifecycle.poll())
        release.set(); h.wait_processed(h.admission.snapshot().last_sequence)
        report = h.lifecycle.shutdown(WAIT)
        self.assertFalse(report.clean)
        self.assertIn(("ADMISSION", "CONTROL_FULL"), [(i.stage, i.code) for i in report.issues])
        self.assertFalse(h.coordinator.is_alive or h.pool.is_alive)

    # AI13: unexpected service error stops coordinator, preserves backlog.
    def test_13_fail_fast_backlog(self):
        entered, release = threading.Event(), threading.Event()
        def broken(ctx):
            entered.set()
            if not release.wait(WAIT):
                raise RuntimeError("Fixture gate timeout")
            raise RuntimeError("Fixture service failure")
        h = self.make(handlers={C.GET_PROFILE: broken}); h.gates.append(release)
        h.player("a"); h.start()
        h.submit("a", C.GET_PROFILE, "q1"); self.assertTrue(entered.wait(WAIT))
        h.submit("a", C.GET_PROFILE, "q2"); release.set()
        h.wait_for(lambda: h.coordinator.state is CoordinatorState.FAILED, allow_failed=True)
        self.assertFalse(h.lifecycle.poll())
        report = h.lifecycle.shutdown(WAIT)
        self.assertFalse(report.clean)
        self.assertGreaterEqual(report.pending_events, 1)
        self.assertEqual(h.frames("a"), [])
        self.assertFalse(h.coordinator.is_alive or h.pool.is_alive)

    # AI14: shutdown drains accepted deferred command and completion.
    def test_14_shutdown_drains_jobs(self):
        h = self.make(); h.add("a", state=S.CONNECTED); h.start()
        h.submit("a", C.LOGIN, "q1", username="player1", password="FixturePassword123!")
        h.clean_stop()
        self.assertEqual(h.quiesce_pending, 0)
        self.assertEqual(h.pool.snapshot().admitted_count, 1)
        messages = h.frames("a")
        self.assertEqual(sorted(m.command.value for m in messages), ["OK", "SERVER_SHUTDOWN"])
        self.assert_reply(next(m for m in messages if m.command is M.OK), "q1", C.LOGIN)
        types = [t[1] for t in h.trace]
        self.assertLess(types.index(EventType.COMMAND), types.index(EventType.SHUTDOWN))
        self.assertLess(types.index(EventType.WORKER_COMPLETED), types.index(EventType.DISCONNECT))
        self.assertEqual([t[0] for t in h.trace], list(range(1, len(h.trace) + 1)))

    # AI15: production default codec gate must not silently emit draft errors.
    def test_15_draft_error_gate(self):
        h = self.make(allow_draft_errors=False)
        h.add("g", state=S.AUTHENTICATED, role=R.GUEST, activity=A.LOBBY); h.start()
        seq = h.submit("g", C.GET_PROFILE, "q1")
        if ERROR_CODES_FINALIZED:
            h.wait_processed(seq)
            self.assert_reply(h.frames("g")[0], "q1", C.GET_PROFILE, E.FORBIDDEN)
            h.clean_stop()
        else:
            h.wait_for(lambda: h.coordinator.state is CoordinatorState.FAILED, allow_failed=True)
            self.assertEqual(h.frames("g"), [])
            self.assertFalse(h.lifecycle.poll())
            self.assertFalse(h.lifecycle.shutdown(WAIT).clean)
        self.assertEqual(h.calls, [])

    # AI16: codec error converted to safe internal event, no command dispatch.
    def test_16_protocol_violation_event(self):
        h = self.make(); conn = h.add("a"); h.start()
        with self.assertRaises(ProtocolError) as caught:
            decode_message(b"HELLO|{bad-json}", from_client=True)
        result = h.admission.admit(EventDraft.from_protocol_error(conn.connection_id, caught.exception))
        self.assertTrue(result.accepted); h.wait_processed(result.event.sequence)
        self.assertEqual(h.violations, [caught.exception.code]); self.assertEqual(h.calls, [])
        self.assertEqual(h.frames("a"), [])
        h.send("a", C.HELLO, "q1", version=PROTOCOL_VERSION)
        self.assert_reply(h.frames("a")[0], "q1", C.HELLO)
        h.clean_stop()


if __name__ == "__main__":
    unittest.main()
