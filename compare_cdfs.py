#!/usr/bin/env python3
"""
compare_cdfs.py — overlay CDF curves for all servers at each rate.

Reads cdf_*.csv files in the current directory, groups by rate tag,
and produces one PNG per rate with all servers overlaid.
"""

import glob
import os
import re
import subprocess
import sys
import tempfile

# Display order, labels, and gnuplot line colors.
SERVERS = [
    ('per',     'thread-per-client', '#1f77b4'),
    ('pool256', 'thread pool (256)', '#ff7f0e'),
    ('pool64',  'thread pool (64)',  '#d62728'),
    ('epoll',   'epoll',             '#2ca02c'),
    ('uring',   'io_uring',          '#9467bd'),
]

def read_stats(path):
    attempted = failed = 0
    with open(path) as f:
        line = f.readline()
    if line.startswith('#'):
        for part in line[1:].split():
            k, _, v = part.partition('=')
            if k == 'attempted': attempted = int(v)
            if k == 'failed':    failed    = int(v)
    return attempted, failed


def find_files():
    """Return {rate_tag: {server_tag: path}}."""
    groups: dict[str, dict[str, str]] = {}
    for path in glob.glob('cdf_*.csv'):
        m = re.search(r'_(rate\d+)_(\w+)\.csv$', path)
        if not m:
            continue
        rate_tag, server_tag = m.group(1), m.group(2)
        groups.setdefault(rate_tag, {})[server_tag] = path
    return groups


def render(rate_tag, files):
    rate = rate_tag.removeprefix('rate')
    png = f'compare_{rate_tag}.png'

    plot_lines = []
    for server_tag, label, color in SERVERS:
        path = files.get(server_tag)
        if not path:
            continue
        attempted, failed = read_stats(path)
        fail_pct = 100 * failed / attempted if attempted else 0
        suffix = f' ({fail_pct:.1f}% failed)' if fail_pct >= 0.1 else ''
        plot_lines.append(
            f"'{path}' skip 2 using 1:2 with lines lw 2.5 lc rgb '{color}'"
            f" title '{label}{suffix}'"
        )

    if not plot_lines:
        print(f"[compare] no data for {rate_tag}, skipping")
        return

    script = f"""\
set terminal png size 1400,900 font "Sans,13" noenhanced
set output '{png}'
set title 'Latency CDF — {rate} clients/s' font "Sans,14"
set xlabel 'Latency (ms)'
set ylabel 'Percentile'
set xrange [0:*]
set yrange [0:100]
set ytics 0,10,100
set grid xtics ytics
set key top left
set datafile separator ','
set arrow from graph 0, first 99   to graph 1, first 99   nohead lc rgb '#cc0000' dt 2 lw 1
set arrow from graph 0, first 99.9 to graph 1, first 99.9 nohead lc rgb '#884400' dt 3 lw 1
set label 'P99'   at graph 0.01, first 99.6  tc rgb '#cc0000' font "Sans,11"
set label 'P99.9' at graph 0.01, first 99.95 tc rgb '#884400' font "Sans,11"
plot {', \\\n     '.join(plot_lines)}
"""
    with tempfile.NamedTemporaryFile('w', suffix='.gnuplot', delete=False) as f:
        f.write(script)
        script_path = f.name
    try:
        result = subprocess.run(['gnuplot', script_path], capture_output=True, text=True)
        if result.returncode != 0:
            print(f"gnuplot error for {rate_tag}:\n{result.stderr}", file=sys.stderr)
        else:
            print(f"[compare] wrote {png}")
    finally:
        os.unlink(script_path)


def main():
    groups = find_files()
    if not groups:
        sys.exit("no cdf_*_rate*_<server>.csv files found in current directory")
    for rate_tag in sorted(groups):
        render(rate_tag, groups[rate_tag])


if __name__ == '__main__':
    main()
