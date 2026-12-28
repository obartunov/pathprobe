"""Generate exact layout and fingerprint for the selected pg_config."""
import hashlib
import json
import shlex
import subprocess as sp
import sys
import tempfile
from pathlib import Path
src="""#include "postgres.h"
#include "nodes/pathnodes.h"
#include "nodes/primnodes.h"
#undef printf
int main(void){
_Static_assert(sizeof(bitmapword)==8 && sizeof(ListCell)==8 && sizeof(void*)==8, "64-bit layout required");
"""
for line in """Node type
List length elements
Bitmapset nwords words[0]
RelOptInfo reloptkind relids pathlist partial_pathlist
Path pathtype parent rows disabled_nodes startup_cost total_cost parallel_aware parallel_safe parallel_workers param_info pathkeys pathtarget
ParamPathInfo ppi_req_outer ppi_rows
PathTarget width cost.startup cost.per_tuple exprs
IndexPath indexinfo indexscandir
IndexOptInfo indexoid
PathKey pk_opfamily pk_cmptype pk_nulls_first pk_eclass
EquivalenceClass ec_relids ec_sortref ec_collation ec_members
EquivalenceMember em_expr
Var varno varattno vartype vartypmod varcollid varlevelsup varnullingrels""".splitlines():
    t,*fields=line.split()
    for f in fields:
        name=t+'_'+f.replace('.','_').replace('[0]','')
        src+=f'printf("#define {name} %zu,%zu\\n",offsetof({t},{f}),sizeof((({t}*)0)->{f}));\n'
for tag in ['Var','IndexPath','CustomPath','RelOptInfo','PathTarget']:
    src+=f'printf("#define T_{tag} %d\\n",T_{tag});\n'
src+='return 0;}\n'

inc, dest = map(Path, sys.argv[1:3])
with tempfile.TemporaryDirectory(dir=dest) as tmp:
    exe = Path(tmp).resolve() / 'layout'
    sp.run(shlex.split(sys.argv[3]) + ['-I' + str(inc), '-x', 'c', '-', '-o', exe],
           input=src, text=True, check=True)
    layout = sp.check_output([exe])
version = next(line.split()[-1] for line in (inc/'pg_config.h').read_text().splitlines()
               if line.startswith('#define PG_VERSION_NUM '))
digest = hashlib.sha256(layout).digest()[:8]
meta = ('#define PP_PG_VERSION ' + version + '\n#define PP_LAYOUT_ID 0x' +
        digest[::-1].hex() + 'ULL\n#define PP_LAYOUT_TEXT ' +
        json.dumps(layout.decode('ascii')) + '\n')
for name, data in [('layout.h', layout), ('wire_meta.h', meta.encode())]:
    f = dest / name
    if not f.exists() or f.read_bytes() != data:
        tmp = f.with_suffix('.tmp')
        tmp.write_bytes(data)
        tmp.replace(f)
