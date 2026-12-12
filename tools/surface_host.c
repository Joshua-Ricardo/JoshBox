/* Host preview of fetch-surface: surface.c with an in-memory NEXUS stand-in.
 * Each presented frame is written to $SURFACE_OUT/frame-NNN.argb (1280x720 ARGB). */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct surface_settings;
struct surface_memory { void *pixels; unsigned pitch; void *palette; unsigned palette_pitch, bytes; };
static unsigned char *frame;
static int frames;

void NxClient_GetDefaultJoinSettings(void *p) { memset(p, 0, 94 * 4); }
int NxClient_Join(const void *p) { (void)p; return 0; }
void NxClient_GetDefaultAllocSettings(void *p) { memset(p, 0, 26 * 4); }
int NxClient_Alloc(const void *a, void *b) { (void)a; memset(b, 0, 99 * 4); return 0; }
void NxClient_Free(void *p) { (void)p; }
void NxClient_Uninit(void) {}
void NEXUS_Platform_GetClientConfiguration(void *p) { memset(p, 0, 154 * 4); }
void *NEXUS_SurfaceClient_Acquire(unsigned id) { (void)id; return (void *)1; }
void NEXUS_SurfaceClient_Release(void *p) { (void)p; }
static int dump(void)
{
    char path[512];
    const char *dir = getenv("SURFACE_OUT");
    snprintf(path, sizeof path, "%s/frame-%03d.argb", dir ? dir : ".", frames++);
    FILE *f = fopen(path, "wb");
    if (!f) return 1;
    fwrite(frame, 1, 1280 * 720 * 4, f);
    fclose(f);
    return 0;
}
int NEXUS_SurfaceClient_SetSurface(void *c, void *s) { (void)c; (void)s; return dump(); }
int NEXUS_SurfaceClient_UpdateSurface(void *c, const void *s) { (void)c; (void)s; return dump(); }
void NEXUS_Surface_GetDefaultCreateSettings(struct surface_settings *s) { (void)s; }
void *NEXUS_Surface_Create(const struct surface_settings *s) { (void)s; frame = calloc(1280 * 720, 4); return frame; }
int NEXUS_Surface_GetMemory(void *s, struct surface_memory *m)
{
    (void)s; m->pixels = frame; m->pitch = 1280 * 4; m->bytes = 1280 * 720 * 4; return 0;
}
int NEXUS_Surface_Lock(void *s, void **p) { (void)s; *p = frame; return 0; }
void NEXUS_Surface_Unlock(void *s) { (void)s; }
int NEXUS_Surface_Flush(void *s) { (void)s; return 0; }
void NEXUS_Surface_Destroy(void *s) { (void)s; }

void surface_main(void);
int main(void) { surface_main(); return 0; }
