"""TCP VTRP request/response RTT & concurrency benchmark against ServerRuntime."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import statistics
import threading
import time
from queue import Queue

from client.features.auth.controller import AuthController
from client.features.chat.controller import ChatController
from client.network.client_session import ClientSession
from server.config import ServerConfig
from server.runtime import ServerRuntime


@dataclass(frozen=True, slots=True)
class TcpRttResult:
    clients: int
    requests_per_client: int
    total_requests: int
    total_seconds: float
    throughput_rps: float
    min_ms: float
    mean_ms: float
    p95_ms: float
    max_ms: float

    def to_dict(self) -> dict[str, object]:
        return {
            "clients": self.clients,
            "requests_per_client": self.requests_per_client,
            "total_requests": self.total_requests,
            "total_seconds": round(self.total_seconds, 4),
            "throughput_rps": round(self.throughput_rps, 2),
            "min_ms": round(self.min_ms, 3),
            "mean_ms": round(self.mean_ms, 3),
            "p95_ms": round(self.p95_ms, 3),
            "max_ms": round(self.max_ms, 3),
        }


def run_tcp_rtt_benchmark(
    *, clients: int = 2, requests_per_client: int = 20,
) -> TcpRttResult:
    """Measure TCP LIST_ONLINE RTT distribution and throughput across N clients."""
    runtimes: Queue[ServerRuntime] = Queue(maxsize=1)

    def supervise() -> None:
        runtime = ServerRuntime(ServerConfig("127.0.0.1", 0, max(8, clients + 4), enable_guest=True))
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
        sessions: list[ClientSession] = []
        controllers: list[ChatController] = []
        for idx in range(clients):
            session = ClientSession(host, port)
            session.connect()
            AuthController(session).enter_guest(f"Bench{idx + 1}")
            sessions.append(session)
            controllers.append(ChatController(session))

        def worker(ctrl: ChatController) -> list[float]:
            latencies: list[float] = []
            for _ in range(requests_per_client):
                t0 = time.perf_counter()
                ctrl.list_online()
                latencies.append((time.perf_counter() - t0) * 1000.0)
            return latencies

        t_start = time.perf_counter()
        all_ms: list[float] = []
        with ThreadPoolExecutor(max_workers=max(1, clients)) as pool:
            for batch in pool.map(worker, controllers):
                all_ms.extend(batch)
        elapsed = max(1e-6, time.perf_counter() - t_start)

        for session in sessions:
            session.close()
    finally:
        runtime.request_shutdown()
        thread.join(10)

    sorted_ms = sorted(all_ms)
    p95_index = min(len(sorted_ms) - 1, int(0.95 * (len(sorted_ms) - 1)))
    total_reqs = len(sorted_ms)
    return TcpRttResult(
        clients=clients,
        requests_per_client=requests_per_client,
        total_requests=total_reqs,
        total_seconds=elapsed,
        throughput_rps=total_reqs / elapsed,
        min_ms=sorted_ms[0],
        mean_ms=statistics.fmean(sorted_ms),
        p95_ms=sorted_ms[p95_index],
        max_ms=sorted_ms[-1],
    )
