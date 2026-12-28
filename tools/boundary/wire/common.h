#ifndef PP_WIRE_H
#define PP_WIRE_H
#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__ || __SIZEOF_POINTER__ != 8
#error "Boundary wire v1 supports little-endian 64-bit targets"
#endif
#define LIMIT 16384
#define DEPTH 32
#define MAXLIST 16
#define PP_NAMES "add_path","add_partial_path","set_rel_pathlist","SS_charge_for_initplans","adjust_paths_for_srfs"
typedef unsigned long long U;
struct row { U v[22]; };
struct frame { U rel; unsigned op,id; };
struct state {
    unsigned used,depth,entered,completed,error,peak;
    struct frame stack[DEPTH];
};
struct pp_header {
    char magic[8];
    unsigned pg, stride, rows, events, peak, flags;
    U layout_id;
};
_Static_assert(sizeof(struct pp_header)==40 && sizeof(struct row)==176, "unsupported wire layout");
#ifndef PP_BPF
#include "wire_meta.h"
void pp_reset(void);
void *pp_enter(const char *,void *,void *);
void pp_leave(void *,void *);
unsigned pp_finish(struct pp_header *,const struct row **);
const struct state *pp_state(void);
const struct row *pp_payload(void);
static inline struct pp_header make_header(const struct state *s){
    return (struct pp_header){"PPBND001",PP_PG_VERSION,sizeof(struct row),
                              s->used,s->completed,s->peak,0,PP_LAYOUT_ID};
}
#endif
#endif
