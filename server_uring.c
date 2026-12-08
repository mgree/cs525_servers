#include "common.h"
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <liburing.h>

/*
 * Each in-flight operation maps to one client_t.  We use the data pointer
 * in the SQE/CQE to identify who completed.  Two static sentinels serve as
 * tags for the always-pending accept and signal reads.
 *
 * The event loop drains every CQE already in the completion ring, queueing
 * follow-up SQEs as it goes, and only then makes a single
 * io_uring_submit_and_wait() call that both submits the whole batch and
 * blocks for the next completion.  Batch size thus adapts to load: ~1 when
 * idle (no added latency), large under load (few syscalls).
 */

#define QUEUE_DEPTH 2048

static uint64_t counters[NUM_COUNTERS];
static struct io_uring ring;

typedef enum { DIR_RECV, DIR_SEND } dir_t;

typedef struct {
    int      fd;
    dir_t    op;
    char     req_buf;
    uint64_t resp;
} client_t;

static client_t accept_tag;
static client_t signal_tag;

/* A batch can queue many SQEs, so the SQ may fill: flush it and retry. */
static struct io_uring_sqe *get_sqe(void) {
    struct io_uring_sqe *sqe;
    while (!(sqe = io_uring_get_sqe(&ring)))
        io_uring_submit(&ring);
    return sqe;
}

static void arm_accept(int lfd) {
    struct io_uring_sqe *sqe = get_sqe();
    io_uring_prep_accept(sqe, lfd, NULL, NULL, SOCK_NONBLOCK);
    io_uring_sqe_set_data(sqe, &accept_tag);
}

static void arm_recv(client_t *c) {
    c->op = DIR_RECV;
    struct io_uring_sqe *sqe = get_sqe();
    io_uring_prep_recv(sqe, c->fd, &c->req_buf, 1, 0);
    io_uring_sqe_set_data(sqe, c);
}

static void arm_send(client_t *c) {
    c->op = DIR_SEND;
    struct io_uring_sqe *sqe = get_sqe();
    io_uring_prep_send(sqe, c->fd, &c->resp, sizeof(c->resp), 0);
    io_uring_sqe_set_data(sqe, c);
}

int main(void) {
    raise_nofile();
    pin_to_cpu(1);
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, SIGINT);
    sigprocmask(SIG_BLOCK, &mask, NULL);
    int sfd = signalfd(-1, &mask, 0);

    io_uring_queue_init(QUEUE_DEPTH, &ring, 0);

    int lfd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK, 0);
    int opt = 1;
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    struct sockaddr_in addr = {
        .sin_family = AF_INET,
        .sin_port   = htons(PORT),
        .sin_addr   = { .s_addr = INADDR_ANY },
    };
    bind(lfd, (struct sockaddr *)&addr, sizeof(addr));
    listen(lfd, BACKLOG);

    arm_accept(lfd);
    {
        static struct signalfd_siginfo siginfo;
        struct io_uring_sqe *sqe = get_sqe();
        io_uring_prep_read(sqe, sfd, &siginfo, sizeof(siginfo), 0);
        io_uring_sqe_set_data(sqe, &signal_tag);
    }
    for (;;) {
        /* One syscall: submit everything queued, wait for >= 1 completion. */
        if (io_uring_submit_and_wait(&ring, 1) < 0) break;

        struct io_uring_cqe *cqe;
        unsigned head, n = 0;
        bool stop = false;

        io_uring_for_each_cqe(&ring, head, cqe) {
            n++;
            client_t *c = io_uring_cqe_get_data(cqe);
            int res = cqe->res;

            if (c == &signal_tag) { stop = true; break; }

            if (c == &accept_tag) {
                if (res >= 0) {
                    client_t *nc = malloc(sizeof(*nc));
                    nc->fd = res;
                    arm_recv(nc);
                }
                arm_accept(lfd);
                continue;
            }

            if (c->op == DIR_RECV) {
                if (res != 1) {
                    close(c->fd);
                    free(c);
                } else {
                    int idx;
                    op_t op = decode(c->req_buf, &idx);
                    if (op == OP_INVALID) c->resp = UINT64_MAX;
                    else if (op == OP_READ) c->resp = counters[idx];
                    else                    c->resp = ++counters[idx];
                    arm_send(c);
                }
            } else { /* DIR_SEND */
                if (res != (int)sizeof(c->resp)) {
                    close(c->fd);
                    free(c);
                } else {
                    arm_recv(c);
                }
            }
        }
        io_uring_cq_advance(&ring, n);
        if (stop) break;
    }

    close(lfd);
    close(sfd);
    io_uring_queue_exit(&ring);

    for (int i = 0; i < NUM_COUNTERS; i++)
        printf("%c: %lu\n", 'a' + i, (unsigned long)counters[i]);
    return 0;
}
