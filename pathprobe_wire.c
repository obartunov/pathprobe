/* Compile separately from the PG headers to keep generated field macros local. */
#include <string.h>
#include "tools/boundary/wire/common.h"
#include "tools/boundary/wire/layout.h"
static struct state st;
static struct row storage[LIMIT];

static inline U rd(U p,U off,U size){
    U a=0;
    if(!p || size<1 || size>8) st.error=1;
    else memcpy(&a,(const void *)(p+off),size);
    return a;
}
static inline struct row *reserve(unsigned type){
    struct row *r;
    if(st.used>=LIMIT){st.error=2;return NULL;}
    r=&storage[st.used++];
    memset(r,0,sizeof(*r));
    r->v[0]=type;
    return r;
}
#define PP_FUNC static
#include "tools/boundary/wire/projection.h"

void pp_reset(void){memset(&st,0,sizeof(st));}
void *pp_enter(const char *op,void *rel,void *candidate){
    static const char *names[]={PP_NAMES};
    unsigned k,d=st.depth,id;
    struct frame *f;
    if(st.error)return NULL;
    if(d>=DEPTH){st.error=10;return NULL;}
    for(k=0;k<sizeof(names)/sizeof(*names);k++)if(!strcmp(names[k],op))break;
    if(k==sizeof(names)/sizeof(*names)){st.error=7;return NULL;}
    id=++st.entered;
    f=&st.stack[d];
    *f=(struct frame){(U)rel,k+1,id};
    if(++st.depth>st.peak)st.peak=st.depth;
    snapshot((U)rel,k+1,id,0,(U)candidate);
    return f;
}
void pp_leave(void *token,void *rel){
    struct frame *f;
    if(st.error)return;
    if(!st.depth){st.error=8;return;}
    f=&st.stack[--st.depth];
    if(token!=f || f->rel!=(U)rel){st.error=9;return;}
    snapshot(f->rel,f->op,f->id,1,0);
    st.completed++;
}
unsigned pp_finish(struct pp_header *header,const struct row **payload){
    if(st.error)return st.error;
    if(st.entered!=st.completed||st.depth||!st.entered)return 11;
    *header=make_header(&st);
    *payload=storage;
    return 0;
}

const struct state *
pp_state(void)
{
    return &st;
}

const struct row *
pp_payload(void)
{
    return storage;
}
