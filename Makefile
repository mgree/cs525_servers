CC     = gcc
CFLAGS = -Wall -Wextra -O2 -g -pthread -D_GNU_SOURCE

all: server_thread_per server_thread_pool server_epoll server_uring

server_thread_per: server_thread_per.c common.h
	$(CC) $(CFLAGS) -o $@ $<

server_thread_pool: server_thread_pool.c common.h
	$(CC) $(CFLAGS) -o $@ $<

server_epoll: server_epoll.c common.h
	$(CC) $(CFLAGS) -o $@ $<

server_uring: server_uring.c common.h
	$(CC) $(CFLAGS) -o $@ $< -luring

test: server_thread_per client
	./test_correctness.sh ./server_thread_per

deploy: server_thread_per server_thread_pool server_epoll server_uring
	scp $^ cs525:

clean:
	rm -f server_thread_per server_thread_pool server_epoll server_uring client

.PHONY: all test clean deploy
