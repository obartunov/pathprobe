#include <linux/bpf.h>
#include <asm/ptrace.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#define PP_BPF 1
#include "common.h"
#include "layout.h"
struct {
    __uint(type,BPF_MAP_TYPE_ARRAY);
    __uint(max_entries,LIMIT);
    __type(key,unsigned);
    __type(value,struct row);
} rows SEC(".maps");
// One fresh object per isolated backend connection. No shared PID scope.
struct state st;
__noinline U rd(U p,U off,U size){
    U a=0;
    if(size<1 || size>8 || !p || bpf_probe_read_user(&a,size,(void *)(p+off))) st.error=1;
    return a;
}
static __always_inline struct row *reserve(unsigned type){
    unsigned k=st.used++;
    struct row *r=bpf_map_lookup_elem(&rows,&k);
    if(!r) st.error=2;
    else { __builtin_memset(r,0,sizeof(*r)); r->v[0]=type; }
    return r;
}
#define PP_FUNC __noinline
#include "projection.h"
SEC("uprobe") int edge(struct pt_regs *ctx){
    if(st.error) return 0;
    unsigned c=bpf_get_attach_cookie(ctx),op=c&7,d=st.depth;
    if(op<1||op>5){st.error=7;return 0;}
    if(c&8){
        if(!d || d>DEPTH){ st.error=8;return 0; }
        struct frame f=st.stack[d-1];
        if(f.op!=op){st.error=9;return 0;}
        st.depth=d-1;
        snapshot(f.rel,op,f.id,1,0);
        st.completed++;
    }else{
        if(d>=DEPTH){st.error=10;return 0;}
        volatile U a1=PT_REGS_PARM1(ctx),a2=PT_REGS_PARM2(ctx);
        U rel=op<=2?a1:a2;
        unsigned id=++st.entered;
        st.stack[d]=(struct frame){rel,op,id};
        st.depth=d+1;
        if(st.peak<d+1) st.peak=d+1;
        snapshot(rel,op,id,0,PT_REGS_PARM2(ctx));
    }
    return 0;
}
char LICENSE[] SEC("license")="GPL";

/* Same attach sites, two counters only. Separate from the full observer. */
SEC("uprobe") int count_edge(struct pt_regs *ctx){
    if (bpf_get_attach_cookie(ctx)&8) st.completed++;
    else st.entered++;
    return 0;
}
