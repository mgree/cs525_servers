#pragma once
#include <stdint.h>
#include <sched.h>
#include <sys/resource.h>

static inline void raise_nofile(void) {
    struct rlimit rl;
    getrlimit(RLIMIT_NOFILE, &rl);
    rl.rlim_cur = rl.rlim_max;
    setrlimit(RLIMIT_NOFILE, &rl);
}

static inline void pin_to_cpu(int cpu) {
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    sched_setaffinity(0, sizeof(set), &set);
}

#define PORT 9000
#define BACKLOG 128
#define NUM_COUNTERS 26

/*
 * Protocol: one-byte request, eight-byte response (uint64_t, host byte order).
 *   'a'..'z'  -> read counter[c - 'a']
 *   'A'..'Z'  -> increment counter[C - 'A'], respond with new value
 *   anything else -> respond with UINT64_MAX (error)
 */

typedef enum { OP_INVALID, OP_READ, OP_INC } op_t;

/* Decode one request byte.
 * Sets *idx to the counter index (0-25) for OP_READ and OP_INC.
 */
static inline op_t decode(char req, int *idx) {
    if (req >= 'a' && req <= 'z') { *idx = req - 'a'; return OP_READ; }
    if (req >= 'A' && req <= 'Z') { *idx = req - 'A'; return OP_INC;  }
    return OP_INVALID;
}
