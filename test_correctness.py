#!/usr/bin/env python3
"""
Model-based correctness tests for counter servers.

Model: final_count[i] = total number of 'A'+i increment requests sent across
all clients. We build the workload, predict the final counts, run the server,
and verify its printed output matches.
"""

import sys, time, signal, socket, threading, subprocess, random

PORT = 9000

def wait_for_server(timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            s = socket.socket()
            s.connect(('127.0.0.1', PORT))
            s.close()
            return
        except ConnectionRefusedError:
            time.sleep(0.01)
    raise RuntimeError("server did not come up within 5s")

def recvall(s, n):
    data = b''
    while len(data) < n:
        chunk = s.recv(n - len(data))
        if not chunk:
            raise EOFError("connection closed mid-response")
        data += chunk
    return data

def run_client(requests: str):
    s = socket.socket()
    s.connect(('127.0.0.1', PORT))
    for c in requests:
        s.sendall(c.encode())
        recvall(s, 8)
    s.close()

def predict(workloads: list[str]) -> list[int]:
    counts = [0] * 26
    for w in workloads:
        for c in w:
            if 'A' <= c <= 'Z':
                counts[ord(c) - ord('A')] += 1
    return counts

def parse_output(text: str) -> list[int]:
    counts = [0] * 26
    for line in text.strip().splitlines():
        if ':' in line:
            letter, val = line.split(':', 1)
            letter = letter.strip()
            if len(letter) == 1 and 'a' <= letter <= 'z':
                counts[ord(letter) - ord('a')] = int(val.strip())
    return counts

def run_test(server_bin: str, name: str, workloads: list[str]) -> bool:
    expected = predict(workloads)

    proc = subprocess.Popen([server_bin], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        wait_for_server()
        threads = [threading.Thread(target=run_client, args=(w,)) for w in workloads]
        for t in threads: t.start()
        for t in threads: t.join()
        proc.send_signal(signal.SIGINT)
        stdout, _ = proc.communicate(timeout=5)
    except Exception as e:
        proc.kill(); proc.wait()
        print(f"FAIL [{name}]: {e}")
        return False

    actual = parse_output(stdout.decode())
    failures = [(i, expected[i], actual[i]) for i in range(26) if actual[i] != expected[i]]
    if failures:
        print(f"FAIL [{name}]")
        for i, exp, got in failures:
            print(f"  '{chr(ord('a') + i)}': expected {exp}, got {got}")
        return False
    print(f"PASS [{name}]")
    return True

def _make_workloads(rng: random.Random) -> list[tuple[str, list[str]]]:
    # Each client gets its own shuffled sequence so no two clients work in the
    # same order.  Reads ('a'-'z') are interspersed at ~9:1 ratio to writes.
    def shuffled_writes(n_writes: int) -> str:
        chars = [chr(ord('A') + rng.randrange(26)) for _ in range(n_writes)]
        rng.shuffle(chars)
        return ''.join(chars)

    def mixed(n_total: int, write_frac: float) -> str:
        seq = []
        for _ in range(n_total):
            if rng.random() < write_frac:
                seq.append(chr(ord('A') + rng.randrange(26)))
            else:
                seq.append(chr(ord('a') + rng.randrange(26)))
        return ''.join(seq)

    return [
        ("single client, 10 increments on 'a'",
         ["A" * 10]),

        ("single client, two counters",
         ["A" * 5 + "B" * 7]),

        ("4 concurrent clients, same counter, 100 increments each",
         ["A" * 100] * 4),

        ("26 concurrent clients, one per counter, 50 increments each",
         [chr(ord('A') + i) * 50 for i in range(26)]),

        ("10 concurrent clients, varied order, 1000 writes each",
         [shuffled_writes(1000) for _ in range(10)]),

        ("20 concurrent clients, mixed reads+writes (10% writes), varied order",
         [mixed(2000, 0.10) for _ in range(20)]),

        ("50 concurrent clients, mixed reads+writes (5% writes), varied order",
         [mixed(1000, 0.05) for _ in range(50)]),
    ]

TESTS = _make_workloads(random.Random(42))

if __name__ == '__main__':
    server = sys.argv[1] if len(sys.argv) > 1 else './server_thread_per'
    results = [run_test(server, name, workloads) for name, workloads in TESTS]
    sys.exit(0 if all(results) else 1)
