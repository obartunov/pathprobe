/*-------------------------------------------------------------------------
 * pathprobe_probe2.c
 * Part of pathprobe.  Distributed under the PostgreSQL License;
 * see the repository LICENSE file.
 *-------------------------------------------------------------------------
 */
/*
 * pathprobe_probe2.c - join-level hook adapter (package v1.2)
 *
 * Two hooks implemented here:
 *
 * PG18 observes the two skipped branches in add_paths_to_joinrel().
 * PG19+ uses probe2_join_setup_hook (join_path_setup_hook).
 *   Fires at start of add_paths_to_joinrel() for each (outer, inner) pair.
 *   Records the join families that this pair's pgs_mask keeps
 *   add_paths_to_joinrel() from trying at all: merge and hash join, except
 *   for a full join.  A cleared PGS_NESTLOOP_PLAIN only disables the plain
 *   nested loop, which is still built, so NestLoop is never reported here.
 *   The event names the join relation, not the pair: a hook that sets the
 *   mask per pair can leave a family excluded for one input order and tried
 *   for the other.
 *   kind=PEK_EXCLUDED, source=PATH_SOURCE_JOIN_HOOK.
 *
 * probe2_join_pathlist_hook  (post-dispatch or local set_join_pathlist_hook)
 *   Fires at end of add_paths_to_joinrel() after all paths for the pair
 *   have been added and pruned.  Records survivors from joinrel->pathlist.
 *   kind=PEK_SURVIVED, source=PATH_SOURCE_JOIN_HOOK.
 *   This is the join-level analogue of probe0 for base rels.
 *
 * Both write to pathprobe_active_log with the same seq counter.
 */

#include "postgres.h"

#include "lib/stringinfo.h"
#include "nodes/bitmapset.h"
#include "nodes/pathnodes.h"
#include "optimizer/paths.h"
#include "optimizer/optimizer.h"
#include "utils/lsyscache.h"
#include "utils/memutils.h"

#include "pathprobe.h"

/* saved previous hooks */
#if PG_VERSION_NUM < 190000
static pathprobe_join_excluded_hook_type prev_join_excluded_hook = NULL;
#else
static join_path_setup_hook_type prev_join_path_setup_hook = NULL;
#endif
static set_join_pathlist_hook_type prev_set_join_pathlist_hook = NULL;

void		probe2_join_pathlist_hook(PlannerInfo *root, RelOptInfo *joinrel,
									  RelOptInfo *outerrel, RelOptInfo *innerrel,
									  JoinType jointype, JoinPathExtraData *extra);


/* A disabled nested loop is still generated. FULL joins can override
 * the merge/hash switches, so neither family is excluded in that case. */
static void
record_excluded(RelOptInfo *joinrel, NodeTag pathtype)
{
	PathEvent	ev;

	if (!pathprobe_enable_probe2 || pathprobe_active_log == NULL)
		return;

	memset(&ev, 0, sizeof(ev));
	ev.relids = bms_copy(joinrel->relids);
	ev.relid = InvalidOid;
	ev.pathtype = pathtype;
	ev.kind = PEK_EXCLUDED;
	ev.origin = PATH_ORIGIN_REAL;
	ev.source = PATH_SOURCE_JOIN_HOOK;
	pelog_append(pathprobe_active_log, &ev);
}

#if PG_VERSION_NUM < 190000
static void
probe2_join_excluded_hook(RelOptInfo *joinrel, NodeTag pathtype)
{
	if (prev_join_excluded_hook)
		prev_join_excluded_hook(joinrel, pathtype);
	record_excluded(joinrel, pathtype);
}
#else
static void
probe2_join_setup_hook(PlannerInfo *root, RelOptInfo *joinrel,
					   RelOptInfo *outerrel, RelOptInfo *innerrel,
					   JoinType jointype, JoinPathExtraData *extra)
{
	/* A preceding hook may change the strategy mask for this pair. */
	if (prev_join_path_setup_hook)
		prev_join_path_setup_hook(root, joinrel, outerrel, innerrel,
								  jointype, extra);

	if (jointype == JOIN_FULL)
		return;
	if ((extra->pgs_mask & PGS_MERGEJOIN_ANY) == 0)
		record_excluded(joinrel, T_MergeJoin);
	if ((extra->pgs_mask & PGS_HASHJOIN) == 0)
		record_excluded(joinrel, T_HashJoin);
}
#endif

/* -------------------------------------------------------------------------
 * probe2_join_pathlist_hook
 *
 * set_join_pathlist_hook: fires after all paths for (outer, inner) pair
 * have been generated and add_path()-pruned.
 * Records PEK_SURVIVED events from joinrel->pathlist - join-level frontier.
 * -------------------------------------------------------------------------
 */
void
probe2_join_pathlist_hook(PlannerInfo *root, RelOptInfo *joinrel,
						  RelOptInfo *outerrel, RelOptInfo *innerrel,
						  JoinType jointype, JoinPathExtraData *extra)
{
	ListCell   *lc;
	PathEvent	ev;
	Path	   *cheap_total = NULL;
	Path	   *cheap_startup = NULL;

	/* chain first */
	if (prev_set_join_pathlist_hook)
		prev_set_join_pathlist_hook(root, joinrel, outerrel, innerrel,
									jointype, extra);

	if (!pathprobe_enable_probe2)
		return;

	if (pathprobe_active_log == NULL)
		return;

	/*
	 * Reverse case (join level): set_cheapest() has not run yet, so derive
	 * cheapest_total / cheapest_startup from the frontier to mark survivors
	 * kept for a non-cheapest reason (e.g. a MergeJoin kept for its order).
	 */
	foreach(lc, joinrel->pathlist)
	{
		Path	   *p = (Path *) lfirst(lc);

		if (p->param_info != NULL)
			continue;
		if (cheap_total == NULL || p->total_cost < cheap_total->total_cost)
			cheap_total = p;
		if (cheap_startup == NULL || p->startup_cost < cheap_startup->startup_cost)
			cheap_startup = p;
	}

	/*
	 * Pair-local frontier snapshot. Records joinrel->pathlist after this
	 * outerxinner pair completes. Multiple snapshots per joinrel are
	 * expected when frontier evolves.
	 */
	foreach(lc, joinrel->pathlist)
	{
		Path	   *path = (Path *) lfirst(lc);

		memset(&ev, 0, sizeof(ev));
		ev.relids = pelog_intern_relids(pathprobe_active_log,
										joinrel->relids);
		ev.relid = InvalidOid;
		ev.pathtype = path->pathtype;
		ev.kind = PEK_SURVIVED;
		ev.origin = PATH_ORIGIN_REAL;
		ev.source = PATH_SOURCE_JOIN_HOOK;
		ev.is_parameterized = (path->param_info != NULL);
		ev.cost_startup = path->startup_cost;
		ev.cost_total = path->total_cost;
		ev.disabled_nodes = path->disabled_nodes;

		/* reverse-case annotation (string literals: static lifetime) */
		if (path == cheap_startup && cheap_startup != cheap_total)
			ev.kept_reason = "startup";
		else if (path->param_info == NULL && path != cheap_total &&
				 path->pathkeys != NIL)
			ev.kept_reason = "order?";

		ev.path_id = pelog_path_id(pathprobe_active_log, path);
		{
			const char *label = pathprobe_path_label(path);

			if (label)
				ev.label = MemoryContextStrdup(pathprobe_active_log->mcxt, label);
		}
		pelog_append(pathprobe_active_log, &ev);
	}
}

/* -------------------------------------------------------------------------
 * probe2_init / probe2_fini - called from pathprobe _PG_init/_PG_fini
 * -------------------------------------------------------------------------
 */
void
probe2_init(void)
{
#if PG_VERSION_NUM < 190000
	prev_join_excluded_hook = pathprobe_join_excluded_hook;
	pathprobe_join_excluded_hook = probe2_join_excluded_hook;
#else
	prev_join_path_setup_hook = join_path_setup_hook;
	join_path_setup_hook = probe2_join_setup_hook;
#endif
#ifdef HAVE_PATHPROBE_POST_PATHLIST_HOOKS
	prev_set_join_pathlist_hook = pathprobe_post_join_pathlist_hook;
	pathprobe_post_join_pathlist_hook = probe2_join_pathlist_hook;
#else
	prev_set_join_pathlist_hook = set_join_pathlist_hook;
	set_join_pathlist_hook = probe2_join_pathlist_hook;
#endif
	/* Leave join_search_hook untouched: core selects GEQO or standard search. */
}

void
probe2_fini(void)
{
#if PG_VERSION_NUM < 190000
	pathprobe_join_excluded_hook = prev_join_excluded_hook;
#else
	join_path_setup_hook = prev_join_path_setup_hook;
#endif
#ifdef HAVE_PATHPROBE_POST_PATHLIST_HOOKS
	pathprobe_post_join_pathlist_hook = prev_set_join_pathlist_hook;
#else
	set_join_pathlist_hook = prev_set_join_pathlist_hook;
#endif
}
