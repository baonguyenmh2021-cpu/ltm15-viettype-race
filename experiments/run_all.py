"""Run all network experiments and save JSON + CSV reports to experiments/results/."""

import csv
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import platform

from experiments.progress_sync_benchmark import run_progress_sync_benchmark
from experiments.tcp_rtt_benchmark import run_tcp_rtt_benchmark
from experiments.udp_loss_experiment import run_udp_loss_experiment


def run_all_experiments(
    output_dir: Path | str = Path("experiments/results"),
    *,
    tcp_clients: tuple[int, ...] = (1, 2, 4),
    tcp_requests: int = 15,
    udp_losses: tuple[float, ...] = (0.0, 0.25, 0.5),
    udp_trials: int = 4,
    sync_intervals_ms: tuple[int, ...] = (100, 200),
    sync_players: tuple[int, ...] = (2, 8),
) -> dict[str, object]:
    """Execute TCP RTT, UDP loss, and Progress Sync benchmarks and write reports."""
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    tcp_results = [
        run_tcp_rtt_benchmark(clients=n, requests_per_client=tcp_requests).to_dict()
        for n in tcp_clients
    ]
    udp_results = [
        run_udp_loss_experiment(loss_rate=loss, trials=udp_trials).to_dict()
        for loss in udp_losses
    ]
    sync_results = [
        run_progress_sync_benchmark(interval_ms=ms, players=players).to_dict()
        for players in sync_players
        for ms in sync_intervals_ms
    ]

    summary = {
        "generated_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "environment": {
            "os": platform.platform(),
            "cpu_count": os.cpu_count(),
            "python_version": platform.python_version(),
        },
        "tcp_rtt": tcp_results,
        "udp_loss": udp_results,
        "progress_sync": sync_results,
    }
    json_path = target_dir / "latest_summary.json"
    json_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")

    csv_path = target_dir / "tcp_rtt_summary.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(tcp_results[0].keys()))
        writer.writeheader()
        writer.writerows(tcp_results)

    return summary


if __name__ == "__main__":
    report = run_all_experiments()
    print(json.dumps(report, indent=2, ensure_ascii=False))
