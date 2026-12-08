#!/usr/bin/env python3
"""
bench.py — start a server, run the load test, save a timestamped CDF, render it.

Usage:
    python bench.py ./server_thread_per [--rate R] [--duration D]
"""

import argparse
import datetime
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def wait_for_server(host='127.0.0.1', port=9000, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            # Bounded connect: an unreachable host (dropped SYNs) would
            # otherwise block for the kernel's ~2 min TCP connect timeout.
            with socket.create_connection((host, port), timeout=1.0):
                return
        except OSError:  # refused, timed out, unreachable, ...
            time.sleep(0.05)
    raise RuntimeError(f"server at {host}:{port} did not respond within {timeout:.0f}s")


def read_cdf_stats(cdf_file):
    """Parse attempted/failed from the '# attempted=X failed=Y' header line."""
    with open(cdf_file) as f:
        line = f.readline()
    attempted = failed = 0
    if line.startswith('#'):
        for part in line[1:].split():
            k, _, v = part.partition('=')
            if k == 'attempted': attempted = int(v)
            if k == 'failed':    failed    = int(v)
    return attempted, failed


def render_cdf(cdf_file, png_file, title):
    attempted, failed = read_cdf_stats(cdf_file)
    success_pct = 100 * (attempted - failed) / attempted if attempted else 100.0
    fail_pct    = 100 - success_pct

    # Only draw the success-ceiling annotation when there are meaningful failures.
    if fail_pct >= 0.1:
        ceiling_lines = f"""\
set arrow from graph 0, first {success_pct} to graph 1, first {success_pct} \\
    nohead lc rgb '#666666' dt 4 lw 1.5
set label '{fail_pct:.1f}% failed' \\
    at graph 0.99, first {min(success_pct + 2, 98)} right tc rgb '#666666' font "Sans,11"
"""
    else:
        ceiling_lines = ''

    script = f"""\
set terminal png size 1400,900 font "Sans,13" noenhanced
set output '{png_file}'
set title '{title}' font "Sans,14"
set xlabel 'Latency (ms)'
set ylabel 'Percentile'
set xrange [0:*]
set yrange [0:100]
set ytics 0,10,100
set grid xtics ytics
set key off
set datafile separator ','
set arrow from graph 0, first 99   to graph 1, first 99   nohead lc rgb '#cc0000' dt 2 lw 1.5
set arrow from graph 0, first 99.9 to graph 1, first 99.9 nohead lc rgb '#884400' dt 3 lw 1.5
set label 'P99'   at graph 0.01, first 99.6  tc rgb '#cc0000' font "Sans,11"
set label 'P99.9' at graph 0.01, first 99.95 tc rgb '#884400' font "Sans,11"
{ceiling_lines}plot '{cdf_file}' skip 2 using 1:2 with lines lw 2.5 lc rgb '#1f77b4'
"""
    with tempfile.NamedTemporaryFile('w', suffix='.gnuplot', delete=False) as f:
        f.write(script)
        script_path = f.name
    try:
        result = subprocess.run(['gnuplot', script_path], capture_output=True, text=True)
        if result.returncode != 0:
            print(f"gnuplot error:\n{result.stderr}", file=sys.stderr)
            return False
        return True
    finally:
        os.unlink(script_path)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('server', nargs='?', default=None,
                    help='Path to server binary (omit to target a remote host)')
    ap.add_argument('--host', default='127.0.0.1',
                    help='Server host (default: 127.0.0.1)')
    ap.add_argument('--port', type=int, default=9000,
                    help='Server port (default: 9000)')
    ap.add_argument('--rate', type=float, default=None,
                    help='Client arrival rate in clients/sec (default: unbounded)')
    ap.add_argument('--duration', type=float, default=10.0,
                    help='Load test duration in seconds (default 10)')
    ap.add_argument('--seed', type=int, default=42)
    ap.add_argument('--tag', default=None,
                    help='Optional label appended to output filenames')
    args = ap.parse_args()

    ts = datetime.datetime.now().strftime('%Y%m%dT%H%M%S')
    server_name = os.path.basename(args.server) if args.server else f'{args.host}_{args.port}'
    rate_tag = 'unbounded' if args.rate is None else f'rate{args.rate:.0f}'
    stem = f'{server_name}_{ts}_{rate_tag}' + (f'_{args.tag}' if args.tag else '')
    cdf_file = f'cdf_{stem}.csv'
    png_file = f'cdf_{stem}.png'

    # Start server (local only)
    proc = None
    if args.server:
        print(f"[bench] starting {args.server}")
        proc = subprocess.Popen([args.server],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for_server(args.host, args.port)
    except RuntimeError as e:
        if proc:
            proc.kill(); proc.wait()
        sys.exit(f"[bench] {e}")
    print(f"[bench] server up at {args.host}:{args.port}")

    # Run load test pinned to CPU 0
    rate_desc = 'unbounded' if args.rate is None else f'{args.rate} clients/s'
    print(f"[bench] load test: rate={rate_desc}  duration={args.duration}s")
    load_test = os.path.join(HERE, 'load_test.py')
    cmd = ['taskset', '-c', '0', sys.executable, load_test,
           '--host', args.host,
           '--port', str(args.port),
           '--duration', str(args.duration),
           '--seed', str(args.seed),
           '--cdf', cdf_file]
    if args.rate is not None:
        cmd += ['--rate', str(args.rate)]
    try:
        result = subprocess.run(cmd, text=True, timeout=args.duration + 10)
    except subprocess.TimeoutExpired:
        sys.exit("[bench] load test timed out")

    # Shut down server (local only)
    if proc:
        proc.send_signal(signal.SIGINT)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.wait()

    if result.returncode != 0:
        sys.exit(f"[bench] load test failed (exit {result.returncode})")

    if not os.path.exists(cdf_file):
        sys.exit("[bench] no CDF file produced")
    print(f"[bench] CDF saved to {cdf_file}")

    # Render
    title = f"{server_name} — {rate_desc}, {args.duration:.0f}s"
    print(f"[bench] rendering {png_file}")
    if render_cdf(cdf_file, png_file, title):
        print(f"[bench] done → {png_file}")
    else:
        print(f"[bench] gnuplot failed; raw data is in {cdf_file}", file=sys.stderr)


if __name__ == '__main__':
    main()
