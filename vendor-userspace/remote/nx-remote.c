/* Input-only client using the release 36 PhoenixDVR NEXUS ABI layout. */
typedef unsigned int u32;
extern void NxClient_GetDefaultJoinSettings(void *);
extern int NxClient_Join(const void *);
extern void NxClient_Uninit(void);
extern void NxClient_GetDefaultAllocSettings(void *);
extern int NxClient_Alloc(const void *, void *);
extern void NxClient_Free(const void *);
extern void *NEXUS_InputClient_Acquire(unsigned);
extern void NEXUS_InputClient_Release(void *);
extern int NEXUS_InputClient_GetCodes(void *, void *, unsigned, unsigned *);
extern int write(int, const void *, unsigned);
extern int usleep(unsigned);
extern void _exit(int);
struct timestamp { long seconds, nanoseconds; };
extern int clock_gettime(int, struct timestamp *);

static void print(const char *message)
{
    unsigned length = 0;
    while (message[length])
        ++length;
    write(1, message, length);
}

static void hex(u32 value)
{
    static const char alphabet[] = "0123456789abcdef";
    char text[8];
    for (unsigned i = 0; i < sizeof(text); ++i)
        text[i] = alphabet[(value >> (28 - 4 * i)) & 15];
    write(1, text, sizeof(text));
}

void _start(void)
{
    static u32 join[94], request[26], results[99], row[27];
    NxClient_GetDefaultJoinSettings(join);
    const char name[] = "joshbox-remote";
    for (unsigned i = 0; i < sizeof(name); ++i)
        ((char *)join)[i] = name[i];
    if (NxClient_Join(join)) {
        print("REMOTE_JOIN_FAILED\n");
        _exit(2);
    }
    NxClient_GetDefaultAllocSettings(request);
    request[0x10 / 4] = 1;
    if (NxClient_Alloc(request, results)) {
        print("REMOTE_ALLOC_FAILED\n");
        NxClient_Uninit();
        _exit(3);
    }
    void *client = NEXUS_InputClient_Acquire(results[0xc4 / 4]);
    if (!client) {
        print("REMOTE_ACQUIRE_FAILED\n");
        NxClient_Free(results);
        NxClient_Uninit();
        _exit(4);
    }
    print("REMOTE_LISTENER_READY\n");
    /* Poll every 25 ms until the desktop stops this process (SIGTERM) or closes the pipe
     * (SIGPIPE on write). The former ten-minute couch-test limit made the persistent
     * desktop exit and restart, interrupting playback (2026-12-08). */
    for (;;) {
        unsigned count = 0;
        if (NEXUS_InputClient_GetCodes(client, row, 1, &count)) {
            print("REMOTE_READ_FAILED\n");
            break;
        }
        if (count && row[1] == 0) {
            struct timestamp received = {0, 0};
            clock_gettime(7, &received); /* CLOCK_BOOTTIME, vendor 32-bit ABI */
            print("IR ");
            hex(row[3]);
            print(" ");
            hex(((unsigned char *)row)[0x10]);
            print(" ");
            hex(row[5]);
            print(" ");
            hex((u32)received.seconds);
            print(".");
            hex((u32)received.nanoseconds);
            print("\n");
        }
        usleep(25000);
    }
    NEXUS_InputClient_Release(client);
    NxClient_Free(results);
    NxClient_Uninit();
    _exit(0);
}
