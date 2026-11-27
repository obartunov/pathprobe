"""Ordered value comparison, not Path identity or decision provenance."""
import json, collections
from difflib import SequenceMatcher

def key(x): return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
def diff(a,b):
    aa,bb=list(map(key,a)),list(map(key,b)); ca,cb=collections.Counter(aa),collections.Counter(bb)
    ops=[]
    for tag,i,j,k,l in SequenceMatcher(None,aa,bb,autojunk=False).get_opcodes():
        op={'op':tag,'input':[i,j],'output':[k,l]}
        if tag in ('insert','replace'): op['values']=b[k:l]
        ops.append(op)
    return {'ops':ops,'equal_value_count':sum((ca&cb).values()),'removed_value_count':sum((ca-cb).values()),'added_value_count':sum((cb-ca).values())}
