/* ARMv7 slot 0 NEXUS client ABI recovered from matching device-local ELF evidence. */
typedef unsigned int u32;
typedef unsigned short u16;
enum { width = 1280, height = 720, argb8888 = 19 };

struct surface_settings {
    u32 format, palette_format;
    u16 width, height;
    unsigned char alignment, managed;
    u32 pitch;
    void *pixels, *palette, *pixel_block;
    u32 pixel_offset;
    void *palette_block;
    u32 palette_offset;
    void *heap;
};

struct surface_memory {
    void *pixels;
    u32 pitch;
    void *palette;
    u32 palette_pitch, bytes;
};

#ifndef SURFACE_HOST  /* tools/surface_host.c builds a 64-bit host preview */
_Static_assert(sizeof(struct surface_settings) == 48, "ARM32 surface layout");
_Static_assert(sizeof(struct surface_memory) == 20, "ARM32 surface memory layout");
#endif

extern void NxClient_GetDefaultJoinSettings(void *);
extern int NxClient_Join(const void *);
extern void NxClient_GetDefaultAllocSettings(void *);
extern int NxClient_Alloc(const void *, void *);
extern void NxClient_Free(void *);
extern void NxClient_Uninit(void);
extern void NEXUS_Platform_GetClientConfiguration(void *);
extern void *NEXUS_SurfaceClient_Acquire(unsigned);
extern void NEXUS_SurfaceClient_Release(void *);
extern int NEXUS_SurfaceClient_SetSurface(void *, void *);
extern int NEXUS_SurfaceClient_UpdateSurface(void *, const void *);
extern void NEXUS_Surface_GetDefaultCreateSettings(struct surface_settings *);
extern void *NEXUS_Surface_Create(const struct surface_settings *);
extern int NEXUS_Surface_GetMemory(void *, struct surface_memory *);
extern int NEXUS_Surface_Lock(void *, void **);
extern void NEXUS_Surface_Unlock(void *);
extern int NEXUS_Surface_Flush(void *);
extern void NEXUS_Surface_Destroy(void *);
extern int read(int, void *, unsigned);
extern int write(int, const void *, unsigned);
extern int open(const char *, int, ...);
extern int close(int);
extern int snprintf(char *, unsigned, const char *, ...);
extern int sscanf(const char *, const char *, ...);
extern void _exit(int);

/* ARMv7-A without the divide extension: the EABI helper (no libgcc in this link). */
unsigned __aeabi_uidiv(unsigned n, unsigned d)
{
    unsigned q = 0, r = 0;
    if (!d) return 0;
    for (int bit = 31; bit >= 0; --bit) {
        r = r << 1 | (n >> bit & 1);
        if (r >= d) { r -= d; q |= 1u << bit; }
    }
    return q;
}

static void message(const char *text)
{
    const char *end = text;
    while (*end) ++end;
    write(1, text, end - text);
}

static int read_line(char *line, unsigned size)
{
    static char input[8192];
    static unsigned offset, available;
    unsigned length = 0;
    for (;;) {
        if (offset == available) {
            int count = read(0, input, sizeof input);
            if (count <= 0) return 0;
            available = count;
            offset = 0;
        }
        char c = input[offset++];
        if (c == '\n') break;
        if (length + 1 >= size) return -1;
        line[length++] = c;
    }
    line[length] = 0;
    return 1;
}

/* Glyph atlas (tools/build_font_atlas.py, JBF1). */
#ifndef ATLAS_PATH
#define ATLAS_PATH "/tmp/jbfont.bin"
#endif
enum { max_fonts = 16, atlas_limit = 1 << 20 };
static unsigned char atlas[atlas_limit];
static unsigned atlas_size;
struct font { int size, ascent, descent, line, count; const unsigned char *table; };
static struct font fonts[max_fonts];
static int font_count;
static const unsigned char *bitmaps;

static unsigned le16(const unsigned char *p) { return p[0] | p[1] << 8; }
static int les16(const unsigned char *p) { return (short)(p[0] | p[1] << 8); }
static unsigned le32(const unsigned char *p) { return p[0] | p[1] << 8 | p[2] << 16 | (unsigned)p[3] << 24; }

static void load_atlas(const char *path)
{
    int fd = open(path, 0);
    if (fd < 0) { message("SURFACE_FONT_MISSING\n"); return; }
    for (;;) {
        int count = read(fd, atlas + atlas_size, atlas_limit - atlas_size);
        if (count <= 0) break;
        atlas_size += count;
    }
    close(fd);
    if (atlas_size < 6 || atlas[0] != 'J' || atlas[1] != 'B' || atlas[2] != 'F' || atlas[3] != '1') {
        message("SURFACE_FONT_INVALID\n");
        atlas_size = 0;
        return;
    }
    unsigned at = 6, n = le16(atlas + 4);
    for (unsigned i = 0; i < n && i < max_fonts; ++i) {
        if (at + 10 > atlas_size) goto invalid;
        struct font *f = &fonts[i];
        f->size = le16(atlas + at);
        f->ascent = les16(atlas + at + 2);
        f->descent = les16(atlas + at + 4);
        f->line = les16(atlas + at + 6);
        f->count = le16(atlas + at + 8);
        f->table = atlas + at + 10;
        at += 10 + 18 * f->count;
        if (at > atlas_size) goto invalid;
        font_count = i + 1;
    }
    bitmaps = atlas + at;
    message("SURFACE_FONT_READY\n");
    return;
invalid:
    message("SURFACE_FONT_INVALID\n");
    font_count = 0;
}

static const unsigned char *glyph(const struct font *f, unsigned code)
{
    int low = 0, high = f->count - 1;
    while (low <= high) {
        int mid = (low + high) / 2;
        unsigned c = le32(f->table + 18 * mid);
        if (c == code) return f->table + 18 * mid;
        if (c < code) low = mid + 1; else high = mid - 1;
    }
    return 0;
}

/* Drawing state: target pixels and the clip rectangle. */
static unsigned char *target;
static unsigned target_pitch;
static int clip_x0, clip_y0, clip_x1 = width, clip_y1 = height;

/* x / 255 for 0 <= x <= 255 * 255, exact (checked for every value), without a division:
 * this ARMv7-A build has no divide instruction and __aeabi_uidiv loops 32 times, which
 * made a full-screen translucent card take about 0.4 s to draw (2026-12-10). */
static unsigned div255(unsigned x) { return (x + 1 + (x >> 8)) >> 8; }

/* Non-premultiplied ARGB "over", scaled by coverage (0-255). Opaque and empty
 * destinations (nearly every pixel) need no division at all. */
static void blend(u32 *dst, u32 color, unsigned coverage)
{
    unsigned sa = div255((color >> 24) * coverage);
    if (!sa) return;
    if (sa == 255) { *dst = color; return; }
    u32 d = *dst;
    unsigned da = d >> 24;
    if (da == 255) {
        unsigned ia = 255 - sa;
        unsigned r = div255(((color >> 16) & 255) * sa + ((d >> 16) & 255) * ia);
        unsigned g = div255(((color >> 8) & 255) * sa + ((d >> 8) & 255) * ia);
        unsigned b = div255((color & 255) * sa + (d & 255) * ia);
        *dst = 0xff000000u | r << 16 | g << 8 | b;
        return;
    }
    if (!da) { *dst = sa << 24 | (color & 0xffffff); return; }
    unsigned wd = div255(da * (255 - sa));
    unsigned oa = sa + wd;
    unsigned r = (((color >> 16) & 255) * sa + ((d >> 16) & 255) * wd) / oa;
    unsigned g = (((color >> 8) & 255) * sa + ((d >> 8) & 255) * wd) / oa;
    unsigned b = ((color & 255) * sa + (d & 255) * wd) / oa;
    *dst = oa << 24 | r << 16 | g << 8 | b;
}

static u32 *pixel_row(int y) { return (u32 *)(target + y * target_pitch); }

static void fill(int x, int y, int w, int h, u32 color, int copy)
{
    int x0 = x < clip_x0 ? clip_x0 : x, y0 = y < clip_y0 ? clip_y0 : y;
    int x1 = x + w > clip_x1 ? clip_x1 : x + w, y1 = y + h > clip_y1 ? clip_y1 : y + h;
    for (int row = y0; row < y1; ++row) {
        u32 *dst = pixel_row(row);
        if (copy || color >> 24 == 255)
            for (int col = x0; col < x1; ++col) dst[col] = color;
        else
            for (int col = x0; col < x1; ++col) blend(dst + col, color, 255);
    }
}

static void gradient(int x, int y, int w, int h, u32 top, u32 bottom)
{
    if (h <= 0) return;
    for (int i = 0; i < h; ++i) {
        u32 c = 0;
        for (int shift = 0; shift < 32; shift += 8) {
            unsigned a = top >> shift & 255, b = bottom >> shift & 255;
            c |= (u32)((a * (h - 1 - i) + b * i) / (h > 1 ? h - 1 : 1)) << shift;
        }
        fill(x, y + i, w, 1, c, 0);
    }
}

static void hgradient(int x, int y, int w, int h, u32 left, u32 right)
{
    int x0 = x < clip_x0 ? clip_x0 : x, y0 = y < clip_y0 ? clip_y0 : y;
    int x1 = x + w > clip_x1 ? clip_x1 : x + w, y1 = y + h > clip_y1 ? clip_y1 : y + h;
    for (int col = x0; col < x1; ++col) {
        int i = col - x;
        u32 c = 0;
        for (int shift = 0; shift < 32; shift += 8) {
            unsigned a = left >> shift & 255, b = right >> shift & 255;
            c |= (u32)((a * (w - 1 - i) + b * i) / (w > 1 ? w - 1 : 1)) << shift;
        }
        for (int row = y0; row < y1; ++row) blend(pixel_row(row) + col, c, 255);
    }
}

/* Coverage of a corner pixel centre for a circle of radius r (4x4 samples). */
static unsigned corner(int dx, int dy, int r)
{
    unsigned inside = 0;
    for (int sy = 0; sy < 4; ++sy)
        for (int sx = 0; sx < 4; ++sx) {
            int px = dx * 8 + sx * 2 + 1, py = dy * 8 + sy * 2 + 1;  /* eighths */
            int cx = r * 8, cy = r * 8;
            int ex = px - cx, ey = py - cy;
            if (ex * ex + ey * ey <= r * r * 64) ++inside;
        }
    return inside * 255 / 16;
}

static void rounded(int x, int y, int w, int h, int r, u32 color)
{
    if (r * 2 > w) r = w / 2;
    if (r * 2 > h) r = h / 2;
    if (r <= 0) { fill(x, y, w, h, color, 0); return; }
    fill(x, y + r, w, h - 2 * r, color, 0);
    fill(x + r, y, w - 2 * r, r, color, 0);
    fill(x + r, y + h - r, w - 2 * r, r, color, 0);
    for (int dy = 0; dy < r; ++dy)
        for (int dx = 0; dx < r; ++dx) {
            unsigned c = corner(dx, dy, r);
            if (!c) continue;
            int pts[4][2] = {{x + dx, y + dy}, {x + w - 1 - dx, y + dy},
                             {x + dx, y + h - 1 - dy}, {x + w - 1 - dx, y + h - 1 - dy}};
            for (int k = 0; k < 4; ++k) {
                int px = pts[k][0], py = pts[k][1];
                if (px >= clip_x0 && px < clip_x1 && py >= clip_y0 && py < clip_y1)
                    blend(pixel_row(py) + px, color, c);
            }
        }
}

static unsigned next_code(const unsigned char **p)
{
    const unsigned char *s = *p;
    unsigned c = *s++;
    if (c >= 0xf0 && (s[0] & 0xc0) == 0x80 && (s[1] & 0xc0) == 0x80 && (s[2] & 0xc0) == 0x80) {
        c = (c & 7) << 18 | (s[0] & 63) << 12 | (s[1] & 63) << 6 | (s[2] & 63); s += 3;
    } else if (c >= 0xe0 && (s[0] & 0xc0) == 0x80 && (s[1] & 0xc0) == 0x80) {
        c = (c & 15) << 12 | (s[0] & 63) << 6 | (s[1] & 63); s += 2;
    } else if (c >= 0xc0 && (s[0] & 0xc0) == 0x80) {
        c = (c & 31) << 6 | (s[0] & 63); s += 1;
    }
    *p = s;
    return c;
}

static void text(int x, int y, unsigned id, u32 color, const char *string)
{
    if (id >= (unsigned)font_count) return;
    const struct font *f = &fonts[id];
    int pen = x * 64, baseline = y + f->ascent;
    const unsigned char *s = (const unsigned char *)string;
    while (*s) {
        const unsigned char *g = glyph(f, next_code(&s));
        if (!g) g = glyph(f, '?');
        if (!g) continue;
        int gx = (pen + 32) / 64 + les16(g + 6), gy = baseline - les16(g + 8);
        int gw = le16(g + 10), gh = le16(g + 12);
        const unsigned char *bits = bitmaps + le32(g + 14);
        if (bits + gw * gh <= atlas + atlas_size)
            for (int row = 0; row < gh; ++row) {
                int py = gy + row;
                if (py < clip_y0 || py >= clip_y1) continue;
                u32 *dst = pixel_row(py);
                for (int col = 0; col < gw; ++col) {
                    int px = gx + col;
                    unsigned c = bits[row * gw + col];
                    if (c && px >= clip_x0 && px < clip_x1) blend(dst + px, color, c);
                }
            }
        pen += le16(g + 4);
    }
}

static int ok_box(int x, int y, int w, int h)
{
    return x > -width && y > -height && x < 2 * width && y < 2 * height &&
           w >= 0 && h >= 0 && w <= 2 * width && h <= 2 * height;
}

/* Commands, one per line:
 *   R x y w h argb          fill (blended unless opaque)
 *   C x y w h argb          copy (no blending: clears to transparent for video)
 *   O x y w h radius argb   rounded rectangle, anti-aliased corners
 *   G x y w h argb argb     vertical gradient
 *   H x y w h argb argb     horizontal gradient
 *   T x y font argb text    UTF-8 text, (x, y) = top of the line box
 *   K x y w h / K           clip rectangle / no clip
 *   P                       present;  Q  quit */
static int render(void *client, void *surface, const struct surface_memory *memory)
{
    static char line[1024];
    int attached = 0, locked = 0, result = 0;
    void *pixels = 0;
    message("SURFACE_READY\n");
    while ((result = read_line(line, sizeof line)) > 0) {
        int x, y, w, h, r, consumed = 0;
        unsigned color, color2, id;
        if (line[0] == 'Q' && !line[1]) break;
        if (!locked) {
            if (NEXUS_Surface_Lock(surface, &pixels)) {
                message("SURFACE_LOCK_FAILED\n");
                return 6;
            }
            locked = 1;
            if (!pixels) {
                result = -1;
                break;
            }
            target = pixels;
            target_pitch = memory->pitch;
        }
        if (line[0] == 'P' && !line[1]) {
            NEXUS_Surface_Unlock(surface);
            locked = 0;
            clip_x0 = clip_y0 = 0; clip_x1 = width; clip_y1 = height;
            if (NEXUS_Surface_Flush(surface) ||
                (attached ? NEXUS_SurfaceClient_UpdateSurface(client, 0)
                          : NEXUS_SurfaceClient_SetSurface(client, surface))) {
                /* The compositor can refuse a frame while video windows change (the
                 * player starting or exiting): report it and attach again next frame. */
                attached = 0;
                message("SURFACE_PRESENT_FAILED\n");
                continue;
            }
            attached = 1;
            message("SURFACE_PRESENTED\n");
            continue;
        }
        switch (line[0]) {
        case 'R': case 'C':
            if (sscanf(line + 1, "%d %d %d %d %x", &x, &y, &w, &h, &color) != 5 || !ok_box(x, y, w, h))
                goto bad;
            fill(x, y, w, h, color, line[0] == 'C');
            break;
        case 'O':
            if (sscanf(line + 1, "%d %d %d %d %d %x", &x, &y, &w, &h, &r, &color) != 6 ||
                !ok_box(x, y, w, h) || r < 0 || r > 360)
                goto bad;
            rounded(x, y, w, h, r, color);
            break;
        case 'G':
            if (sscanf(line + 1, "%d %d %d %d %x %x", &x, &y, &w, &h, &color, &color2) != 6 ||
                !ok_box(x, y, w, h))
                goto bad;
            gradient(x, y, w, h, color, color2);
            break;
        case 'H':
            if (sscanf(line + 1, "%d %d %d %d %x %x", &x, &y, &w, &h, &color, &color2) != 6 ||
                !ok_box(x, y, w, h))
                goto bad;
            hgradient(x, y, w, h, color, color2);
            break;
        case 'T':
            if (sscanf(line + 1, "%d %d %u %x %n", &x, &y, &id, &color, &consumed) != 4 || !consumed ||
                !ok_box(x, y, 0, 0))
                goto bad;
            text(x, y, id, color, line + 1 + consumed);
            break;
        case 'K':
            if (!line[1]) {
                clip_x0 = clip_y0 = 0; clip_x1 = width; clip_y1 = height;
                break;
            }
            if (sscanf(line + 1, "%d %d %d %d", &x, &y, &w, &h) != 4 || !ok_box(x, y, w, h))
                goto bad;
            clip_x0 = x < 0 ? 0 : x; clip_y0 = y < 0 ? 0 : y;
            clip_x1 = x + w > width ? width : x + w; clip_y1 = y + h > height ? height : y + h;
            break;
        default:
            goto bad;
        }
        continue;
    bad:
        message("SURFACE_COMMAND_INVALID\n");
    }
    if (locked) NEXUS_Surface_Unlock(surface);
    return result < 0 ? 8 : 0;
}

void _start(void)
{
    static u32 join[94], request[26], allocation[99], config[154];
    const char name[] = "joshbox-desktop";
    struct surface_settings settings;
    struct surface_memory memory = {0};
    int result = 2;
    void *client = 0, *surface = 0;
    NxClient_GetDefaultJoinSettings(join);
    for (unsigned i = 0; i < sizeof name; ++i) ((char *)join)[i] = name[i];
    if (NxClient_Join(join)) {
        message("SURFACE_JOIN_FAILED\n");
        _exit(result);
    }
    NEXUS_Platform_GetClientConfiguration(config);
    NxClient_GetDefaultAllocSettings(request);
    request[3] = 1;
    if (NxClient_Alloc(request, allocation)) {
        message("SURFACE_ALLOC_FAILED\n");
        NxClient_Uninit();
        _exit(3);
    }
    client = NEXUS_SurfaceClient_Acquire(allocation[0]);
    if (client) {
        NEXUS_Surface_GetDefaultCreateSettings(&settings);
        settings.format = argb8888;
        settings.width = width;
        settings.height = height;
        settings.heap = (void *)config[4];
        surface = NEXUS_Surface_Create(&settings);
    }
    load_atlas(ATLAS_PATH);
    if (!surface) {
        message("SURFACE_CREATE_FAILED\n");
        result = 4;
    } else {
        char diagnostic[100];
        int rc = NEXUS_Surface_GetMemory(surface, &memory);
        snprintf(diagnostic, sizeof diagnostic, "SURFACE_MEMORY rc=%d pitch=%u bytes=%u\n",
                 rc, memory.pitch, memory.bytes);
        message(diagnostic);
        if (rc || memory.pitch < width * 4 || memory.pitch % 4 ||
            memory.pitch > memory.bytes / height) {
            message("SURFACE_LAYOUT_FAILED\n");
            result = 5;
        } else {
            result = render(client, surface, &memory);
        }
    }
    if (client) {
        NEXUS_SurfaceClient_Release(client);
    }
    if (surface) NEXUS_Surface_Destroy(surface);
    NxClient_Free(allocation);
    NxClient_Uninit();
    _exit(result);
}
