"""Independent ordered replay and multiplicity checks."""
import json

def require(ok,msg):
    if not ok: raise ValueError(msg)
def canon(x): return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False)
def same(a,b): return canon(a)==canon(b)
def verify_delta(a,b,d):
    i=k=0; result=[]
    for o in d['ops']:
        p,q=o['input']; r,s=o['output']; tag=o['op']; require(all(type(x)==int for x in (p,q,r,s)),'integer spans')
        require(p==i and r==k and p<=q<=len(a) and r<=s<=len(b),'span continuity/bounds')
        if tag=='equal': require(q>p and q-p==s-r and same(a[p:q],b[r:s]) and 'values' not in o,'equal span'); result.extend(a[p:q])
        elif tag=='delete': require(q>p and s==r and 'values' not in o,'delete span')
        elif tag=='insert' or tag=='replace':
            require((p==q if tag=='insert' else p<q) and r<s and same(o['values'],b[r:s]),'insert/replace values'); result.extend(o['values'])
        else: raise ValueError('invalid edit op')
        i,k=q,s
    require(i==len(a) and k==len(b) and same(result,b),'replay')
    remaining=[canon(x) for x in b]; common=0
    for v in map(canon,a):
        if v in remaining: remaining.remove(v); common+=1
    require([d['equal_value_count'],d['removed_value_count'],d['added_value_count']]==[common,len(a)-common,len(b)-common],'multiplicity')
