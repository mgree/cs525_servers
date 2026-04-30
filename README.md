# counter server

26 counters, one for each letter of the alphabet

1-byte request: `a`–`z` reads · `A`–`Z` increments · 8-byte `uint64_t` response

a single connection can make many requests

# four implementations

there are four servers: a thread-per-client server, a thread-pool server, an `epoll`-based server, and an `io_uring`-based server.

# tests

the accompanying `test_correctness.py` runs unit tests

`load_test.py` runs an individual load test

`bench.py` runs a load test and summarizes statistical output

`compare_cdfs.py` collates several cdfs following a particular naming convention

# known bugs

`server_thread_per` races with clients at termination
