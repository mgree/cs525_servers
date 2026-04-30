#include "common.h"
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include <sched.h>
#include <pthread.h>
#include <sys/socket.h>
#include <netinet/in.h>
static uint64_t counters[NUM_COUNTERS];
static pthread_rwlock_t rwlocks[NUM_COUNTERS];
static volatile sig_atomic_t should_shutdown = 0;

static void sigint(int sig) { (void)sig; should_shutdown = 1; }

/* --- work queue --- */

#define QCAP 256

typedef struct {
    int             buf[QCAP];
    int             head, len;
    int             nthreads;
    pthread_mutex_t mu;
    pthread_cond_t  work;   /* workers wait: queue non-empty or shutdown */
    pthread_cond_t  room;   /* main waits: queue not full */
    pthread_cond_t  idle;   /* main waits: nthreads reached zero */
} queue_t;

static queue_t q;

/* Caller holds q.mu and must have verified q.len < QCAP. */
static void enqueue_locked(int fd) {
    q.buf[(q.head + q.len) % QCAP] = fd;
    q.len++;
}

static int dequeue_locked(void) {
    int fd = q.buf[q.head];
    q.head = (q.head + 1) % QCAP;
    q.len--;
    return fd;
}

/* --- connection servicing --- */

static void service(int fd) {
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
}

/* --- worker thread --- */

static void *worker(void *arg) {
    pin_to_cpu((int)(intptr_t)arg);
    pthread_mutex_lock(&q.mu);
    for (;;) {
        while (q.len == 0 && !should_shutdown)
            pthread_cond_wait(&q.work, &q.mu);
        if (q.len == 0) break;
        int fd = dequeue_locked();
        pthread_cond_signal(&q.room);
        pthread_mutex_unlock(&q.mu);
        service(fd);
        pthread_mutex_lock(&q.mu);
    }
    if (--q.nthreads == 0)
        pthread_cond_signal(&q.idle);
    pthread_mutex_unlock(&q.mu);
    return NULL;
}

static void spawn_worker(int cpu) {  /* caller holds q.mu */
    pthread_t t;
    pthread_create(&t, NULL, worker, (void *)(intptr_t)cpu);
    pthread_detach(t);
    q.nthreads++;
}

int main(int argc, char **argv) {
    raise_nofile();
    struct sigaction sa = { .sa_handler = sigint, .sa_flags = 0 };
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);

    for (int i = 0; i < NUM_COUNTERS; i++)
        pthread_rwlock_init(&rwlocks[i], NULL);

    pthread_mutex_init(&q.mu, NULL);
    pthread_cond_init(&q.work, NULL);
    pthread_cond_init(&q.room, NULL);
    pthread_cond_init(&q.idle, NULL);

    int nworkers = 256;
    {
        int opt;
        while ((opt = getopt(argc, argv, "n:")) != -1)
            if (opt == 'n') nworkers = atoi(optarg);
    }

    /* CPU 0 reserved for benchmark.
     * Main (accept) thread → CPU 1.
     * Workers → CPUs 2..ncpus-1 (round-robin by index). */
    int ncpus = (int)sysconf(_SC_NPROCESSORS_ONLN);
    if (ncpus >= 2) pin_to_cpu(1);
    int first_worker_cpu  = ncpus >= 3 ? 2 : 1;
    int num_worker_cpus   = ncpus >= 3 ? ncpus - 2 : 1;

    pthread_mutex_lock(&q.mu);
    for (int i = 0; i < nworkers; i++)
        spawn_worker(first_worker_cpu + (i % num_worker_cpus));
    pthread_mutex_unlock(&q.mu);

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
        pthread_mutex_lock(&q.mu);
        while (q.len == QCAP)
            pthread_cond_wait(&q.room, &q.mu);
        enqueue_locked(cfd);
        pthread_cond_signal(&q.work);
        pthread_mutex_unlock(&q.mu);
    }

    close(lfd);

    pthread_mutex_lock(&q.mu);
    pthread_cond_broadcast(&q.work);
    while (q.nthreads > 0)
        pthread_cond_wait(&q.idle, &q.mu);
    pthread_mutex_unlock(&q.mu);

    for (int i = 0; i < NUM_COUNTERS; i++)
        printf("%c: %lu\n", 'a' + i, (unsigned long)counters[i]);
    return 0;
}
