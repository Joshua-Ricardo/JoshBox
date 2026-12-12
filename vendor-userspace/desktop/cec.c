/* jb-cec: send one HDMI-CEC command to the TV, then exit.
 *
 *   jb-cec standby [PPPP [D [L [M]]]]  switch the TV off; M: method a|b|p|f (see below)
 *   jb-cec on [PPPP [D [L]]]       <Image View On> (0x04) to the TV, then <Active Source> (0x82)
 *   jb-cec listen [PPPP [D [L]]]   print what arrives for 20 s (sends nothing)
 *   jb-cec query [PPPP [D [L]]]    ask the TV and audio system questions (changes nothing)
 *     L: our logical address in hex (default: D's first, playback 4); ff = claim one
 *     PPPP: our HDMI physical address in hex (1000 = 1.0.0.0, the TV's input 1; default)
 *     D: CEC device type (4 playback, 3 tuner, 1 recording; default 4)
 * 2026-12-10: with ff the core never claimed an address (status 01.10.00.ff), so the
 * address is now set outright.
 *
 * 2026-12-10 probe: the CEC core is ready but has no physical address (ff.ff), so it never
 * claims a logical address (status byte 3 = ff) and every transmit fails (rc 1). Nothing on
 * this box sets it (the stock app would). Settings layout after three 16-byte callback
 * descriptors (left as read): byte 52 disable polling (0), 53 logical address (ff: claim
 * one), 54-55 physical address, 56-59 device type (probe defaults 00 ff ff ff 03). The
 * first try wrote the address one byte early: the status then read 00.ff (2026-12-10).
 *   jb-cec probe     sends nothing: prints the default settings, the settings after Open
 *                    and the status, as hex (2026-12-10: the status never became ready
 *                    and transmits returned 1, so the settings layout is needed)
 *
 * A one-shot NxClient process, so a CEC problem can never take the menus down with it.
 * The boot probe (init.sh, JOSHBOX_CEC, 2026-12-10) found NEXUS_Cec_Open, _GetStatus and
 * _TransmitMessage in the box's libnexus. No SDK headers or DWARF layouts are available for
 * the CEC structures, so this uses the public refsw layout of NEXUS_CecMessage
 * (initiatorAddr, destinationAddr, buffer[16], length: bytes 0, 1, 2..17, 18) and of the
 * first NEXUS_CecStatus fields (ready, physicalAddress[2], logicalAddress: bytes 0, 1-2, 3),
 * inside zeroed buffers far larger than either structure. If the layout differed, the
 * result is a message the TV ignores, never a write outside these buffers.
 * Output: one CEC_* line per step on stdout (native.py logs it).
 */
typedef unsigned int u32;
typedef unsigned char u8;

extern void NxClient_GetDefaultJoinSettings(void *);
extern int NxClient_Join(const void *);
extern void NxClient_Uninit(void);
extern void NEXUS_Cec_GetDefaultSettings(void *);
extern void *NEXUS_Cec_Open(unsigned, const void *);
extern int NEXUS_Cec_GetStatus(void *, void *);
extern void NEXUS_Cec_GetSettings(void *, void *);
extern int NEXUS_Cec_SetSettings(void *, const void *);
extern int NEXUS_Cec_ReceiveMessage(void *, void *);
extern int NEXUS_Cec_TransmitMessage(void *, const void *);
extern void NEXUS_Cec_Close(void *);
extern int write(int, const void *, unsigned);
extern int usleep(unsigned);
extern void _exit(int);

static void say(const char *text)
{
    unsigned n = 0;
    while (text[n]) ++n;
    write(1, text, n);
}

static void say_number(const char *label, int value)
{
    char text[48];
    unsigned n = 0;
    while (label[n] && n < 32) { text[n] = label[n]; ++n; }
    if (value < 0) { text[n++] = '-'; value = -value; }
    /* No libgcc here, so no division: subtract powers of ten. */
    static const int powers[] = {1000000000, 100000000, 10000000, 1000000, 100000, 10000, 1000,
                                 100, 10, 1};
    int started = 0;
    for (unsigned p = 0; p < sizeof powers / sizeof powers[0]; ++p) {
        char digit = '0';
        while (value >= powers[p]) { value -= powers[p]; ++digit; }
        if (digit != '0' || started || powers[p] == 1) { text[n++] = digit; started = 1; }
    }
    text[n++] = '\n';
    write(1, text, n);
}

static void say_hex(const char *label, const u8 *bytes, unsigned count)
{
    static const char digits[] = "0123456789abcdef";
    char text[16 + 3 * 96 + 2];
    unsigned n = 0;
    while (label[n] && n < 15) { text[n] = label[n]; ++n; }
    for (unsigned i = 0; i < count && i < 96; ++i) {
        text[n++] = digits[bytes[i] >> 4];
        text[n++] = digits[bytes[i] & 15];
        text[n++] = (i & 3) == 3 ? ' ' : '.';
    }
    text[n++] = '\n';
    write(1, text, n);
}

static int send(void *cec, u8 from, u8 to, const u8 *data, u8 length)
{
    static u32 message[32];  /* 128 zeroed bytes; NEXUS_CecMessage is about 20 */
    u8 *m = (u8 *)message;
    for (unsigned i = 0; i < sizeof message; ++i) m[i] = 0;
    m[0] = from;
    m[1] = to;
    for (u8 i = 0; i < length && i < 16; ++i) m[2 + i] = data[i];
    /* NEXUS_CecMessage: initiator, destination, buffer[16], then a 32-bit length at
     * offset 20 (aligned). Until 2026-12-11 the length went to byte 18, so every message
     * was sent with length 0: a header-only poll. The TV acknowledged those but had no
     * command to act on. The layout shows in a received message from the TV: initiator 0,
     * destination 4, opcode 0x83, length 1 at offset 20 of the message. */
    message[5] = length;
    return NEXUS_Cec_TransmitMessage(cec, message);
}

static unsigned hex_arg(const char *text, unsigned fallback)
{
    unsigned value = 0, digits = 0;
    for (const char *c = text; *c && digits < 4; ++c, ++digits) {
        unsigned d = *c >= '0' && *c <= '9' ? (unsigned)(*c - '0')
                   : *c >= 'a' && *c <= 'f' ? (unsigned)(*c - 'a' + 10) : 16;
        if (d > 15) return fallback;
        value = value << 4 | d;
    }
    return digits ? value : fallback;
}

/* Print any message the CEC core has received (TVs broadcast some when switched). */
static int listen(void *cec, int tenths)
{
    /* The call fills the buffer even when nothing arrived (the same 24 bytes every time on
     * 2026-12-10), so only changes count as messages. */
    static u32 received[64], last[64];
    int count = 0, first = 1;
    for (int t = 0; t < tenths; ++t) {
        u8 *r = (u8 *)received, *l = (u8 *)last;
        for (unsigned i = 0; i < sizeof received; ++i) r[i] = 0;
        int rc = NEXUS_Cec_ReceiveMessage(cec, received);
        int changed = 0;
        for (unsigned i = 0; i < 40; ++i) changed |= r[i] != l[i];
        if (!rc && (first || changed)) {
            say_hex(first ? "CEC_RECEIVED_FIRST " : "CEC_RECEIVED ", r, 40);
            if (!first) ++count;
            for (unsigned i = 0; i < 40; ++i) l[i] = r[i];
            first = 0;
        }
        usleep(100000);
    }
    say_number("CEC_RECEIVED_COUNT ", count);
    return count;
}

/* One transmit at a time: a second one while the first is in flight returned
 * 0x4e000a (busy) on 2026-12-10, so wait for it (up to 2 s). */
static int send_wait(void *cec, u8 from, u8 to, const u8 *data, u8 length)
{
    int rc = 0;
    for (int tries = 0; tries < 20; ++tries) {
        rc = send(cec, from, to, data, length);
        if (rc != 0x4e000a) break;
        usleep(100000);
    }
    usleep(150000);  /* let it go out before the next one */
    return rc;
}

/* Answer what a TV asks a new device (Sony asks for the name and vendor right after
 * <Report Physical Address>, 2026-12-11) for `tenths` x 0.1 s, printing every message. */
static u8 me_logical = 15, me_type = 4, me_power = 0;
static unsigned me_physical = 0x1000;

static void serve(void *cec, int tenths)
{
    static u32 received[64], last[64];
    u8 *r = (u8 *)received, *l = (u8 *)last;
    for (int t = 0; t < tenths; ++t) {
        for (unsigned i = 0; i < sizeof received; ++i) r[i] = 0;
        int fresh = !NEXUS_Cec_ReceiveMessage(cec, received) && r[0] == 1;
        for (unsigned i = 0, same = 1; fresh && i < 28; ++i) {
            same &= r[i] == l[i];
            if (i == 27 && same) fresh = 0;
        }
        if (!fresh) { usleep(100000); continue; }
        for (unsigned i = 0; i < 28; ++i) l[i] = r[i];
        say_hex("CEC_IN ", r + 4, 2 + (r[24] < 16 ? r[24] : 16));
        u8 from = r[4], to = r[5], op = r[6];
        if (r[24] < 1 || (to != me_logical && to != 15)) continue;
        if (op == 0x46) {
            const u8 name[] = {0x47, 'J', 'o', 's', 'h', 'B', 'o', 'x'};
            say_number("CEC_ANSWER_NAME rc=", send_wait(cec, me_logical, from, name, 8));
        } else if (op == 0x8c) {
            const u8 vendor[] = {0x87, 0x00, 0x10, 0x18};  /* Broadcom's OUI */
            say_number("CEC_ANSWER_VENDOR rc=", send_wait(cec, me_logical, 15, vendor, 4));
        } else if (op == 0x83) {
            const u8 report[] = {0x84, (u8)(me_physical >> 8), (u8)me_physical, me_type};
            say_number("CEC_ANSWER_ADDRESS rc=", send_wait(cec, me_logical, 15, report, 4));
        } else if (op == 0x8f) {
            const u8 power[] = {0x90, me_power};
            say_number("CEC_ANSWER_POWER rc=", send_wait(cec, me_logical, from, power, 2));
        } else if (op == 0x9f) {
            const u8 version[] = {0x9e, 0x05};
            say_number("CEC_ANSWER_VERSION rc=", send_wait(cec, me_logical, from, version, 2));
        }
    }
}

int cec_main(u32 *stack)
{
    int argc = (int)stack[0];
    char **argv = (char **)(stack + 1);
    char mode = argc > 1 ? argv[1][0] : 0;  /* s(tandby) o(n) p(robe) l(isten) */
    if (!(mode == 's' || mode == 'o' || mode == 'p' || mode == 'l' || mode == 'q')) {
        say("CEC_USAGE jb-cec standby|on|listen|query [PPPP [D [L]]] | probe\n");
        _exit(2);
    }
    static u32 join[94], settings[256], status[64];
    const char name[] = "joshbox-cec";
    NxClient_GetDefaultJoinSettings(join);
    for (unsigned i = 0; i < sizeof name; ++i) ((char *)join)[i] = name[i];
    if (NxClient_Join(join)) {
        say("CEC_JOIN_FAILED\n");
        _exit(3);
    }
    NEXUS_Cec_GetDefaultSettings(settings);
    if (mode == 'p') say_hex("CEC_DEFAULTS ", (u8 *)settings, 96);
    void *cec = NEXUS_Cec_Open(0, settings);
    if (!cec) {
        say("CEC_OPEN_FAILED\n");
        NxClient_Uninit();
        _exit(4);
    }
    u8 *s = (u8 *)status;
    if (mode == 'p') {
        static u32 current[256];
        NEXUS_Cec_GetSettings(cec, current);
        say_hex("CEC_SETTINGS ", (u8 *)current, 96);
        say_number("CEC_STATUS_RC ", NEXUS_Cec_GetStatus(cec, status));
        say_hex("CEC_STATUS ", s, 64);
        NEXUS_Cec_Close(cec);
        NxClient_Uninit();
        _exit(0);
    }
    /* Physical address (PPPP hex, default 1000), device type D, logical address L (hex;
     * ff = let the core claim one, which never happened on this box on 2026-12-10, so the
     * default is the device type's first address: playback 4, tuner 3, recorder 1). */
    unsigned physical = argc > 2 ? hex_arg(argv[2], 0x1000) : 0x1000;
    unsigned type = argc > 3 && argv[3][0] >= '0' && argv[3][0] <= '9' ? (unsigned)(argv[3][0] - '0') : 4;
    unsigned logical = argc > 4 ? hex_arg(argv[4], type) : type;
    if (physical > 0xffff) physical = 0x1000;
    if (logical > 15 && logical != 0xff) logical = type;
    {
        static u32 current[256];
        u8 *c = (u8 *)current;
        NEXUS_Cec_GetSettings(cec, current);
        /* Byte 52 disables the core's own logical address search: on 2026-12-10 that
         * search never finished (status 01.10.00.ff with any address given), so a given
         * address is used outright; ff still asks the core to search. */
        /* Bytes 0-3: a field before the three callback descriptors (each 16 bytes ending
         * in the 0xca11bacc magic at 16, 32 and 48), 0 by default. Transmits never
         * completed (the second one always busy, 2026-12-11), as if the core were not
         * enabled: this looks like NEXUS_CecSettings.enabled, so set it. */
        c[0] = 1;
        c[52] = logical != 0xff;
        c[53] = (u8)logical;
        c[54] = (u8)(physical >> 8);
        c[55] = (u8)physical;
        current[14] = type;  /* bytes 56-59 */
        say_number("CEC_SET rc=", NEXUS_Cec_SetSettings(cec, current));
        NEXUS_Cec_GetSettings(cec, current);
        say_hex("CEC_SETTINGS_NOW ", c, 64);
    }
    int ready = 0;
    for (int tries = 0; tries < 30 && !ready; ++tries) {
        if (!NEXUS_Cec_GetStatus(cec, status) && s[0] == 1 && s[3] <= 14) ready = 1;
        else usleep(100000);
    }
    say_hex("CEC_STATUS ", s, 16);
    u8 from = ready ? s[3] : (logical <= 14 ? (u8)logical : 15);
    me_logical = from;
    me_type = (u8)type;
    me_physical = physical;
    me_power = mode == 's' ? 1 : 0;
    say_number("CEC_READY ", ready);
    say_number("CEC_LOGICAL ", from);
    int rc = 0;
    if (ready && mode != 'l') {
        /* Announce ourselves as a joining device does: <Report Physical Address>
         * (broadcast) and <Set OSD Name> "JoshBox" to the TV. */
        const u8 report[] = {0x84, (u8)(physical >> 8), (u8)physical, (u8)type};
        say_number("CEC_REPORT_ADDRESS rc=", send_wait(cec, from, 15, report, 4));
        const u8 name[] = {0x47, 'J', 'o', 's', 'h', 'B', 'o', 'x'};
        say_number("CEC_OSD_NAME rc=", send_wait(cec, from, 0, name, 8));
        serve(cec, 15);  /* the TV asks its questions now */
    }
    if (mode == 'l') {
        listen(cec, 200);  /* 20 s: the owner switches the TV off and on meanwhile */
    } else if (mode == 'q') {
        /* Questions only: nothing here switches or changes anything on the TV. Each is
         * followed by 1.2 s of listening, since a reply may replace the previous one. */
        static const u8 asks[][3] = {
            {0, 0x8f, 'P'},   /* TV: <Give Device Power Status> */
            {0, 0x8c, 'V'},   /* TV: <Give Device Vendor ID> */
            {0, 0x9f, 'C'},   /* TV: <Get CEC Version> */
            {5, 0x83, 'A'},   /* audio system: <Give Physical Address> */
            {5, 0x46, 'N'},   /* audio system: <Give OSD Name> */
            {15, 0x85, 'S'},  /* everyone: <Request Active Source> */
        };
        for (unsigned i = 0; i < sizeof asks / sizeof asks[0]; ++i) {
            char label[] = "CEC_ASK_? rc=";
            label[8] = (char)asks[i][2];
            say_number(label, send_wait(cec, from, asks[i][0], &asks[i][1], 1));
            serve(cec, 12);
        }
    } else if (mode == 'o') {
        const u8 view_on[] = {0x04};
        /* A sleeping TV may miss the first message while its CEC side wakes up (the Sony
         * stayed off after one <Image View On>, 2026-12-11): <Image View On> and <Text View
         * On> (0x0d) three times, a second apart. */
        const u8 text_on[] = {0x0d};
        for (int round = 0; round < 3; ++round) {
            if (round) serve(cec, 8);
            rc = send_wait(cec, from, 0, view_on, 1);
            say_number("CEC_IMAGE_VIEW_ON rc=", rc);
            say_number("CEC_TEXT_VIEW_ON rc=", send_wait(cec, from, 0, text_on, 1));
        }
        const u8 active[] = {0x82, (u8)(physical >> 8), (u8)physical};
        say_number("CEC_ACTIVE_SOURCE rc=", send_wait(cec, from, 15, active, 3));
    } else {
        /* How to ask the TV to switch off (argument 5, 2026-12-11: the Sony ignored a plain
         * <Standby> to it and broadcast, while the Sonos Arc reacted to the broadcast):
         *   a  <Active Source> first (many TVs only obey the active source), then <Standby>
         *   b  <Standby> broadcast only (not used: the Sonos Arc reacts to it and the TV flips
 *      between its speakers and the Arc)
         *   p  the Power key: <User Control Pressed> 0x40, then <User Control Released>
         *   f  the Power Off Function key (0x6c), likewise */
        char method = argc > 5 ? argv[5][0] : 'a';
        const u8 standby[] = {0x36};
        if (method == 'p' || method == 'f') {
            const u8 press[] = {0x44, method == 'p' ? 0x40 : 0x6c}, release[] = {0x45};
            rc = send_wait(cec, from, 0, press, 2);
            say_number("CEC_KEY_PRESS rc=", rc);
            say_number("CEC_KEY_RELEASE rc=", send_wait(cec, from, 0, release, 1));
        } else if (method == 'b') {
            rc = send_wait(cec, from, 15, standby, 1);
            say_number("CEC_STANDBY_ALL rc=", rc);
        } else {
            const u8 active[] = {0x82, (u8)(physical >> 8), (u8)physical};
            say_number("CEC_ACTIVE_SOURCE rc=", send_wait(cec, from, 15, active, 3));
            serve(cec, 5);
            rc = send_wait(cec, from, 0, standby, 1);
            say_number("CEC_STANDBY rc=", rc);
        }
    }
    if (mode != 'l') {
        usleep(300000);  /* let the transmit finish before the handle closes */
        NEXUS_Cec_GetStatus(cec, status);
        say_hex("CEC_STATUS_AFTER ", s, 32);
        serve(cec, 15);  /* answer the TV; a reply from it proves the line works */
    }
    NEXUS_Cec_Close(cec);
    NxClient_Uninit();
    _exit(rc ? 5 : 0);
    return 0;
}

/* No crt files: the kernel leaves argc, argv on the stack. */
__asm__(".text\n.global _start\n.type _start,%function\n_start:\n"
        "  mov r0, sp\n  bl cec_main\n  b .\n");
