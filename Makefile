MODULE_big   = pathprobe
OBJS         = pathprobe.o pathprobe_probe1.o pathprobe_probe2.o pathprobe_json.o pathprobe_propose.o pathprobe_advisor.o pathprobe_gate.o pathprobe_security.o pathprobe_boundary.o pathprobe_wire.o
EXTENSION    = pathprobe
DATA         = pathprobe--1.1.sql
REGRESS      = pathprobe pathprobe_propose_basic pathprobe_agent pathprobe_combo pathprobe_combo_generated pathprobe_security pathprobe_lifecycle pathprobe_graph pathprobe_kept pathprobe_hypo_cost pathprobe_advisor_bool pathprobe_advisor_dedup pathprobe_advisor_atoms pathprobe_excluded pathprobe_decided_by pathprobe_geqo pathprobe_boundary
PG_CONFIG   ?= pg_config
PGXS := $(shell $(PG_CONFIG) --pgxs)
PG_CPPFLAGS += -DHAVE_PATHPROBE_HOOKS

# Index AM APIs changed during 20devel. Probe the selected server headers
# independently so that earlier development snapshots still build.
pp_server_headers := $(shell $(PG_CONFIG) --includedir-server)
ifneq (,$(shell grep -w amhasgetbatch "$(pp_server_headers)/nodes/pathnodes.h"))
PG_CPPFLAGS += -DPP_HAVE_AMHASGETBATCH
endif
ifneq (,$(shell grep -w amcanmarkpos "$(pp_server_headers)/access/amapi.h"))
PG_CPPFLAGS += -DPP_HAVE_AMCANMARKPOS
endif

# Rebuild objects when a header they include changes: PGXS dependency
# tracking (.deps/*.Po), on even if the server was configured without
# --enable-depend.  override, since Makefile.global assigns autodepend
# after this; ?= keeps "make autodepend=no" working.
override autodepend ?= yes

wire_dir := tools/boundary/wire
EXTRA_CLEAN += $(wire_dir)/layout.h $(wire_dir)/wire_meta.h pathprobe_tags.h pathprobe_tags.h.tmp
include $(PGXS)

# Use the compiler's enum values, including on development snapshots.
pathprobe_boundary.o pathprobe_boundary.bc: pathprobe_tags.h
pathprobe_tags.h: $(pp_server_headers)/nodes/nodetags.h Makefile
	sed -n 's/^[[:space:]]*T_\([A-Za-z0-9_]*\)[[:space:]]*=.*/[T_\1] = "\1",/p' $< > $@.tmp
	grep -q '^\[T_Path\]' $@.tmp
	mv $@.tmp $@

# Probe the server selected by PG_CONFIG, even when switching between
# installations with unchanged header timestamps. Replace only changed files.
.PHONY: wire-layout
wire-layout:
	python3 $(wire_dir)/layout.py "$(pp_server_headers)" $(wire_dir) "$(CC)"
$(wire_dir)/layout.h $(wire_dir)/wire_meta.h: wire-layout
pathprobe_wire.o pathprobe_wire.bc pathprobe_boundary.o pathprobe_boundary.bc: $(wire_dir)/layout.h $(wire_dir)/wire_meta.h
