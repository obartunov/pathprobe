/* Experimental boundary observer: value projection, no object identity. */
#include "postgres.h"
#include <math.h>
#include "common/shortest_dec.h"
#include "fmgr.h"
#include "lib/stringinfo.h"
#include "miscadmin.h"
#include "nodes/bitmapset.h"
#include "nodes/extensible.h"
#include "nodes/pathnodes.h"
#include "optimizer/pathnode.h"
#include "tcop/tcopprot.h"
#include "utils/builtins.h"
#include "utils/json.h"
#include "utils/memutils.h"
#include "pathprobe.h"

#define BOUNDARY_MAX_EVENTS 10000
#define BOUNDARY_MAX_BYTES (64 * 1024 * 1024)

/* NodeTag values can change even within a development branch. */
static const char *const tag_names[] = {
#include "pathprobe_tags.h"
};

#define REL_KIND(k) [k] = #k
static const char *const kind_names[] = {
    REL_KIND(RELOPT_BASEREL), REL_KIND(RELOPT_JOINREL),
    REL_KIND(RELOPT_OTHER_MEMBER_REL), REL_KIND(RELOPT_OTHER_JOINREL),
    REL_KIND(RELOPT_UPPER_REL), REL_KIND(RELOPT_OTHER_UPPER_REL)
};
#undef REL_KIND

typedef struct BoundaryCapture
{
    MemoryContext context;
    StringInfoData events;
    bool seen[lengthof(tag_names)];
    int entered;
    int completed;
    Size pending_bytes;
} BoundaryCapture;

typedef struct BoundaryRecord
{
    StringInfoData json;
    Size bytes;
} BoundaryRecord;

static BoundaryCapture *active_capture = NULL;

static int
observed_tag(NodeTag tag)
{
    if ((unsigned int) tag < lengthof(tag_names))
        active_capture->seen[tag] = true;
    return (int) tag;
}

static void
append_names(StringInfo out, const char *const *names, const bool *seen, int count)
{
    bool first = true;

    appendStringInfoChar(out, '{');
    for (int i = 0; i < count; ++i)
    {
        if (!names[i] || (seen && !seen[i]))
            continue;
        if (!first)
            appendStringInfoChar(out, ',');
        appendStringInfo(out, "\"%d\":", i);
        escape_json(out, names[i]);
        first = false;
    }
    appendStringInfoChar(out, '}');
}

static void
number(StringInfo out, double x)
{
    char buf[DOUBLE_SHORTEST_DECIMAL_LEN];

    if (!isfinite(x))
        ereport(ERROR, (errmsg("pathprobe boundary: non-finite number")));
    double_to_shortest_decimal_buf(x, buf);
    appendStringInfoString(out, buf);
}

static void
bitmap(StringInfo out, const Bitmapset *set)
{
    int member = -1;
    bool first = true;
    appendStringInfoChar(out, '[');
    while ((member = bms_next_member(set, member)) >= 0)
    {
        if (!first) appendStringInfoChar(out, ',');
        appendStringInfo(out, "%d", member);
        first = false;
    }
    appendStringInfoChar(out, ']');
}

static void
expr(StringInfo out, const Node *node)
{
    if (node == NULL)
        ereport(ERROR, (errmsg("pathprobe boundary: null expression")));
    appendStringInfo(out, "{\"tag\":%d", observed_tag(nodeTag(node)));
    if (IsA(node, Var))
    {
        const Var *v = (const Var *) node;
        appendStringInfo(out, ",\"varno\":%d,\"attno\":%d,\"type\":%u,\"typmod\":%d,\"collation\":%u,\"level\":%u,\"nullingrels\":",
                         (int)v->varno, (int)v->varattno, v->vartype, v->vartypmod,
                         v->varcollid, v->varlevelsup);
        bitmap(out, v->varnullingrels);
    }
    else
        appendStringInfoString(out, ",\"projection\":\"tag_only\"");
    appendStringInfoChar(out, '}');
}

static void
exprs(StringInfo out, List *list)
{
    ListCell *lc;
    bool first = true;
    appendStringInfoChar(out, '[');
    foreach(lc,list)
    {
        if (!first) appendStringInfoChar(out, ',');
        expr(out, lfirst(lc));
        first = false;
    }
    appendStringInfoChar(out, ']');
}

static void
relation(StringInfo out, const RelOptInfo *rel)
{
    if (rel == NULL || !IsA(rel, RelOptInfo))
        ereport(ERROR, (errmsg("pathprobe boundary: invalid relation")));
    appendStringInfo(out, "{\"kind\":%d,\"relids\":", (int)rel->reloptkind);
    bitmap(out, rel->relids);
    appendStringInfoChar(out, '}');
}

static const char *
truth(bool x)
{
    return x ? "true" : "false";
}

static void
pathkeys(StringInfo out, List *list)
{
    ListCell *lc;
    bool first = true;
    appendStringInfoChar(out, '[');
    foreach(lc,list)
    {
        const PathKey *pk = lfirst_node(PathKey,lc);
        const EquivalenceClass *ec = pk->pk_eclass;
        ListCell *mc;
        bool first_member = true;
        if (!first) appendStringInfoChar(out, ',');
        appendStringInfo(out, "{\"opfamily\":%u,\"cmptype\":%d,\"nulls_first\":%s,\"ec\":{\"relids\":",
                         pk->pk_opfamily, (int)pk->pk_cmptype, truth(pk->pk_nulls_first));
        bitmap(out, ec->ec_relids);
        appendStringInfo(out, ",\"sortref\":%u,\"collation\":%u,\"members\":[", ec->ec_sortref, ec->ec_collation);
        foreach(mc, ec->ec_members)
        {
            const EquivalenceMember *em = lfirst_node(EquivalenceMember,mc);
            if (!first_member) appendStringInfoChar(out, ',');
            expr(out, (Node *)em->em_expr);
            first_member = false;
        }
        appendStringInfoString(out, "]}}");
        first = false;
    }
    appendStringInfoChar(out, ']');
}

static void
path(StringInfo out, const Path *p)
{
    const PathTarget *t = p->pathtarget;
    const ParamPathInfo *pi = p->param_info;
    if (t == NULL || !IsA(t, PathTarget))
        ereport(ERROR, (errmsg("pathprobe boundary: invalid target")));
    appendStringInfo(out, "{\"tag\":%d,\"pathtype\":%d,\"parent\":", observed_tag(nodeTag(p)), observed_tag(p->pathtype));
    relation(out,p->parent);
    appendStringInfoString(out, ",\"rows\":"); number(out,p->rows);
    appendStringInfo(out, ",\"disabled_nodes\":%d,\"startup\":",p->disabled_nodes); number(out,p->startup_cost);
    appendStringInfoString(out, ",\"total\":"); number(out,p->total_cost);
    appendStringInfo(out, ",\"parallel_aware\":%s,\"parallel_safe\":%s,\"parallel_workers\":%d,\"required_outer\":",
                     truth(p->parallel_aware),truth(p->parallel_safe),p->parallel_workers);
    bitmap(out, pi ? pi->ppi_req_outer : NULL);
    appendStringInfoString(out, ",\"param_rows\":");
    if (pi) number(out,pi->ppi_rows); else appendStringInfoString(out,"null");
    appendStringInfoString(out, ",\"pathkeys\":"); pathkeys(out,p->pathkeys);
    appendStringInfo(out, ",\"target\":{\"width\":%d,\"startup\":",t->width); number(out,t->cost.startup);
    appendStringInfoString(out, ",\"per_tuple\":"); number(out,t->cost.per_tuple);
    appendStringInfoString(out, ",\"exprs\":"); exprs(out,t->exprs); appendStringInfoChar(out,'}');
    if (IsA(p,IndexPath))
    {
        const IndexPath *ip = (const IndexPath *)p;
        appendStringInfo(out, ",\"index\":{\"oid\":%u,\"scandir\":%d}",ip->indexinfo->indexoid,(int)ip->indexscandir);
    }
    if (IsA(p,CustomPath))
    {
        const CustomPath *cp = (const CustomPath *)p;
        if (!cp->methods || !cp->methods->CustomName)
            ereport(ERROR, (errmsg("pathprobe boundary: invalid CustomPath methods")));
        appendStringInfoString(out, ",\"custom\":{\"name\":"); escape_json(out,cp->methods->CustomName);
        appendStringInfo(out, ",\"flags\":%u}",cp->flags);
    }
    appendStringInfoChar(out, '}');
}

static void
paths(StringInfo out, List *list)
{
    ListCell *lc;
    bool first = true;
    appendStringInfoChar(out, '[');
    foreach(lc,list)
    {
        if (!first) appendStringInfoChar(out, ',');
        path(out,lfirst(lc));
        first = false;
        if (out->len > BOUNDARY_MAX_BYTES)
            ereport(ERROR, (errmsg("pathprobe boundary: snapshot too large")));
    }
    appendStringInfoChar(out, ']');
}

static void
snapshot(StringInfo out, RelOptInfo *rel)
{
    appendStringInfoString(out, "{\"context\":"); relation(out,rel);
    appendStringInfoString(out, ",\"regular\":"); paths(out,rel->pathlist);
    appendStringInfoString(out, ",\"partial\":"); paths(out,rel->partial_pathlist);
    appendStringInfoChar(out,'}');
}

static void
check_size(BoundaryCapture *c, Size extra)
{
    if ((Size)c->events.len + c->pending_bytes + extra > BOUNDARY_MAX_BYTES)
        ereport(ERROR, (errcode(ERRCODE_PROGRAM_LIMIT_EXCEEDED), errmsg("pathprobe boundary: trace byte limit exceeded")));
}

static void *
boundary_enter(const char *operation, RelOptInfo *rel, Path *candidate)
{
    BoundaryCapture *c = active_capture;
    MemoryContext old;
    BoundaryRecord *volatile rec = NULL;
    if (!c) return NULL;
    if (c->entered >= BOUNDARY_MAX_EVENTS)
        ereport(ERROR, (errcode(ERRCODE_PROGRAM_LIMIT_EXCEEDED), errmsg("pathprobe boundary: trace event limit exceeded")));
    old = MemoryContextSwitchTo(c->context);
    PG_TRY();
    {
        rec = palloc0(sizeof(BoundaryRecord));
        initStringInfo(&rec->json);
        appendStringInfo(&rec->json,"{\"id\":%d,\"operation\":",++c->entered);
        escape_json(&rec->json,operation);
        appendStringInfoString(&rec->json,",\"before\":"); snapshot(&rec->json,rel);
        if (candidate)
        {
            appendStringInfoString(&rec->json,",\"candidate\":"); path(&rec->json,candidate);
        }
        rec->bytes = rec->json.len;
        check_size(c,rec->bytes);
        c->pending_bytes += rec->bytes;
    }
    PG_FINALLY();
    {
        MemoryContextSwitchTo(old);
    }
    PG_END_TRY();
    return rec;
}

static void
boundary_leave(void *token, RelOptInfo *rel)
{
    BoundaryCapture *c = active_capture;
    BoundaryRecord *rec = token;
    MemoryContext old = MemoryContextSwitchTo(c->context);
    PG_TRY();
    {
        appendStringInfoString(&rec->json,",\"after\":"); snapshot(&rec->json,rel);
        appendStringInfoChar(&rec->json,'}');
        c->pending_bytes -= rec->bytes;
        check_size(c,(Size)rec->json.len+1);
        if (c->completed) appendStringInfoChar(&c->events,',');
        appendBinaryStringInfo(&c->events,rec->json.data,rec->json.len);
        c->completed++;
        pfree(rec->json.data); pfree(rec);
    }
    PG_FINALLY();
    {
        MemoryContextSwitchTo(old);
    }
    PG_END_TRY();
}

static const PathprobeBoundaryHooks observer = {boundary_enter,boundary_leave};

/* Plan-only, superuser-only diagnostic. No V1 events or object registry. */
PG_FUNCTION_INFO_V1(pathprobe_boundary_json);
Datum
pathprobe_boundary_json(PG_FUNCTION_ARGS)
{
    char *sql;
    bool capture = PG_GETARG_BOOL(1);
    MemoryContext caller = CurrentMemoryContext;
    MemoryContext mcxt;
    BoundaryCapture *c;
    text *volatile result = NULL;
    List *raw;
    List *queries;

    if (!superuser())
        ereport(ERROR, (errcode(ERRCODE_INSUFFICIENT_PRIVILEGE), errmsg("pathprobe boundary: superuser required")));
    sql = text_to_cstring(PG_GETARG_TEXT_PP(0));
    if (active_capture || pathprobe_boundary_hooks)
        ereport(ERROR, (errmsg("pathprobe boundary: nested capture or existing observer")));
    if (strlen(sql) > (size_t) pathprobe_max_query_length)
        ereport(ERROR, (errcode(ERRCODE_PROGRAM_LIMIT_EXCEEDED), errmsg("pathprobe boundary: query too long")));
    raw = pg_parse_query(sql);
    if (list_length(raw) != 1 || !IsA(linitial_node(RawStmt,raw)->stmt, SelectStmt))
        ereport(ERROR, (errmsg("pathprobe boundary: exactly one SELECT required")));
    queries = pg_analyze_and_rewrite_fixedparams(linitial_node(RawStmt,raw),sql,NULL,0,NULL);
    if (list_length(queries) != 1 || linitial_node(Query,queries)->commandType != CMD_SELECT || linitial_node(Query,queries)->utilityStmt || linitial_node(Query,queries)->hasModifyingCTE)
        ereport(ERROR, (errmsg("pathprobe boundary: exactly one rewritten SELECT required")));
    mcxt = AllocSetContextCreate(caller,"PathProbeBoundary",ALLOCSET_DEFAULT_SIZES);
    c = MemoryContextAllocZero(mcxt,sizeof(BoundaryCapture));
    c->context = mcxt;
    PG_TRY();
    {
        List *plans;
        StringInfoData out;
        char *plan;
        MemoryContextSwitchTo(mcxt);
        initStringInfo(&c->events);
        MemoryContextSwitchTo(caller);
        active_capture = c;
        if (capture) pathprobe_boundary_hooks = &observer;
        plans = pg_plan_queries(queries,sql,CURSOR_OPT_PARALLEL_OK,NULL);
        pathprobe_boundary_hooks = NULL;
        active_capture = NULL;
        if (c->entered != c->completed || c->pending_bytes)
            ereport(ERROR, (errmsg("pathprobe boundary: incomplete capture")));
        /* Full planned statement(s), independent of the snapshots, for control comparison. */
        MemoryContextSwitchTo(mcxt);
        plan = nodeToString(plans);
        initStringInfo(&out);
        appendStringInfoString(&out,"{\"schema\":\"pathprobe.boundary.raw/0.1\",\"projection\":\"Boundary-001\",\"plan\":");
        escape_json(&out,plan);
        appendStringInfo(&out,",\"pg_version_num\":%d,\"node_tags\":",PG_VERSION_NUM);
        append_names(&out, tag_names, c->seen, lengthof(tag_names));
        appendStringInfoString(&out,",\"rel_kinds\":");
        append_names(&out, kind_names, NULL, lengthof(kind_names));
        appendStringInfoString(&out,",\"events\":[");
        appendBinaryStringInfo(&out,c->events.data,c->events.len);
        appendStringInfoString(&out,"]}");
        MemoryContextSwitchTo(caller);
        result = cstring_to_text_with_len(out.data,out.len);
    }
    PG_FINALLY();
    {
        pathprobe_boundary_hooks = NULL;
        active_capture = NULL;
        MemoryContextSwitchTo(caller);
        MemoryContextDelete(mcxt);
    }
    PG_END_TRY();
    PG_RETURN_TEXT_P(result);
}
