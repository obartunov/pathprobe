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
#include "funcapi.h"
#include "access/htup_details.h"
#include "tools/boundary/wire/common.h"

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
    struct BoundaryRecord *top;
    bool legacy;
    bool strict_binary;
} BoundaryCapture;

typedef struct BoundaryRecord
{
    StringInfoData json;
    Size bytes;
    struct BoundaryRecord *parent;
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

/*
 * The reader only consumes rows just produced by this backend. Never accept
 * client bytea here. A saved file is read by the offline, validating decoder.
 */
typedef struct
{
    const struct row *next;
    const struct row *end;
} Reader;

static const U *
take(Reader *r, int type)
{
    if (r->next >= r->end || r->next->v[0] != type)
        elog(ERROR, "pathprobe boundary: corrupt internal row sequence");
    return (r->next++)->v;
}

static void
packed_number(StringInfo out, U bits)
{
    double x;

    memcpy(&x, &bits, sizeof(x));
    number(out, x);
}

static void
packed_set(StringInfo out, U bits)
{
    bool first = true;

    appendStringInfoChar(out, '[');
    for (int i = 0; bits; ++i, bits >>= 1)
        if (bits & 1)
        {
            appendStringInfo(out, "%s%d", first ? "" : ",", i);
            first = false;
        }
    appendStringInfoChar(out, ']');
}

static void
packed_relation(StringInfo out, U kind, U set)
{
    appendStringInfo(out, "{\"kind\":%d,\"relids\":", (int) kind);
    packed_set(out, set);
    appendStringInfoChar(out, '}');
}

static void
packed_exprs(StringInfo out, Reader *r, unsigned n)
{
    appendStringInfoChar(out, '[');
    for (unsigned i = 0; i < n; ++i)
    {
        const U *a = take(r, 4);

        if (i) appendStringInfoChar(out, ',');
        appendStringInfo(out, "{\"tag\":%d", observed_tag(a[1]));
        if (a[1] == T_Var)
        {
            appendStringInfo(out, ",\"varno\":%d,\"attno\":%d,\"type\":%u,\"typmod\":%d,\"collation\":%u,\"level\":%u,\"nullingrels\":",
                             (int) a[2], (int16) a[3], (unsigned) a[4], (int) a[5],
                             (unsigned) a[6], (unsigned) a[7]);
            packed_set(out, a[8]);
        }
        else
            appendStringInfoString(out, ",\"projection\":\"tag_only\"");
        appendStringInfoChar(out, '}');
    }
    appendStringInfoChar(out, ']');
}

static void
packed_path(StringInfo out, Reader *r)
{
    const U *a = take(r, 2);

    appendStringInfo(out, "{\"tag\":%d,\"pathtype\":%d,\"parent\":",
                     observed_tag(a[1]), observed_tag(a[2]));
    packed_relation(out, a[3], a[4]);
    appendStringInfoString(out, ",\"rows\":"); packed_number(out, a[5]);
    appendStringInfo(out, ",\"disabled_nodes\":%d,\"startup\":", (int) a[6]);
    packed_number(out, a[7]);
    appendStringInfoString(out, ",\"total\":"); packed_number(out, a[8]);
    appendStringInfo(out, ",\"parallel_aware\":%s,\"parallel_safe\":%s,\"parallel_workers\":%d,\"required_outer\":",
                     truth(a[9]), truth(a[10]), (int) a[11]);
    packed_set(out, a[12]);
    appendStringInfoString(out, ",\"param_rows\":");
    if (a[13]) packed_number(out, a[14]);
    else appendStringInfoString(out, "null");
    appendStringInfoString(out, ",\"pathkeys\":[");
    for (unsigned i = 0; i < a[15]; ++i)
    {
        const U *k = take(r, 3);

        if (i) appendStringInfoChar(out, ',');
        appendStringInfo(out, "{\"opfamily\":%u,\"cmptype\":%d,\"nulls_first\":%s,\"ec\":{\"relids\":",
                         (unsigned) k[1], (int) k[2], truth(k[3]));
        packed_set(out, k[4]);
        appendStringInfo(out, ",\"sortref\":%u,\"collation\":%u,\"members\":",
                         (unsigned) k[5], (unsigned) k[6]);
        packed_exprs(out, r, k[7]);
        appendStringInfoString(out, "}}");
    }
    appendStringInfo(out, "],\"target\":{\"width\":%d,\"startup\":", (int) a[16]);
    packed_number(out, a[17]);
    appendStringInfoString(out, ",\"per_tuple\":"); packed_number(out, a[18]);
    appendStringInfoString(out, ",\"exprs\":"); packed_exprs(out, r, a[19]);
    appendStringInfoChar(out, '}');
    if (a[1] == T_IndexPath)
        appendStringInfo(out, ",\"index\":{\"oid\":%u,\"scandir\":%d}",
                         (unsigned) a[20], (int) a[21]);
    appendStringInfoChar(out, '}');
}

static void
packed_snapshot(StringInfo out, Reader *r, const U *a)
{
    appendStringInfoString(out, "{\"context\":");
    packed_relation(out, a[4], a[5]);
    for (unsigned k = 0; k < 2; ++k)
    {
        appendStringInfoString(out, k ? ",\"partial\":[" : ",\"regular\":[");
        for (unsigned i = 0; i < a[6+k]; ++i)
        {
            if (i) appendStringInfoChar(out, ',');
            packed_path(out, r);
        }
        appendStringInfoChar(out, ']');
    }
    appendStringInfoChar(out, '}');
}

/* A stack also allows switching to the old, wider projection on a single
 * unsupported boundary without re-planning or revisiting freed candidates. */
static void
push_json(BoundaryCapture *c, const char *op, RelOptInfo *rel, Path *candidate,
          Reader *r, const U *a)
{
    BoundaryRecord *rec;
    StringInfo out;

    if (c->entered >= BOUNDARY_MAX_EVENTS)
        ereport(ERROR, (errcode(ERRCODE_PROGRAM_LIMIT_EXCEEDED), errmsg("pathprobe boundary: trace event limit exceeded")));
    rec = palloc0(sizeof(*rec));
    rec->parent = c->top;
    c->top = rec;
    out = &rec->json;
    initStringInfo(out);
    appendStringInfo(out, "{\"id\":%d,\"operation\":", ++c->entered);
    escape_json(out, op);
    appendStringInfoString(out, ",\"before\":");
    if (r)
    {
        Reader candidate_reader = *r;
        StringInfoData saved;
        bool has_candidate = a[1] <= 2;

        if (a[2] != c->entered) elog(ERROR, "pathprobe boundary: bad entry id");
        if (has_candidate)
        {
            initStringInfo(&saved);
            packed_path(&saved, &candidate_reader);
            *r = candidate_reader;
        }
        packed_snapshot(out, r, a);
        if (has_candidate)
        {
            appendStringInfo(out, ",\"candidate\":%s", saved.data);
            pfree(saved.data);
        }
    }
    else
    {
        snapshot(out, rel);
        if (candidate)
        {
            appendStringInfoString(out, ",\"candidate\":");
            path(out, candidate);
        }
    }
    rec->bytes = out->len;
    check_size(c, rec->bytes);
    c->pending_bytes += rec->bytes;
}

static void
pop_json(BoundaryCapture *c, RelOptInfo *rel, Reader *r, const U *a)
{
    BoundaryRecord *rec = c->top;

    if (!rec) elog(ERROR, "pathprobe boundary: missing entry");
    c->top = rec->parent;
    appendStringInfoString(&rec->json, ",\"after\":");
    if (r) packed_snapshot(&rec->json, r, a);
    else snapshot(&rec->json, rel);
    appendStringInfoChar(&rec->json, '}');
    c->pending_bytes -= rec->bytes;
    check_size(c, (Size) rec->json.len + 1);
    if (c->completed++) appendStringInfoChar(&c->events, ',');
    appendBinaryStringInfo(&c->events, rec->json.data, rec->json.len);
    pfree(rec->json.data);
    pfree(rec);
}

static void
render_prefix(BoundaryCapture *c, unsigned used)
{
    static const char *ops[] = {PP_NAMES};
    Reader reader = {pp_payload(), pp_payload() + used};

    while (reader.next < reader.end)
    {
        const U *a = take(&reader, 1);

        if (a[1] == 0 || a[1] > lengthof(ops))
            elog(ERROR, "pathprobe boundary: unknown operation");
        if (a[3]) pop_json(c, NULL, &reader, a);
        else push_json(c, ops[a[1]-1], NULL, NULL, &reader, a);
    }
}

static void
use_legacy(BoundaryCapture *c, unsigned used)
{
    unsigned error = pp_state()->error;

    if (c->strict_binary || !(error == 2 || error == 3 || error == 4 ||
                              error == 5 || error == 7 || error == 10))
        ereport(ERROR, (errcode(ERRCODE_PROGRAM_LIMIT_EXCEEDED),
                        errmsg("pathprobe boundary: binary capture failed (code %u)", error),
                        errhint("Use pathprobe_boundary_json(query, true) for the wider legacy projection.")));
    render_prefix(c, used);
    c->legacy = true;
}

static void *
boundary_enter(const char *operation, RelOptInfo *rel, Path *candidate)
{
    BoundaryCapture *c = active_capture;
    unsigned used = pp_state()->used;
    MemoryContext old;

    if (!c->legacy)
    {
        void *token = pp_enter(operation, rel, candidate);

        if (!pp_state()->error) return token;
    }
    old = MemoryContextSwitchTo(c->context);
    if (!c->legacy) use_legacy(c, used);
    push_json(c, operation, rel, candidate, NULL, NULL);
    MemoryContextSwitchTo(old);
    return c;
}

static void
boundary_leave(void *token, RelOptInfo *rel)
{
    BoundaryCapture *c = active_capture;
    unsigned used = pp_state()->used;
    MemoryContext old;

    if (!c->legacy)
    {
        pp_leave(token, rel);
        if (!pp_state()->error) return;
    }
    old = MemoryContextSwitchTo(c->context);
    if (!c->legacy) use_legacy(c, used);
    pop_json(c, rel, NULL, NULL);
    MemoryContextSwitchTo(old);
}

static const PathprobeBoundaryHooks observer = {boundary_enter,boundary_leave};

/* V2 only. The released V1 SQL API and extension version stay unchanged. */
static void
collect(text *input, bool capture, bytea **binary, text **json)
{
    char *sql;
    MemoryContext caller = CurrentMemoryContext;
    MemoryContext mcxt;
    BoundaryCapture *c;
    List *raw;
    List *queries;

    if (!superuser())
        ereport(ERROR, (errcode(ERRCODE_INSUFFICIENT_PRIVILEGE), errmsg("pathprobe boundary: superuser required")));
    if (active_capture || pathprobe_boundary_hooks)
        ereport(ERROR, (errmsg("pathprobe boundary: nested capture or existing observer")));
    if (VARSIZE_ANY_EXHDR(input) > (Size) pathprobe_max_query_length)
        ereport(ERROR, (errcode(ERRCODE_PROGRAM_LIMIT_EXCEEDED), errmsg("pathprobe boundary: query too long")));
    sql = text_to_cstring(input);
    raw = pg_parse_query(sql);
    if (list_length(raw) != 1 || !IsA(linitial_node(RawStmt,raw)->stmt, SelectStmt))
        ereport(ERROR, (errmsg("pathprobe boundary: exactly one SELECT required")));
    queries = pg_analyze_and_rewrite_fixedparams(linitial_node(RawStmt,raw),sql,NULL,0,NULL);
    if (list_length(queries) != 1 || linitial_node(Query,queries)->commandType != CMD_SELECT || linitial_node(Query,queries)->utilityStmt || linitial_node(Query,queries)->hasModifyingCTE)
        ereport(ERROR, (errmsg("pathprobe boundary: exactly one rewritten SELECT required")));
    mcxt = AllocSetContextCreate(caller,"PathProbeBoundary",ALLOCSET_DEFAULT_SIZES);
    c = MemoryContextAllocZero(mcxt,sizeof(BoundaryCapture));
    c->context = mcxt;
    c->strict_binary = binary != NULL;
    pp_reset();
    PG_TRY();
    {
        List *plans;

        MemoryContextSwitchTo(mcxt);
        if (json) initStringInfo(&c->events);
        MemoryContextSwitchTo(caller);
        active_capture = c;
        if (capture) pathprobe_boundary_hooks = &observer;
        plans = pg_plan_queries(queries,sql,CURSOR_OPT_PARALLEL_OK,NULL);
        pathprobe_boundary_hooks = NULL;
        if (!c->legacy && capture && (binary || pp_state()->entered))
        {
            struct pp_header head;
            const struct row *rows;
            unsigned err = pp_finish(&head, &rows);

            if (err)
                elog(ERROR, "pathprobe boundary: incomplete binary capture (code %u)", err);
            if (binary)
            {
                Size len = sizeof(head) + head.rows * sizeof(*rows);

                *binary = palloc(VARHDRSZ + len);
                SET_VARSIZE(*binary, VARHDRSZ + len);
                memcpy(VARDATA(*binary), &head, sizeof(head));
                memcpy(VARDATA(*binary) + sizeof(head), rows, len - sizeof(head));
            }
            if (json)
            {
                MemoryContextSwitchTo(mcxt);
                render_prefix(c, head.rows);
            }
        }
        if (json)
        {
            StringInfoData out;

            if (c->entered != c->completed || c->pending_bytes || c->top)
                elog(ERROR, "pathprobe boundary: incomplete capture");
            MemoryContextSwitchTo(mcxt);
            initStringInfo(&out);
            appendStringInfoString(&out,"{\"schema\":\"pathprobe.boundary.raw/0.1\",\"projection\":\"Boundary-001\",\"plan\":");
            escape_json(&out,nodeToString(plans));
            appendStringInfo(&out,",\"pg_version_num\":%d,\"node_tags\":",PG_VERSION_NUM);
            append_names(&out, tag_names, c->seen, lengthof(tag_names));
            appendStringInfoString(&out,",\"rel_kinds\":");
            append_names(&out, kind_names, NULL, lengthof(kind_names));
            appendStringInfoString(&out,",\"events\":[");
            appendBinaryStringInfo(&out,c->events.data,c->events.len);
            appendStringInfoString(&out,"]}");
            MemoryContextSwitchTo(caller);
            *json = cstring_to_text_with_len(out.data,out.len);
        }
    }
    PG_FINALLY();
    {
        pathprobe_boundary_hooks = NULL;
        active_capture = NULL;
        pp_reset();
        MemoryContextSwitchTo(caller);
        MemoryContextDelete(mcxt);
    }
    PG_END_TRY();
}

PG_FUNCTION_INFO_V1(pathprobe_boundary_binary);
Datum
pathprobe_boundary_binary(PG_FUNCTION_ARGS)
{
    bytea *result;

    collect(PG_GETARG_TEXT_PP(0), true, &result, NULL);
    PG_RETURN_BYTEA_P(result);
}

PG_FUNCTION_INFO_V1(pathprobe_boundary_json);
Datum
pathprobe_boundary_json(PG_FUNCTION_ARGS)
{
    text *result;

    collect(PG_GETARG_TEXT_PP(0), PG_GETARG_BOOL(1), NULL, &result);
    PG_RETURN_TEXT_P(result);
}

PG_FUNCTION_INFO_V1(pathprobe_boundary_capture);
Datum
pathprobe_boundary_capture(PG_FUNCTION_ARGS)
{
    TupleDesc desc;
    Datum values[2];
    bool nulls[2] = {false, false};
    bytea *trace;
    text *raw;

    if (get_call_result_type(fcinfo, NULL, &desc) != TYPEFUNC_COMPOSITE)
        elog(ERROR, "pathprobe boundary: expected a composite result");
    collect(PG_GETARG_TEXT_PP(0), true, &trace, &raw);
    values[0] = PointerGetDatum(trace);
    values[1] = PointerGetDatum(raw);
    PG_RETURN_DATUM(HeapTupleGetDatum(heap_form_tuple(BlessTupleDesc(desc), values, nulls)));
}

PG_FUNCTION_INFO_V1(pathprobe_boundary_layout);
Datum
pathprobe_boundary_layout(PG_FUNCTION_ARGS)
{
    if (!superuser())
        ereport(ERROR, (errcode(ERRCODE_INSUFFICIENT_PRIVILEGE), errmsg("pathprobe boundary: superuser required")));
    PG_RETURN_TEXT_P(cstring_to_text(PP_LAYOUT_TEXT));
}
