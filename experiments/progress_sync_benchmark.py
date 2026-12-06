"""Race synchronization benchmark measuring PROGRESS -> RACE snapshot cadence."""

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
    progress_updates_sent: int
    race_snapshots_received: int
    race_duration_ms: float

    def to_dict(self) -> dict[str, object]:
        return {
            "interval_ms": round(self.interval_ms, 2),
            "progress_updates_sent": self.progress_updates_sent,
            "race_snapshots_received": self.race_snapshots_received,
            "race_duration_ms": round(self.race_duration_ms, 2),
        }


def run_progress_sync_benchmark(
    *, interval_ms: int = 100, progress_steps: int = 5,
) -> ProgressSyncResult:
    """Measure batched RACE broadcast frequency for a two-racer room on loopback."""
    passage_text = "Buổi sáng trên phố cổ thật trong lành, nắng nhẹ chiếu qua từng hàng cây xanh mát."
    provider = TextProvider((
        TextPassage("tv-bench-1", Difficulty.EASY, passage_text, len(passage_text), "Bench"),
    ))
    runtimes: Queue[ServerRuntime] = Queue(maxsize=1)

    def supervise() -> None:
        runtime = ServerRuntime(
            ServerConfig("127.0.0.1", 0, 8, enable_guest=True),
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

    try:
        host, port = runtime.network.server.bound_address
        s1, s2 = ClientSession(host, port), ClientSession(host, port)
        s1.connect()
        s2.connect()
        AuthController(s1).enter_guest("Sync1")
        AuthController(s2).enter_guest("Sync2")
        l1, l2 = LobbyController(s1), LobbyController(s2)

        room = l1.create_room(
            name="SyncRoom", capacity=4, room_type=RoomType.PUBLIC,
            difficulty=Difficulty.EASY, password=None,
        )
        l2.join_room(room.room_id, None)
        l1.set_ready(room.room_id, True)
        l2.set_ready(room.room_id, True)

        race_id = None
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            l1.poll_room(room.room_id)
            l2.poll_room(room.room_id)
            for ev in l1.poll_race_events():
                if ev.command is ServerMessage.GO:
                    race_id = ev.payload["race_id"]
            if race_id is not None:
                break
            time.sleep(0.02)
        if race_id is None:
            raise AssertionError("Race did not reach GO state.")

        t_race = time.perf_counter()
        sent = 0
        race_snapshots = 0
        step_chars = max(1, len(passage_text) // max(1, progress_steps))
        for step in range(1, progress_steps + 1):
            chars = min(len(passage_text), step * step_chars)
            l1.send_progress(race_id, chars)
            l2.send_progress(race_id, chars)
            sent += 2
            time.sleep(max(0.03, (interval_ms / 1000.0) * 0.6))
            for lobby in (l1, l2):
                lobby.poll_room(room.room_id)
                for ev in lobby.poll_race_events():
                    if ev.command is ServerMessage.RACE:
                        race_snapshots += 1

        # Wait briefly for final batched snapshot before FINISH.
        time.sleep((interval_ms / 1000.0) + 0.05)
        for lobby in (l1, l2):
            lobby.poll_room(room.room_id)
            for ev in lobby.poll_race_events():
                if ev.command is ServerMessage.RACE:
                    race_snapshots += 1

        l1.submit_finish(race_id, passage_text)
        l2.submit_finish(race_id, passage_text)
        race_ms = (time.perf_counter() - t_race) * 1000.0

        s1.close()
        s2.close()
    finally:
        runtime.request_shutdown()
        thread.join(10)

    return ProgressSyncResult(
        interval_ms=float(interval_ms),
        progress_updates_sent=sent,
        race_snapshots_received=race_snapshots,
        race_duration_ms=race_ms,
    )
