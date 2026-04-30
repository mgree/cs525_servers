#include "common.h"
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/epoll.h>
#include <netinet/in.h>

#define MAX_EVENTS 64

static uint64_t counters[NUM_COUNTERS];
static int epfd;

static void handle_client(int fd) {
    for (int i = 0; i < 16; i++) {
        char buf;
        ssize_t n;
        do { n = read(fd, &buf, 1); } while (n < 0 && errno == EINTR);
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return; /* yield */
        if (n <= 0) goto close_fd; /* EOF or error */

        int idx;
        op_t op = decode(buf, &idx);
        uint64_t resp;
        if (op == OP_INVALID) resp = UINT64_MAX;
        else if (op == OP_READ) resp = counters[idx];
        else                    resp = ++counters[idx];

        ssize_t nw;
        do { nw = write(fd, &resp, sizeof(resp)); } while (nw < 0 && errno == EINTR);
        if (nw != (ssize_t)sizeof(resp)) goto close_fd;
    }
    return; /* yielding: epoll will re-notify if more data remains */

close_fd:
    epoll_ctl(epfd, EPOLL_CTL_DEL, fd, NULL);
    close(fd);
}

int main(void) {
    raise_nofile();
    pin_to_cpu(1);
    /* Block SIGINT so it's delivered via signalfd instead of a handler. */
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, SIGINT);
    sigprocmask(SIG_BLOCK, &mask, NULL);
    int sfd = signalfd(-1, &mask, SFD_NONBLOCK);

    epfd = epoll_create1(0);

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

    struct epoll_event ev;
    ev = (struct epoll_event){ .events = EPOLLIN, .data.fd = sfd };
    epoll_ctl(epfd, EPOLL_CTL_ADD, sfd, &ev);
    ev = (struct epoll_event){ .events = EPOLLIN, .data.fd = lfd };
    epoll_ctl(epfd, EPOLL_CTL_ADD, lfd, &ev);

    struct epoll_event events[MAX_EVENTS];
    for (;;) {
        int nev = epoll_wait(epfd, events, MAX_EVENTS, -1);
        if (nev < 0) { perror("epoll_wait"); break; }
        for (int i = 0; i < nev; i++) {
            int fd = events[i].data.fd;
            if (fd == sfd) goto done; /* SIGINT */
            if (fd == lfd) {
                for (;;) {
                    int cfd = accept4(lfd, NULL, NULL, SOCK_NONBLOCK);
                    if (cfd < 0) {
                        if (errno == EAGAIN || errno == EWOULDBLOCK) break;
                        if (errno == ECONNABORTED) continue;
                        perror("accept4"); break;
                    }
                    struct epoll_event cev = { .events = EPOLLIN, .data.fd = cfd };
                    epoll_ctl(epfd, EPOLL_CTL_ADD, cfd, &cev);
                }
            } else {
                handle_client(fd);
            }
        }
    }
done:
    close(lfd);
    close(sfd);
    close(epfd);

    for (int i = 0; i < NUM_COUNTERS; i++)
        printf("%c: %lu\n", 'a' + i, (unsigned long)counters[i]);
    return 0;
}
