/* Test-only fixture, never linked into pathprobe.so. */
#include "postgres.h"
#include "fmgr.h"
#include "optimizer/pathnode.h"
#include "utils/memutils.h"

PG_MODULE_MAGIC;
PG_FUNCTION_INFO_V1(check_path_ownership);

/* An oversized chunk makes pfree() release a whole block. Measure the
 * isolated context without dereferencing any recycled path. */
static void
check_one(bool foreign, bool displaced, bool indexpath)
{
	RelOptInfo *rel = makeNode(RelOptInfo);
	RelOptInfo *owner = foreign ? makeNode(RelOptInfo) : rel;
	MemoryContext mcxt = AllocSetContextCreate(CurrentMemoryContext,
											  "ownership", ALLOCSET_DEFAULT_SIZES);
	Path	   *loser = MemoryContextAllocZero(mcxt, 32768);
	Path	   *winner = makeNode(Path);
	Size		before = MemoryContextMemAllocated(mcxt, false);
	bool		freed;

	loser->type = indexpath ? T_IndexPath : T_Path;
	loser->parent = owner;
	loser->total_cost = 20;
	winner->parent = rel;
	winner->total_cost = 10;
	add_path(rel, displaced ? loser : winner);
	add_path(rel, displaced ? winner : loser);
	freed = MemoryContextMemAllocated(mcxt, false) < before;
	if (list_length(rel->pathlist) != 1 || linitial(rel->pathlist) != winner ||
		freed != (!foreign && !indexpath))
		elog(ERROR, "bad recycling: foreign=%d displaced=%d index=%d freed=%d",
			 foreign, displaced, indexpath, freed);
	MemoryContextDelete(mcxt);
}

Datum
check_path_ownership(PG_FUNCTION_ARGS)
{
	if (!pathprobe_path_accepted_hook || !pathprobe_path_removed_hook)
		elog(ERROR, "load pathprobe before testing deferred frees");
	for (int i = 0; i < 8; i++)
		check_one(i & 1, i & 2, i & 4);
	PG_RETURN_BOOL(true);
}
