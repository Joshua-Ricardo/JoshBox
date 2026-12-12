/* fetch-pat.so: LD_PRELOAD shim for phoenix-player and original Fetch recordings.
 *
 * Stock recordings keep the broadcaster's full PAT (every programme in the
 * multiplex) but only the recorded programme's PMT. phoenix-player follows the
 * first PAT entry, whose PMT is absent, and exits with PLAYER_NO_PROGRAM.
 *
 * With FETCH_PAT_FILE=<path> and FETCH_PMT_PID=<pid>, this shim rewrites the
 * first programme entry of each whole PAT packet in the bytes read() returns
 * from the first open() of exactly that path, so the probe finds the PMT that
 * is present. Nothing is written to any file. Later opens (the NEXUS playback
 * itself) are untouched, and the hardware decoder does not read the PAT.
 */
typedef unsigned int size_t;
typedef int ssize_t;

extern char *getenv(const char *);
extern int strcmp(const char *, const char *);
extern void *dlsym(void *, const char *);
#define RTLD_NEXT ((void *)-1l)

static int probe_fd = -1, finished;
static size_t skip;

/* Patch whole 188-byte packets in buf, the first starting at buf[skip]. Returns the
 * skip for the next buffer. No division: ARMv7-A has none and libgcc is not linked. */
size_t fetch_pat_patch(unsigned char *buf, size_t n, size_t at, unsigned pmt)
{
    for (; at + 188 <= n; at += 188) {
        unsigned char *q = buf + at;
        unsigned pid = ((unsigned)(q[1] & 31) << 8) | q[2], afc = (q[3] >> 4) & 3, p = 4;
        if (q[0] != 0x47 || pid != 0 || !(q[1] & 0x40) || !(afc & 1)) continue;
        if (afc & 2) p += 1u + q[4];
        if (p >= 188) continue;
        p += 1u + q[p];
        if (p + 8 > 188 || q[p] != 0) continue;
        unsigned len = ((unsigned)(q[p + 1] & 15) << 8) | q[p + 2], end = p + 3 + len - 4;
        if (len < 9 || end > 188) continue;
        for (unsigned j = p + 8; j + 4 <= end; j += 4) {
            if (!(q[j] | q[j + 1])) continue;
            q[j + 2] = (unsigned char)(0xe0 | ((pmt >> 8) & 31));
            q[j + 3] = (unsigned char)(pmt & 0xff);
            break;
        }
    }
    return at >= n ? at - n : at + 188 - n;
}

#ifndef FETCH_PAT_TEST
static unsigned wanted(void)
{
    const char *s = getenv("FETCH_PMT_PID");
    unsigned v = 0;
    if (!s || !*s) return 0;
    for (; *s; s++) {
        if (*s < '0' || *s > '9' || v > 0x1fff) return 0;
        v = v * 10 + (unsigned)(*s - '0');
    }
    return v >= 0x10 && v < 0x1fff ? v : 0;
}

int open(const char *path, int flags, int mode)
{
    static int (*real)(const char *, int, int);
    if (!real) real = (int (*)(const char *, int, int))dlsym(RTLD_NEXT, "open");
    int fd = real(path, flags, mode);
    const char *target = getenv("FETCH_PAT_FILE");
    if (fd >= 0 && !finished && probe_fd < 0 && target && path && !strcmp(path, target) && wanted()) {
        probe_fd = fd;
        skip = 0;
    }
    return fd;
}

ssize_t read(int fd, void *buf, size_t n)
{
    static ssize_t (*real)(int, void *, size_t);
    if (!real) real = (ssize_t (*)(int, void *, size_t))dlsym(RTLD_NEXT, "read");
    ssize_t r = real(fd, buf, n);
    if (r > 0 && fd == probe_fd && !finished) {
        skip = fetch_pat_patch((unsigned char *)buf, (size_t)r, skip, wanted());
    }
    return r;
}

int close(int fd)
{
    static int (*real)(int);
    if (!real) real = (int (*)(int))dlsym(RTLD_NEXT, "close");
    if (fd == probe_fd && !finished) { finished = 1; probe_fd = -1; }
    return real(fd);
}
#endif
