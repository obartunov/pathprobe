# Release / import checklist

Use the [build procedure for main](docs/technical/boundary-v2.md#tested-baseline-and-build).
Run `installcheck` with and without the optional fourth patch. Check
`coverage.post_pathlist_dispatch` in both builds and keep the GEQO
control in a fresh backend.
Run the [offline skill example](docs/user/pathprobe-skill.md#try-the-three-recorded-runs)
and the two Python suites from a clean checkout before publishing the skill.

```sh
python3 -B skills/pathprobe/tests/test_pathprobe.py
python3 -B tools/boundary/test_render.py
```

Keep the skill directory self-contained. When changing the boundary
format, check both `tools/boundary/` and the portable renderer under
`skills/pathprobe/viewer/`. Use synthetic data for public examples.
Keep each capture together with its original manifest and prediction.

## Extension checklist

```text
build:        make PG_CONFIG=<pg_config>
install:      make PG_CONFIG=<pg_config> install
regression:   make PG_CONFIG=<pg_config> installcheck   (expects all slices green)
core hooks:   see patches/APPLYING.md (target 20devel, -DHAVE_PATHPROBE_HOOKS)
```

Import history is layered and bisectable: core patch artifact,
observability, propose/advisor/hypo, tools, tests, docs.  Each commit
builds, installs, and passes its own installcheck slice.

Security boundary before enabling propose/advisor for untrusted users:
see README "Security model" and docs/technical/safety-and-limits.md.
