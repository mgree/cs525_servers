#!/usr/bin/env python3
"""
Open-loop load tester for counter servers.

Clients arrive at a Poisson rate. Each client makes a heavy-tailed number of
pipelined requests (9:1 reads to writes) and records per-request latency.
Use --rate to sweep load levels; report key CDF percentiles and QPS.
"""

import asyncio
import argparse
import math
import random
import time

def sample_nreqs(rng: random.Random) -> int:
    # Pareto(1.5): ~65% of clients send 1 request, heavy tail up to cap.
    return min(int(rng.paretovariate(1.5)), 10_000)


def sample_requests(rng: random.Random, n: int) -> bytes:
    out = bytearray(n)
    for i in range(n):
        counter = rng.randrange(26)
        out[i] = ord('A' if rng.random() < 0.1 else 'a') + counter
    return bytes(out)


async def run_client(rng: random.Random, latencies: list[float],
                     stats: dict[str, int],
                     sem: asyncio.Semaphore, timeout: float,
                     host: str, port: int) -> None:
    nreqs = sample_nreqs(rng)
    reqs = sample_requests(rng, nreqs)
    stats['attempted'] += nreqs
    received = 0
    try:
        async with sem:
            async with asyncio.timeout(timeout):
                reader, writer = await asyncio.open_connection(host, port)
                send_times = []
                for b in reqs:
                    writer.write(bytes([b]))
                    send_times.append(time.perf_counter())
                await writer.drain()
                for t_send in send_times:
                    await reader.readexactly(8)
                    latencies.append(time.perf_counter() - t_send)
                    received += 1
                writer.close()
                await writer.wait_closed()
    except Exception:
        pass
    finally:
        stats['failed'] += nreqs - received


async def load_test(rate: float | None, duration: float, seed: int,
                    concurrency: int, timeout: float,
                    host: str, port: int) -> tuple[list[float], dict[str, int]]:
    rng = random.Random(seed)
    latencies: list[float] = []
    stats: dict[str, int] = {'attempted': 0, 'failed': 0}
    tasks: set[asyncio.Task] = set()
    sem = asyncio.Semaphore(concurrency)

    t_end = time.monotonic() + duration
    while time.monotonic() < t_end:
        await asyncio.sleep(rng.expovariate(rate) if rate is not None else 0)
        task = asyncio.create_task(run_client(rng, latencies, stats, sem, timeout, host, port))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    return latencies, stats


def percentile(sorted_ms: list[float], p: float) -> float:
    n = len(sorted_ms)
    idx = min(int(math.ceil(p / 100 * n)) - 1, n - 1)
    return sorted_ms[max(0, idx)]


def report(latencies: list[float], stats: dict[str, int],
           rate: float, duration: float) -> None:
    attempted = stats['attempted']
    failed = stats['failed']
    n = len(latencies)
    if attempted == 0:
        print(f"target rate  : {'unbounded' if rate is None else f'{rate:.1f} clients/s'} — no requests attempted")
        return
    fail_pct = 100 * failed / attempted
    print(f"target rate  : {'unbounded' if rate is None else f'{rate:.1f} clients/s'}")
    print(f"actual rate  : {attempted / duration:.0f} req/s attempted, "
          f"{n / duration:.0f} QPS succeeded")
    print(f"failed       : {failed} / {attempted}  ({fail_pct:.1f}%)")
    if n == 0:
        return
    s = sorted(x * 1000 for x in latencies)
    print(f"latency (ms) :")
    for label, p in [("P50", 50), ("P90", 90), ("P99", 99),
                     ("P99.9", 99.9), ("PMAX", 100)]:
        print(f"  {label:<6} {percentile(s, p):.3f}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--rate', type=float, default=None,
                    help='Client arrival rate (clients/sec; omit for unbounded)')
    ap.add_argument('--duration', type=float, default=10.0,
                    help='Test duration in seconds (default 10)')
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--concurrency', type=int, default=1000,
                    help='Max simultaneous open connections (default 1000)')
    ap.add_argument('--timeout', type=float, default=5.0,
                    help='Per-client timeout in seconds (default 5)')
    ap.add_argument('--host', default='127.0.0.1',
                    help='Server host (default: 127.0.0.1)')
    ap.add_argument('--port', type=int, default=9000,
                    help='Server port (default: 9000)')
    ap.add_argument('--cdf', metavar='FILE',
                    help='Write full CDF as CSV (latency_ms,percentile) to FILE')
    args = ap.parse_args()

    latencies, stats = asyncio.run(load_test(args.rate, args.duration, args.seed,
                                             args.concurrency, args.timeout,
                                             args.host, args.port))
    report(latencies, stats, args.rate, args.duration)

    if args.cdf and latencies:
        s = sorted(x * 1000 for x in latencies)
        n_attempted = stats['attempted']
        with open(args.cdf, 'w') as f:
            f.write(f'# attempted={n_attempted} failed={stats["failed"]}\n')
            f.write('latency_ms,percentile\n')
            for i, v in enumerate(s):
                f.write(f'{v:.6f},{100 * (i + 1) / n_attempted:.6f}\n')
        print(f"CDF written to {args.cdf}")


if __name__ == '__main__':
    main()
