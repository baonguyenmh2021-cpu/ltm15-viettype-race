"""Race synchronization benchmark measuring PROGRESS -> RACE cadence and GO skew."""

from dataclasses import dataclass
import threading
import time
from queue import Queue

from client.features.auth.controller import AuthController
from client.features.lobby.controller import LobbyController
from client.network.client_session import ClientSession
from common.commands import ServerMessage
from common.enums import Difficulty, RoomType
from server.business.race.models import TextPassage
from server.business.race.text_provider import TextProvider
from server.config import ServerConfig
from server.runtime import ServerRuntime


@dataclass(frozen=True, slots=True)
class ProgressSyncResult:
    interval_ms: float
    players: int
    progress_updates_sent: int
    race_snapshots_received: int
    go_skew_ms: float
    race_duration_ms: float

    def to_dict(self) -> dict[str, object]:
        return {
            "interval_ms": round(self.interval_ms, 2),
            "players": self.players,
            "progress_updates_sent": self.progress_updates_sent,
            "race_snapshots_received": self.race_snapshots_received,
            "go_skew_ms": round(self.go_skew_ms, 3),
            "race_duration_ms": round(self.race_duration_ms, 2),
        }


def run_progress_sync_benchmark(
    *, interval_ms: int = 100, progress_steps: int = 5, players: int = 2,
) -> ProgressSyncResult:
    """Measure batched RACE broadcast frequency and GO arrival skew for N players."""
    if not 2 <= players <= 8:
        raise ValueError("players must be between 2 and 8.")

    passage_text = "Buổi sáng trên phố cổ thật trong lành, nắng nhẹ chiếu qua từng hàng cây xanh mát."
    provider = TextProvider((
        TextPassage("tv-bench-1", Difficulty.EASY, passage_text, len(passage_text), "Bench"),
    ))
    runtimes: Queue[ServerRuntime] = Queue(maxsize=1)

    def supervise() -> None:
        runtime = ServerRuntime(
            ServerConfig("127.0.0.1", 0, max(12, players + 4), enable_guest=True),
            text_provider=provider,
            countdown_seconds=1,
            race_timeout_seconds=15.0,
            progress_interval_ns=interval_ms * 1_000_000,
        )
        runtimes.put(runtime)
        runtime.run()

    thread = threading.Thread(target=supervise, daemon=True)
    thread.start()
    runtime = runtimes.get(timeout=5)
    if not runtime.ready.wait(5):
        runtime.request_shutdown()
        raise RuntimeError("ServerRuntime failed to become ready.")

    sessions: list[ClientSession] = []
    try:
        host, port = runtime.network.server.bound_address
        lobbies: list[LobbyController] = []
        for idx in range(players):
            session = ClientSession(host, port)
            session.connect()
            AuthController(session).enter_guest(f"Sync{idx + 1}")
            sessions.append(session)
            lobbies.append(LobbyController(session))

        room = lobbies[0].create_room(
            name="SyncRoom", capacity=players, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        for lobby in lobbies[1:]:
            lobby.join_room(room.room_id, None)
        for lobby in lobbies:
            lobby.set_ready(room.room_id, True)

        go_times: dict[int, float] = {}
        race_ids: dict[int, str] = {}
        wait_errors: list[BaseException] = []
        barrier = threading.Barrier(players)

        def await_go(idx: int, lobby: LobbyController) -> None:
            try:
                barrier.wait(timeout=5)
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    lobby.poll_room(room.room_id)
                    for ev in lobby.poll_race_events():
                        if ev.command is ServerMessage.GO:
                            go_times[idx] = time.perf_counter()
                            race_ids[idx] = str(ev.payload["race_id"])
                            return
                    time.sleep(0.002)
            except BaseException as exc:
                wait_errors.append(exc)

        waiters = [
            threading.Thread(target=await_go, args=(idx, lobby), daemon=True)
            for idx, lobby in enumerate(lobbies)
        ]
        for waiter in waiters:
            waiter.start()
        for waiter in waiters:
            waiter.join(timeout=6)

        if wait_errors:
            raise RuntimeError(f"GO wait failed: {wait_errors[0]}")
        if len(go_times) != players or 0 not in race_ids:
            raise AssertionError("Not all players reached GO state.")

        race_id = race_ids[0]
        go_skew_ms = (max(go_times.values()) - min(go_times.values())) * 1000.0

        t_race = time.perf_counter()
        sent = 0
        race_snapshots = 0
        step_chars = max(1, len(passage_text) // max(1, progress_steps))
        for step in range(1, progress_steps + 1):
            chars = min(len(passage_text), step * step_chars)
            for lobby in lobbies:
                lobby.send_progress(race_id, chars)
                sent += 1
            time.sleep(max(0.03, (interval_ms / 1000.0) * 0.6))
            for lobby in lobbies:
                lobby.poll_room(room.room_id)
                for ev in lobby.poll_race_events():
                    if ev.command is ServerMessage.RACE:
                        race_snapshots += 1

        # Wait briefly for final batched snapshot before FINISH.
        time.sleep((interval_ms / 1000.0) + 0.05)
        for lobby in lobbies:
            lobby.poll_room(room.room_id)
            for ev in lobby.poll_race_events():
                if ev.command is ServerMessage.RACE:
                    race_snapshots += 1

        for lobby in lobbies:
            lobby.submit_finish(race_id, passage_text)
        race_ms = (time.perf_counter() - t_race) * 1000.0
    finally:
        for session in sessions:
            session.close()
        runtime.request_shutdown()
        thread.join(10)

    return ProgressSyncResult(
        interval_ms=float(interval_ms),
        players=players,
        progress_updates_sent=sent,
        race_snapshots_received=race_snapshots,
        go_skew_ms=go_skew_ms,
        race_duration_ms=race_ms,
    )
