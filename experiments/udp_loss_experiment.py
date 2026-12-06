"""UDP discovery reliability & latency experiment under simulated packet loss."""

from dataclasses import dataclass
import threading
import time

from client.network.udp_discovery import UDPDiscoveryClient
from server.network.udp_discovery import UDPDiscoveryServer


@dataclass(frozen=True, slots=True)
class UdpLossResult:
    loss_rate: float
    trials: int
    successes: int
    success_rate: float
    mean_ms: float

    def to_dict(self) -> dict[str, object]:
        return {
            "loss_rate": self.loss_rate,
            "trials": self.trials,
            "successes": self.successes,
            "success_rate": round(self.success_rate, 4),
            "mean_ms": round(self.mean_ms, 2),
        }


def run_udp_loss_experiment(
    *, loss_rate: float = 0.0, trials: int = 5, timeout_seconds: float = 0.25,
) -> UdpLossResult:
    """Measure UDP discovery success rate across controlled loss rates on loopback."""
    server = UDPDiscoveryServer(
        host="127.0.0.1",
        udp_port=0,
        tcp_port=9012,
        server_name="BenchServer",
        loss=loss_rate,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    if not server.ready.wait(5):
        server.stop()
        raise RuntimeError("UDPDiscoveryServer failed to become ready.")

    try:
        _, bound_udp = server.bound_address
        client = UDPDiscoveryClient(
            udp_port=bound_udp,
            broadcast_address="127.0.0.1",
            timeout=timeout_seconds,
        )
        successes = 0
        durations_ms: list[float] = []
        for _ in range(trials):
            t0 = time.perf_counter()
            found = client.discover()
            durations_ms.append((time.perf_counter() - t0) * 1000.0)
            if any(srv.tcp_port == 9012 for srv in found):
                successes += 1
    finally:
        server.stop()
        thread.join(5)

    mean_ms = sum(durations_ms) / max(1, len(durations_ms))
    return UdpLossResult(
        loss_rate=loss_rate,
        trials=trials,
        successes=successes,
        success_rate=successes / max(1, trials),
        mean_ms=mean_ms,
    )
