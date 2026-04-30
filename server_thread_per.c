#include "common.h"
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <signal.h>
#include <pthread.h>
#include <sched.h>
#include <sys/socket.h>
#include <netinet/in.h>
static uint64_t counters[NUM_COUNTERS];
static pthread_rwlock_t rwlocks[NUM_COUNTERS];
static volatile sig_atomic_t should_shutdown = 0;

static void sigint(int sig) { (void)sig; should_shutdown = 1; }

static cpu_set_t worker_cpus;

static void init_worker_cpus(void) {
    int ncpus = (int)sysconf(_SC_NPROCESSORS_ONLN);
    CPU_ZERO(&worker_cpus);
    for (int i = 1; i < ncpus; i++)
        CPU_SET(i, &worker_cpus);
}

static void pin_to_worker_cpus(void) {
    sched_setaffinity(0, sizeof(worker_cpus), &worker_cpus);
}

static void *client_thread(void *arg) {
    pin_to_worker_cpus();
    int fd = (int)(intptr_t)arg;
    char buf;
    ssize_t n;
    for (;;) {
        do { n = read(fd, &buf, 1); } while (n < 0 && errno == EINTR);
        if (n != 1) break;
        int idx;
        op_t op = decode(buf, &idx);
        uint64_t resp;
        if (op == OP_INVALID) {
            resp = UINT64_MAX;
        } else if (op == OP_READ) {
            pthread_rwlock_rdlock(&rwlocks[idx]);
            resp = counters[idx];
            pthread_rwlock_unlock(&rwlocks[idx]);
        } else {
            pthread_rwlock_wrlock(&rwlocks[idx]);
            resp = ++counters[idx];
            pthread_rwlock_unlock(&rwlocks[idx]);
        }
        do { n = write(fd, &resp, sizeof(resp)); } while (n < 0 && errno == EINTR);
        if (n != (ssize_t)sizeof(resp)) break;
    }
    close(fd);
    return NULL;
}

int main(void) {
    raise_nofile();
    struct sigaction sa = { .sa_handler = sigint, .sa_flags = 0 };
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);

    for (int i = 0; i < NUM_COUNTERS; i++)
        pthread_rwlock_init(&rwlocks[i], NULL);

    init_worker_cpus();
    pin_to_worker_cpus();

    int lfd = socket(AF_INET, SOCK_STREAM, 0);
    int opt = 1;
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    struct sockaddr_in addr = {
        .sin_family = AF_INET,
        .sin_port   = htons(PORT),
        .sin_addr   = { .s_addr = INADDR_ANY },
    };
    bind(lfd, (struct sockaddr *)&addr, sizeof(addr));
    listen(lfd, BACKLOG);

    while (!should_shutdown) {
        int cfd = accept(lfd, NULL, NULL);
        if (cfd < 0) {
            if (errno == EINTR && should_shutdown) break;
            if (errno == ECONNABORTED) continue;
            perror("accept"); break;
        }
        pthread_t t;
        pthread_create(&t, NULL, client_thread, (void *)(intptr_t)cfd);
        pthread_detach(t);
    }

    close(lfd);

    for (int i = 0; i < NUM_COUNTERS; i++)
        printf("%c: %lu\n", 'a' + i, (unsigned long)counters[i]);
    return 0;
}
