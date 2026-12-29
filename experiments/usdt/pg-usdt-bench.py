#!/usr/bin/env python3
# pathprobe
#
# Copyright (c) 2026, Oleg Bartunov and contributors
#
# Distributed under the PostgreSQL License:
#
# Permission to use, copy, modify, and distribute this software and its
# documentation for any purpose, without fee, and without a written
# agreement is hereby granted, provided that the above copyright notice
# and this paragraph and the following two paragraphs appear in all
# copies.
#
# IN NO EVENT SHALL THE AUTHORS BE LIABLE TO ANY PARTY FOR DIRECT,
# INDIRECT, SPECIAL, INCIDENTAL, OR CONSEQUENTIAL DAMAGES, INCLUDING LOST
# PROFITS, ARISING OUT OF THE USE OF THIS SOFTWARE AND ITS DOCUMENTATION,
# EVEN IF THE AUTHORS HAVE BEEN ADVISED OF THE POSSIBILITY OF SUCH
# DAMAGE.
#
# THE AUTHORS SPECIFICALLY DISCLAIM ANY WARRANTIES, INCLUDING, BUT NOT
# LIMITED TO, THE IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A
# PARTICULAR PURPOSE.  THE SOFTWARE PROVIDED HEREUNDER IS ON AN "AS IS"
# BASIS, AND THE AUTHORS HAVE NO OBLIGATIONS TO PROVIDE MAINTENANCE,
# SUPPORT, UPDATES, ENHANCEMENTS, OR MODIFICATIONS.
"""Measure inactive and attached PostgreSQL planner probes. No external Python packages."""
import argparse, csv, hashlib, itertools, json, math, os, platform, re, select, shutil
import statistics as stat, subprocess as sp, sys, tempfile, time
from pathlib import Path
from contextlib import contextmanager

def require(test, message):
    if not test: raise RuntimeError(message)

def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()

def extract(folder):
    folder.mkdir(parents=True,exist_ok=False)
    for name,text in SOURCES.items():
        (folder/name).write_text(text,encoding='utf8')

def call(cmd,log):
    with open(log,'ab') as f:
        proc=sp.run(cmd,stdout=f,stderr=sp.STDOUT)
    if proc.returncode:
        raise RuntimeError(f'{cmd[0]} exited {proc.returncode}, see {log}\n'+Path(log).read_text(errors='replace')[-950:])

def receive(p,end):
    data=bytearray()
    while not data.endswith(end):
        require(len(data)<1000000,'Unexpected output size')
        require(select.select([p.stdout],[],[],60)[0],f'Timeout waiting for PID {p.pid}')
        part=os.read(p.stdout.fileno(),65536)
        require(part,f'PID {p.pid} exited, see server.log or bpf.log')
        data.extend(part)
    return bytes(data[:-len(end)])

def send(p,msg):
    p.stdin.write(msg+b'\n')
    p.stdin.flush()

@contextmanager
def process(cmd,log,**opts):
    with open(log,'ab') as err:
        p=sp.Popen(cmd,stdin=sp.PIPE,stdout=sp.PIPE,stderr=err,bufsize=0,**opts)
        try:
            yield p
        finally:
            p.stdin.close()
            try:p.wait(timeout=12)
            except sp.TimeoutExpired:
                p.terminate()
                try:p.wait(timeout=5)
                except sp.TimeoutExpired:p.kill();p.wait()
            p.stdout.close()
        require(p.returncode==0,f'Process failed, see {log}')

@contextmanager
def backend(binary,db,log,**opts):
    cmd=[str(Path(binary).resolve()),'--single','-D',str(db),'-c','jit=off','-c','fsync=off','-c','shared_buffers=16MB','postgres']
    with process(cmd,log,**opts) as p:
        receive(p,b'backend> ')
        yield p

class Plans:
    def __init__(self):
        self.queries=dict(s.split('|',1) for s in Path('src/queries.txt').read_text().splitlines())
        self.plans={}
    def one(self,p,q):
        send(p,('EXPLAIN (COSTS OFF, SUMMARY ON) '+self.queries[q]+';').encode())
        buf=receive(p,b'backend> ')
        matches=re.findall(rb'Planning Time: ([0-9]+\.[0-9]+) ms',buf)
        require(len(matches)==1,'Expected one Planning Time, see server.log')
        plan=re.sub(rb'Planning Time: [0-9.]+ ms',b'Planning Time',buf)
        require(self.plans.setdefault(q,plan)==plan,'Changed plan for '+q)
        return round(float(matches[0])*1000)

def block(p,plans,q,n,warm,helper=None,mode=0,counts=None):
    vals=[]
    for i in range(-warm,n):
        if helper:
            send(helper,b'R')
            require(receive(helper,b'\n')==b'OK','BPF reset failed')
        t=plans.one(p,q)
        if helper:
            send(helper,b'F')
            h=tuple(map(int,receive(helper,b'\n').split()))
            require(len(h)==5,'Bad counters')
            if mode:
                require(counts.setdefault(q,h[:3])==h[:3] and h[1]>0,'USDT counts changed')
                if mode==2:
                    require(counts.setdefault(q+'_full',h[3:])==h[3:] and min(h[3:])>0,'Missing binary records')
            else:require(not any(h),'Observer still active')
        if i>=0: vals.append(t)
    return vals

def inactive(db,plans,out,blocks,n,warm,**opts):
    # Alternate the order of the two server binaries with no attached observer.
    for i in range(blocks):
        names=['baseline','traced']
        if i%2:names.reverse()
        for binary in names:
            with backend(binary,db,out/'server.log',**opts) as p:
                for q in plans.queries:
                    yield i,binary,q,block(p,plans,q,n,warm)

def active(db,plans,out,blocks,n,warm,priv,counts,**opts):
    with backend('traced',db,out/'server.log',**opts) as p:
        cmd=priv+[str(Path('observer').resolve()),str(Path('capture.o').resolve()),str(Path('traced').resolve()),str(p.pid)]
        with process(cmd,out/'bpf.log') as h:
            require(receive(h,b'\n')==b'READY','eBPF load failed')
            orders=list(itertools.permutations(range(3)))
            for i in range(blocks):
                for m in orders[i%6]:
                    send(h,f'M{m}'.encode())
                    require(receive(h,b'\n')==b'OK','eBPF attach failed')
                    queries=list(plans.queries);j=i%len(queries)
                    for q in queries[j:]+queries[:j]:
                        yield i,('OFF','USDT','FULL')[m],q,block(p,plans,q,n,warm,h,m,counts)
            for col in range(3):
                require(sum(counts[q][col] for q in plans.queries)>0,'A probe never fired. Check the build and workload.')

def trimmed(samples):
    a=sorted(samples);k=len(a)//10
    return stat.mean(a[k:len(a)-k])

def summarize(series,plans,blocks,base,modes,out):
    data={}
    with open(out/(base+'-raw.csv'),'x',newline='') as f:
        writer=csv.writer(f)
        writer.writerow(['block','mode','query','sample','planning_us'])
        for i,m,q,v in series:
            writer.writerows((i,m,q,j,t) for j,t in enumerate(v))
            data[i,m,q]=trimmed(v)
    # Distribution-free median interval, conservative for discrete measurements.
    k=max(k for k in range(blocks//2) if 2*sum(math.comb(blocks,i) for i in range(k+1))/2**blocks<=0.05)
    with open(out/'summary.csv','a',newline='') as f:
        w=csv.writer(f)
        if f.tell()==0:w.writerow('query baseline target base_us target_us paired_us paired_percent lo_percent hi_percent'.split())
        for q in plans.queries:
            for m in modes:
                x=[data[i,base,q] for i in range(blocks)]
                y=[data[i,m,q] for i in range(blocks)]
                require(min(x)>0,'Baseline below clock resolution')
                ratios=sorted(100*(b/a-1) for a,b in zip(x,y))
                numbers=(stat.median(x),stat.median(y),stat.median(b-a for a,b in zip(x,y)),stat.median(ratios),ratios[k],ratios[-1-k])
                w.writerow([q,base,m]+[round(a,4) for a in numbers])
                a,b,d,r,lo,hi=numbers
                print(f'{q:<6} {base:>8} -> {m:<7} {a:8.2f} -> {b:8.2f} us   {d:+7.2f} us   {r:+6.2f}%  [{lo:+.2f}, {hi:+.2f}]',flush=True)
def main():
    ap=argparse.ArgumentParser(description='PostgreSQL USDT planning benchmark on a disposable cluster, Linux x86-64. Build trusted sources as a regular user.')
    source=ap.add_mutually_exclusive_group(required=True)
    source.add_argument('--src',type=Path,help='PostgreSQL git checkout, archived at --rev')
    source.add_argument('--reuse',type=Path,help='previous private build directory, do not move it')
    source.add_argument('--extract',type=Path,help='only unpack both patches, SQL, shell, Python and C sources into a fresh directory')
    ap.add_argument('--out',type=Path,help='new private build directory, defaults to a temporary directory')
    ap.add_argument('--rev',default='HEAD',help='local commit/tag/ref, default HEAD, excludes uncommitted changes')
    ap.add_argument('--cc',default='gcc',help='PostgreSQL compiler, e.g. gcc or clang-19')
    ap.add_argument('-j','--jobs',type=int,default=min(8,os.cpu_count() or 2))
    ap.add_argument('--cpu',type=int,help='pin this process and its children to an allowed CPU')
    ap.add_argument('--quick',action='store_true',help='smoke test only, 6 blocks of 12 plans')
    ap.add_argument('--off-only',action='store_true',help='inactive benchmark only, still requires dtrace at build time')
    ap.add_argument('--sudo-bpf',action='store_true',help='use sudo -n only for the local C eBPF observer after sudo -v')
    ap.add_argument('--bpf-cc',default=os.getenv('BPF_CC','clang'),help='Clang with BPF backend, e.g. clang-19')
    a=ap.parse_args()
    os.umask(0o077)
    require(sys.version_info >= (3,9),'Python 3.9+ required')
    if a.extract:
        extract(a.extract)
        print(a.extract.resolve())
        return 0
    require(not (a.reuse and a.out),'--reuse writes a new run under that directory. Omit --out.')
    require(not (a.off_only and a.sudo_bpf),'choose --off-only or --sudo-bpf')
    require(os.geteuid()!=0,'Run as an ordinary user. --sudo-bpf is only for the observer.')
    require(sys.platform=='linux' and platform.machine()=='x86_64','Linux x86-64 required')
    require(a.jobs>0,'Invalid -j')
    os.environ.update(LC_ALL='C',TZ='UTC',PYTHON=sys.executable,BPF_CC=a.bpf_cc)
    for k in ('PGDATA','PGOPTIONS','PGHOST','PGPORT','MAKEFLAGS','PGSERVICE','PGUSER','PGDATABASE'):
        os.environ.pop(k,None)
    if a.src:
        src=a.src.resolve()
        rev=sp.check_output(['git','-C',str(src),'rev-parse','--verify','--end-of-options',a.rev+'^{commit}'],text=True).strip()
        require(shutil.which('dtrace'),'Install SystemTap SDT (dtrace) before building')
        if a.out:
            root=a.out.resolve()
            root.mkdir(mode=0o700,parents=True,exist_ok=False)
        else:root=Path(tempfile.mkdtemp(prefix='pg-usdt-')).resolve()
        require(not re.search(r'\s',str(root)),'Choose a build directory without whitespace')
        print('Build:',root,'\nCommit:',rev,'(committed files only)',flush=True)
        os.chdir(root)
        extract(Path('src'))
        os.environ['CC']=a.cc
        Path('build.json').write_text(json.dumps(dict(commit=rev,compiler=sp.check_output([a.cc,'--version'],text=True).splitlines()[0],flags='-O2 -g1 --enable-dtrace',source=str(src)),indent=2))
        call(['bash','src/build.sh',str(src),rev,str(a.jobs)],'build.log')
    else:
        root=a.reuse.resolve()
        require(root.stat().st_uid==os.getuid() and root.stat().st_mode&0o022==0,'Use only your own private build')
        os.chdir(root)
        for k,t in SOURCES.items():
            require((Path('src')/k).read_text()==t,'Source mismatch in reuse directory: '+k)
    out=Path(tempfile.mkdtemp(prefix='run-',dir=root))
    print('Results:',out,flush=True)
    import fcntl
    lock=open('bench.lock','a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    call(['sha256sum','-c','SHA256'],out/'build-check.log')
    major=Path('major').read_text().strip()
    require(major==Path('db/PG_VERSION').read_text().strip(),'Wrong data directory')
    require(sha('traced')!=sha('baseline'),'Missing patched binary')
    if a.cpu is not None:os.sched_setaffinity(0,{a.cpu})
    plans=Plans()
    blocks,n,warm=(6,12,3) if a.quick else (18,240,24)
    info=dict(build=json.loads(Path('build.json').read_text()),major=major,system=platform.platform(),cpu=sorted(os.sched_getaffinity(0)),blocks=blocks,repetitions=n,warmup=warm,quick=a.quick,active='pending',counts={},sha256={k:sha(k) for k in ('baseline','traced')})
    def save():
        (out/'run.json').write_text(json.dumps(info,indent=2)+'\n')
        (out/'plans.json').write_text(json.dumps({q:p.decode() for q,p in plans.plans.items()},indent=2)+'\n')
    save()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        db=Path(tmp)/'db'
        shutil.copytree('db',db)
        if a.quick:print('SMOKE TEST ONLY')
        print('Planning Time: paired block medians, bracketed interval in percent',flush=True)
        print('baseline -> traced: patch without observer. OFF -> USDT/FULL: same patched binary.',flush=True)
        summarize(inactive(db,plans,out,blocks,n,warm),plans,blocks,'baseline',['traced'],out)
        if a.off_only:
            info['active']='skipped by --off-only'
            print(info['active']);save();return 0
        try:
            call(['bash','src/bpf.sh'],out/'bpf-build.log')
            priv=['sudo','-n','--'] if a.sudo_bpf else []
            summarize(active(db,plans,out,blocks,n,warm,priv,info['counts']),plans,blocks,'OFF',['USDT','FULL'],out)
            info['active']='complete'
            print('USDT counts [rejected, ready, skipped], FULL [add_path calls, records]:',info['counts'])
        except (OSError,RuntimeError,ValueError) as err:
            info['active']='incomplete';info['failure']=str(err)
            print('ACTIVE MEASUREMENTS INCOMPLETE. The inactive result is saved.',err,file=sys.stderr)
            if (out/'bpf.log').exists():print((out/'bpf.log').read_text(errors='replace')[-600:],file=sys.stderr)
            print('To reuse this build: --reuse',root,file=sys.stderr)
            save();return 2
        save()
    return 0

# Embedded, inspectable sources. Use --extract to save them separately.
SOURCES = {
'boundary.bpf.c': r'''#include <stdbool.h>
#include <linux/bpf.h>
#include <asm/ptrace.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#define PP_BPF 1
#include "common.h"
#include "profile.h"
#include <bpf/usdt.bpf.h>
#include "extra.h"
struct {
    __uint(type,BPF_MAP_TYPE_ARRAY);
    __uint(max_entries,LIMIT);
    __type(key,unsigned);
    __type(value,struct row);
} rows SEC(".maps");
// One fresh object per isolated backend connection. No shared PID scope.
struct state st;
__noinline U rd(U p,U off,U size){
    U a=0;
    if(size<1 || size>8 || !p || bpf_probe_read_user(&a,size,(void *)(p+off))) st.error=1;
    return a;
}
static __always_inline struct row *reserve(unsigned type){
    unsigned k=st.used++;
    struct row *r=bpf_map_lookup_elem(&rows,&k);
    if(!r) st.error=2;
    else { __builtin_memset(r,0,sizeof(*r)); r->v[0]=type; }
    return r;
}
#define PP_FUNC __noinline
#include "field.h"
struct { __uint(type,BPF_MAP_TYPE_HASH); __uint(max_entries,256);
    __type(key,U); __type(value,U); } tokens SEC(".maps");
// The queue and addresses are private to the program. Export ordinal IDs only.
static __noinline U label(U ptr) {
    if(!ptr)return 0;
    U *v=bpf_map_lookup_elem(&tokens,&ptr);
    if(v)return *v;
    unsigned i=st.n;
    if(i>=256){st.error=11;return 0;}
    U n=i+1;
    st.queue[i]=ptr;st.n=n;
    if(bpf_map_update_elem(&tokens,&ptr,&n,BPF_NOEXIST)) st.error=12;
    return n;
}
static __noinline U single(U p,U t){
#define CHILD(type,field) if(t==T_##type)return rd(p,type##_##field)
    CHILD(ProjectionPath,subpath); CHILD(ProjectSetPath,subpath);
    CHILD(GatherPath,subpath); CHILD(GatherMergePath,subpath);
    CHILD(SubqueryScanPath,subpath); CHILD(MaterialPath,subpath);
    CHILD(MemoizePath,subpath); CHILD(BitmapHeapPath,bitmapqual);
    CHILD(AggPath,subpath); CHILD(GroupPath,subpath); CHILD(UniquePath,subpath);
    CHILD(LimitPath,subpath); CHILD(SortPath,subpath);
    if(t==T_IncrementalSortPath)return rd(p,SortPath_subpath);
    return 0;
}
static __noinline void links(struct row *r,U p,U t){
#if PG18
    // V1 single_subpath does not traverse UpperUniquePath on PG18.
    if(t==T_UpperUniquePath)return;
#endif
    if(t==T_IndexPath)r->v[12]=rd(rd(p,IndexPath_indexinfo),IndexOptInfo_indexoid);
    else if(t==T_NestPath || t==T_MergePath || t==T_HashPath){
        r->v[13]=2;r->v[15]=2;
        r->v[16]=label(rd(p,JoinPath_outerjoinpath));
        r->v[17]=label(rd(p,JoinPath_innerjoinpath));
    }else if(t==T_BitmapOrPath || t==T_BitmapAndPath || t==T_AppendPath || t==T_MergeAppendPath){
        U l=t==T_BitmapOrPath?rd(p,BitmapOrPath_bitmapquals):
            t==T_BitmapAndPath?rd(p,BitmapAndPath_bitmapquals):
            t==T_AppendPath?rd(p,AppendPath_subpaths):rd(p,MergeAppendPath_subpaths);
        unsigned n=count(l);
        r->v[13]=3;r->v[15]=n;
        for(unsigned j=0;j<16;j++){
            if(j>=n)break;
            r->v[16+j]=label(cell(l,j));
        }
    }else if(t!=T_Path){
        U sub=single(p,t);
        if(!sub){st.error=13;return;}
        r->v[13]=1;r->v[15]=1;r->v[16]=label(sub);
    }
}
static long node(unsigned unused,void *ctx){
    unsigned k=st.next;
    if(st.error||k>=256||k>=st.n)return 1;
    U p=st.queue[k];
    st.next=k+1;
    struct row *r=reserve(9);
    if(!r)return 1;
    U par=rd(p,Path_parent),pi=rd(p,Path_param_info);
    r->v[1]=k+1;
    r->v[2]=par?mask(rd(par,RelOptInfo_relids)):0;
    r->v[3]=rd(p,Path_pathtype);
    r->v[4]=rd(p,Path_startup_cost);
    r->v[5]=rd(p,Path_total_cost);
    r->v[6]=rd(p,Path_rows);
    r->v[7]=rd(p,Path_disabled_nodes);
    r->v[8]=rd(p,Path_parallel_safe);
    r->v[9]=pi?mask(rd(pi,ParamPathInfo_ppi_req_outer)):0;
    r->v[10]=pi?0:count(rd(p,Path_pathkeys));
    r->v[11]=par?(pi?rd(par,RelOptInfo_consider_param_startup):rd(par,RelOptInfo_consider_startup)):0;
    r->v[14]=pi!=0;
    st.indexpath[k]=rd(p,Node_type)==T_IndexPath;
    links(r,p,rd(p,Node_type));
    return 0;
}
// Emulate V1 lifetime for a non-index path removed or rejected in this call.
// Never dereference a deleted object here. The map only uses its address as key.
static __noinline void retire(struct row *after){
    unsigned key=st.prior;
    struct row *before=bpf_map_lookup_elem(&rows,&key);
    if(!before || before->v[0]!=1){st.error=31;return;}
    for(unsigned i=0;i<16;i++){
        if(i>=after->v[15])break;
        U id=after->v[16+i]-1;
        if(id<256)st.keep[id]=st.entered;
    }
    for(unsigned i=0;i<17;i++){
        if(i>before->v[15])break;
        U id=(i?before->v[15+i]:before->v[1])-1;
        if(id<256 && !st.indexpath[id] && st.keep[id]!=st.entered){
            U addr=st.queue[id];
            if(bpf_map_delete_elem(&tokens,&addr))st.error=32;
        }
    }
}
static __noinline void snapshot(U op,U rel,U candidate){
    struct row *r=reserve(op);if(!r)return;
    r->v[1]=label(candidate);
    if(op==1){
        U proxy=rd(rel,RelOptInfo_cheapest_total_path);
        if(proxy){r->v[4]=1;r->v[5]=rd(proxy,Path_total_cost);}
    }
    r->v[2]=mask(rd(rel,RelOptInfo_relids));
    if(op==2)r->v[3]=st.compared;
    U l=rd(rel,RelOptInfo_pathlist);
    unsigned n=count(l);r->v[15]=n;
    for(unsigned i=0;i<16;i++){
        if(i>=n)break;
        r->v[16+i]=label(cell(l,i));
    }
    if(op==1)st.prior=st.used-1;
    if(op==2)retire(r);
    if(st.next<st.n){
        bpf_loop(256,node,0,0);
        if(st.next!=st.n)st.error=14;
    }
}
SEC("uprobe") int edge(struct pt_regs *ctx){
    if(st.error)return 0;
    U c=bpf_get_attach_cookie(ctx), a=PT_REGS_PARM1(ctx), b=PT_REGS_PARM2(ctx);
    if(c==1){
        if(st.cur){st.error=21;return 0;}
        st.cur=b;st.rel=a;st.compared=0;st.entered++;
        snapshot(1,a,b);
    }else if(c==2){
        if(!st.cur){st.error=22;return 0;}
        snapshot(2,st.rel,0);st.cur=0;st.completed++;
    }else if(c==4){
        if(st.jrel){st.error=23;return 0;}
        st.jrel=b;
        struct row *r=reserve(5);if(!r)return 0;
        r->v[2]=mask(rd(b,RelOptInfo_relids));
#if PG18
        if((unsigned)PT_REGS_PARM5(ctx)!=K_JOIN_FULL){
            r->v[3]=!rd(PT_REGS_IP(ctx),MJ_DELTA,1);
            st.pending=!rd(PT_REGS_IP(ctx),HJ_DELTA,1);
        }
#else
        U m=rd(b,RelOptInfo_pgs_mask);
        if((unsigned)PT_REGS_PARM5(ctx)!=K_JOIN_FULL)
            r->v[3]=(!(m&K_PGS_MERGEJOIN_ANY))+2*(!(m&K_PGS_HASHJOIN));
#endif
    }else if(c==5){
        if(!st.jrel){st.error=24;return 0;}
#if PG18
        // PG18 stock, no FDW / external hooks. Hash exclusion follows match_unsorted_outer.
        if(st.pending){
            struct row *r=reserve(5); if(!r)return 0;
            r->v[2]=mask(rd(st.jrel,RelOptInfo_relids));
            r->v[3]=2;st.pending=0;
        }
#endif
        snapshot(4,st.jrel,0);st.jrel=0;

    }
    return 0;
}
static __always_inline U arg(struct pt_regs *ctx,int n){
    long value=0;
    if(bpf_usdt_arg(ctx,n,&value)) st.error=40;
    return value;
}
SEC("usdt") int observe(struct pt_regs *ctx){
    if(st.error)return 0;
    long c=bpf_usdt_cookie(ctx);
    if(c==1){
        U rel=arg(ctx,0),candidate=arg(ctx,1),blocker=arg(ctx,2);
        st.hits[0]++;
        if(!rel||!candidate||!blocker){st.error=41;return 0;}
        if(!st.light){
            if(st.cur!=candidate||st.rel!=rel||st.compared){st.error=42;return 0;}
            st.compared=label(blocker);
        }
    }else if(c==2){
        U rel=arg(ctx,1);
        st.hits[1]++;
        if(!rel){st.error=43;return 0;}
        if(!st.light)snapshot(3,rel,0);
    }else if(c==3){
        U rel=arg(ctx,0),tag=arg(ctx,1),w=arg(ctx,2),req=arg(ctx,3);
        st.hits[2]++;
        U meth=tag==T_NestLoop?6:tag==T_MergeJoin?7:tag==T_HashJoin?8:0;
        if(!meth||!w||!rel){st.error=44;return 0;}
        if(st.light)return 0;
        if(st.jrel!=rel){st.error=45;return 0;}
        struct row *r=reserve(6);if(!r)return 0;
        r->v[2]=mask(rd(rel,RelOptInfo_relids));r->v[3]=meth;
        r->v[4]=rd(w,JoinCostWorkspace_startup_cost);
        r->v[5]=rd(w,JoinCostWorkspace_total_cost);
        r->v[6]=rd(w,JoinCostWorkspace_disabled_nodes);
        r->v[7]=1;r->v[8]=mask(req)!=0;
    }else st.error=46;
    return 0;
}
char LICENSE[] SEC("license")="GPL";
''',
'bpf.sh': r'''#!/bin/bash
set -euo pipefail
major=$(cat major)
"$PYTHON" src/layout.py "$major-build"
"$PYTHON" src/extra.py "$major"
multi=$(cc -print-multiarch 2>/dev/null || echo x86_64-linux-gnu)
extra=()
if [[ -n ${BPF_SYSROOT:-} ]];then
  extra=(-I"$BPF_SYSROOT/usr/include" -L"$BPF_SYSROOT/usr/lib/$multi")
fi
cc -Wall -O2 -Isrc "${extra[@]}" src/observer.c -l:libbpf.so.1 -l:libelf.so.1 -lz -o observer
"$BPF_CC" -O2 -g -target bpf -D__TARGET_ARCH_x86 -I/usr/include/"$multi" ${BPF_SYSROOT:+-I"$BPF_SYSROOT/usr/include"} -I. -Isrc -c src/boundary.bpf.c -o capture.o
''',
'build.sh': r'''#!/bin/bash
set -euo pipefail
# All operations are in a newly created private directory.
src=$1
rev=$2
jobs=$3
root=$PWD
mkdir pg
git -C "$src" archive --format=tar "$rev" | tar -xf - -C pg
cd pg
export GIT_CEILING_DIRECTORIES="$root"
version=$(sed -n 's/^AC_INIT(\[PostgreSQL\], \[\([0-9]*\).*/\1/p' configure.ac)
case $version in
  18) patch=pathprobe-usdt-pg18.patch ;;
  19|20) patch=pathprobe-usdt.patch ;;
  *) echo "Unsupported PostgreSQL $version"; exit 1 ;;
esac
echo "$version" > ../major
git apply --check "$root/src/$patch"
./configure --prefix="$root/stock" --enable-dtrace --without-readline --without-icu CC="$CC" CFLAGS='-O2 -g1'
make -s -j"$jobs"
make -s -j"$jobs" install
cp ../stock/bin/postgres ../baseline
git apply "$root/src/$patch"
rm -f src/backend/utils/probes.{h,o} src/backend/optimizer/path/{allpaths,joinpath}.o src/backend/optimizer/util/pathnode.o src/backend/postgres
make -s -j"$jobs" -C src/backend generated-headers
make -s -j"$jobs" -C src/backend/optimizer/path allpaths.o joinpath.o
make -s -j"$jobs" -C src/backend/optimizer/util pathnode.o
make -s -j"$jobs" -C src/backend all
make -s -j"$jobs" install
cd ..
cp stock/bin/postgres traced
readelf -n traced > probes.txt
readelf -n baseline > base-notes.txt
for name in path__rejected base__paths__ready join__path__skipped;do
  if grep -Fq "Name: $name" base-notes.txt; then exit 1;fi
  grep -F "Name: $name" probes.txt
done
sha256sum baseline traced > SHA256
stock/bin/initdb -U probe --auth=trust --locale=C -E UTF8 --no-sync -D db
''',
'common.h': r'''#define LIMIT 2048
#define MAXLIST 16
typedef unsigned long long U;
struct row { U v[32]; };
struct state {
    unsigned hits[3],light;
    unsigned used,depth,entered,completed,error,peak;
    U cur,rel,jrel,method,costptr,pending,compared;
    unsigned n,next;
    U queue[256]; unsigned prior, keep[257], indexpath[257];
};
''',
'extra.py': r'''import subprocess as sp,sys
from pathlib import Path
src="""#include "postgres.h"
#include "nodes/pathnodes.h"
#include "nodes/primnodes.h"
#undef printf
int main(void){
_Static_assert(sizeof(bitmapword)==8 && sizeof(ListCell)==8 && sizeof(void*)==8, "64-bit layout required");
"""
is18=sys.argv[1]=="18"
for line in """Node type
Bitmapset nwords words[0]
List length elements
RelOptInfo relids pathlist pgs_mask cheapest_total_path consider_startup consider_param_startup
Path parent pathtype rows param_info startup_cost total_cost disabled_nodes parallel_safe pathkeys
ParamPathInfo ppi_req_outer
IndexPath indexinfo
IndexOptInfo indexoid
JoinCostWorkspace disabled_nodes startup_cost total_cost
JoinPath outerjoinpath innerjoinpath
MaterialPath subpath
MemoizePath subpath
BitmapHeapPath bitmapqual
BitmapOrPath bitmapquals
BitmapAndPath bitmapquals
AppendPath subpaths
MergeAppendPath subpaths
GatherPath subpath
GatherMergePath subpath
SortPath subpath
GroupPath subpath
UniquePath subpath
AggPath subpath
ProjectionPath subpath
LimitPath subpath
ProjectSetPath subpath
SubqueryScanPath subpath""".splitlines():
    t,*fields=line.split()
    for f in fields:
        if is18 and f=='pgs_mask':continue
        name=t+'_'+f.replace('.','_').replace('[0]','')
        src+=f'printf("#define {name} %zu,%zu\\n",offsetof({t},{f}),sizeof((({t}*)0)->{f}));\n'
if is18:src+='printf("#define T_UpperUniquePath %d\\n",T_UpperUniquePath);\n'
for tag in 'IndexPath Path BitmapOrPath BitmapAndPath AppendPath MergeAppendPath IncrementalSortPath Gather GatherMerge Sort IncrementalSort Group Unique Agg Result Limit BitmapOr BitmapAnd Append MergeAppend GatherPath GatherMergePath SortPath GroupPath UniquePath AggPath ProjectionPath LimitPath ProjectSetPath NestPath MergePath HashPath MaterialPath MemoizePath SubqueryScanPath BitmapHeapPath SeqScan IndexScan IndexOnlyScan BitmapHeapScan SubqueryScan NestLoop MergeJoin HashJoin Memoize Material'.split():
    src+=f'printf("#define T_{tag} %d\\n",T_{tag});\n'
for key in ['PGS_HASHJOIN','PGS_MERGEJOIN_ANY','JOIN_FULL']:
    if is18 and key.startswith('PGS_'):continue
    src+=f'printf("#define K_{key} %d\\n",(int){key});\n'
src+='return 0;}\n'
p=Path.cwd()
sp.run(['cc','-I'+str(p/'stock/include/postgresql/server'),'-x','c','-','-o',p/'layout'],input=src,text=True,check=True)
(p/'extra.h').write_bytes(sp.check_output([p/'layout']))
''',
'field.h': r'''PP_FUNC U mask(U p){
    if (!p) return 0;
    if(rd(p,Bitmapset_nwords)!=1) st.error=3;
    return rd(p,Bitmapset_words);
}
PP_FUNC unsigned count(U p){
    unsigned n;
    if (!p) return 0;
    n=rd(p,List_length);
    if(n>MAXLIST) { st.error=4;return 0; }
    return n;
}
PP_FUNC U cell(U list,int i){
    return rd(rd(list,List_elements),8*i,8);
}
''',
'layout.py': r'''from pathlib import Path
import subprocess as sp,sys
is18=sys.argv[1].startswith('18-')
syms={s[2]:int(s[0],16) for l in sp.check_output(['nm','-D','traced'],text=True).splitlines() if len(s:=l.split())==3}
h=f'#define PG18 {int(is18)}\n'
if is18:
 for k,g in [('MJ','merge'),('HJ','hash')]:
    h+=f'#define {k}_DELTA '+hex(syms['enable_'+g+'join']-syms['add_paths_to_joinrel'])+'\n'
Path('profile.h').write_text(h)
''',
'observer.c': r'''#include <sys/stat.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <errno.h>
#include <string.h>
#include <bpf/libbpf.h>
#include <bpf/bpf.h>
#define PP_BPF 1
#include "common.h"
#define CHECK(c) do { if(!(c)){perror(#c);exit(1);} }while(0)
static struct bpf_link *links[7];
static int nlinks,bss,m,tokens;
static struct bpf_object *obj;
static unsigned zero;
static int pid;
static struct state s;
static void setup(const char *file){
    obj=bpf_object__open_file(file,NULL);
    CHECK(obj && !bpf_object__load(obj));
    bss=bpf_object__find_map_fd_by_name(obj,".bss");
    m=bpf_object__find_map_fd_by_name(obj,"rows");
    tokens=bpf_object__find_map_fd_by_name(obj,"tokens");
    CHECK(bss>=0 && m>=0 && tokens>=0);
}
static void attach(const char *file,int mode){

    const char *names[]={"path__rejected","base__paths__ready","join__path__skipped"};
    const char *syms[]={"add_path","add_path","add_paths_to_joinrel","add_paths_to_joinrel"};
    struct bpf_program *u=bpf_object__find_program_by_name(obj,"observe");
    struct bpf_program *p=bpf_object__find_program_by_name(obj,"edge");
    CHECK(!nlinks && p && u);
    if(mode>0)for(int i=0;i<3;i++){
        struct bpf_usdt_opts opts={.sz=sizeof(opts),.usdt_cookie=i+1};
        links[nlinks]=bpf_program__attach_usdt(u,pid,file,"postgresql",names[i],&opts);
        CHECK(links[nlinks]);nlinks++;
    }
    if(mode==2)for(int i=0;i<4;i++){
        struct bpf_uprobe_opts opts={.sz=sizeof(opts),.func_name=syms[i],
            .bpf_cookie=i<2?i+1:i+2,.retprobe=i%2};
        links[nlinks]=bpf_program__attach_uprobe_opts(p,pid,file,0,&opts);
        CHECK(links[nlinks]);nlinks++;
    }
}
static void detach(void){while(nlinks)bpf_link__destroy(links[--nlinks]);}
static void reset(int mode){
    U k;
    while(bpf_map_get_next_key(tokens,NULL,&k)==0)CHECK(!bpf_map_delete_elem(tokens,&k));
    CHECK(errno==ENOENT);
    memset(&s,0,sizeof(s));s.light=mode==1;
    CHECK(!bpf_map_update_elem(bss,&zero,&s,BPF_ANY));
}
static void finish(int mode){
    CHECK(!bpf_map_lookup_elem(bss,&zero,&s));
    if(s.error)fprintf(stderr,"BPF error=%u\n",s.error);
    CHECK(!s.error && !s.cur && !s.jrel && !s.pending && s.entered==s.completed && s.used<=LIMIT);
    CHECK(mode<2 || s.entered);
}
/* Private control channel, one PG backend only. No raw address leaves the maps. */
int main(int argc,char **argv){
    CHECK(argc==4);
    pid=atoi(argv[3]); CHECK(pid>1);
    struct stat target,running;
    char path[80];
    snprintf(path,sizeof path,"/proc/%d/exe",pid);
    CHECK(!stat(path,&running) && !stat(argv[2],&target));
    CHECK(target.st_ino==running.st_ino && target.st_dev==running.st_dev);
    setup(argv[1]);
    setvbuf(stdout,NULL,_IOLBF,0);
    puts("READY");
    int mode=-1;
    char buf[64];
    while(fgets(buf,sizeof buf,stdin)){
        if(buf[0]=='M' && buf[1]>='0' && buf[1]<='2'){
            detach(); mode=buf[1]-'0';
            attach(argv[2],mode);puts("OK");
        }else if(buf[0]=='R' && mode>=0){
            reset(mode);puts("OK");
        }else if(buf[0]=='F' && mode>=0){
            finish(mode);
            CHECK(mode==0 ? !(s.used||s.entered||s.hits[0]||s.hits[1]||s.hits[2]) : s.hits[1]>0);
            printf("%u %u %u %u %u\n",s.hits[0],s.hits[1],s.hits[2],s.entered,s.used);
        }else return 3;
    }
    detach();bpf_object__close(obj);
    return 0;
}
''',
'pathprobe-usdt-pg18.patch': r'''diff --git a/src/backend/optimizer/path/allpaths.c b/src/backend/optimizer/path/allpaths.c
index bbbfa4b..0ec5aaf 100644
--- a/src/backend/optimizer/path/allpaths.c
+++ b/src/backend/optimizer/path/allpaths.c
@@ -44,6 +44,7 @@
 #include "parser/parse_clause.h"
 #include "parser/parsetree.h"
 #include "partitioning/partbounds.h"
+#include "pg_trace.h"
 #include "port/pg_bitutils.h"
 #include "rewrite/rewriteManip.h"
 #include "utils/lsyscache.h"
@@ -542,6 +543,8 @@ set_rel_pathlist(PlannerInfo *root, RelOptInfo *rel,
 	if (set_rel_pathlist_hook)
 		(*set_rel_pathlist_hook) (root, rel, rti, rte);
 
+	TRACE_POSTGRESQL_BASE_PATHS_READY(root, rel);
+
 	/*
 	 * If this is a baserel, we should normally consider gathering any partial
 	 * paths we may have created for it.  We have to do this after calling the
diff --git a/src/backend/optimizer/path/joinpath.c b/src/backend/optimizer/path/joinpath.c
index 0d616bd..83a0065 100644
--- a/src/backend/optimizer/path/joinpath.c
+++ b/src/backend/optimizer/path/joinpath.c
@@ -26,6 +26,7 @@
 #include "optimizer/placeholder.h"
 #include "optimizer/planmain.h"
 #include "optimizer/restrictinfo.h"
+#include "pg_trace.h"
 #include "utils/lsyscache.h"
 #include "utils/typcache.h"
 
@@ -1060,6 +1061,8 @@ try_nestloop_path(PlannerInfo *root,
 	}
 	else
 	{
+		TRACE_POSTGRESQL_JOIN_PATH_SKIPPED(joinrel, T_NestLoop,
+										   &workspace, required_outer);
 		/* Waste no memory when we reject a path here */
 		bms_free(required_outer);
 	}
@@ -1257,6 +1260,8 @@ try_mergejoin_path(PlannerInfo *root,
 	}
 	else
 	{
+		TRACE_POSTGRESQL_JOIN_PATH_SKIPPED(joinrel, T_MergeJoin,
+										   &workspace, required_outer);
 		/* Waste no memory when we reject a path here */
 		bms_free(required_outer);
 	}
@@ -1409,6 +1414,8 @@ try_hashjoin_path(PlannerInfo *root,
 	}
 	else
 	{
+		TRACE_POSTGRESQL_JOIN_PATH_SKIPPED(joinrel, T_HashJoin,
+										   &workspace, required_outer);
 		/* Waste no memory when we reject a path here */
 		bms_free(required_outer);
 	}
diff --git a/src/backend/optimizer/util/pathnode.c b/src/backend/optimizer/util/pathnode.c
index ea16b5a..a3ca189 100644
--- a/src/backend/optimizer/util/pathnode.c
+++ b/src/backend/optimizer/util/pathnode.c
@@ -30,6 +30,7 @@
 #include "optimizer/tlist.h"
 #include "parser/parse_clause.h"
 #include "parser/parsetree.h"
+#include "pg_trace.h"
 #include "utils/lsyscache.h"
 #include "utils/memutils.h"
 #include "utils/selfuncs.h"
@@ -661,7 +662,10 @@ add_path(RelOptInfo *parent_rel, Path *new_path)
 		 * new_path cannot dominate any other elements of the pathlist.
 		 */
 		if (!accept_new)
+		{
+			TRACE_POSTGRESQL_PATH_REJECTED(parent_rel, new_path, old_path);
 			break;
+		}
 	}
 
 	if (accept_new)
diff --git a/src/backend/utils/probes.d b/src/backend/utils/probes.d
index e9e4134..2684b65 100644
--- a/src/backend/utils/probes.d
+++ b/src/backend/utils/probes.d
@@ -46,6 +46,12 @@ provider postgresql {
 	probe query__rewrite__done(const char *);
 	probe query__plan__start();
 	probe query__plan__done();
+
+	/* Planner objects are valid only for the duration of the probe. */
+	probe path__rejected(void *, void *, void *);
+	probe base__paths__ready(void *, void *);
+	probe join__path__skipped(void *, int, void *, void *);
+
 	probe query__execute__start();
 	probe query__execute__done();
 	probe query__start(const char *);
''',
'pathprobe-usdt.patch': r'''diff --git a/src/backend/optimizer/path/allpaths.c b/src/backend/optimizer/path/allpaths.c
index dab387c..8952258 100644
--- a/src/backend/optimizer/path/allpaths.c
+++ b/src/backend/optimizer/path/allpaths.c
@@ -45,6 +45,7 @@
 #include "parser/parse_clause.h"
 #include "parser/parsetree.h"
 #include "partitioning/partbounds.h"
+#include "pg_trace.h"
 #include "port/pg_bitutils.h"
 #include "rewrite/rewriteManip.h"
 #include "utils/lsyscache.h"
@@ -589,6 +590,8 @@ set_rel_pathlist(PlannerInfo *root, RelOptInfo *rel,
 	if (set_rel_pathlist_hook)
 		(*set_rel_pathlist_hook) (root, rel, rti, rte);
 
+	TRACE_POSTGRESQL_BASE_PATHS_READY(root, rel);
+
 	/*
 	 * If this is a baserel, we should normally consider gathering any partial
 	 * paths we may have created for it.  We have to do this after calling the
diff --git a/src/backend/optimizer/path/joinpath.c b/src/backend/optimizer/path/joinpath.c
index beb2856..50a7f8e 100644
--- a/src/backend/optimizer/path/joinpath.c
+++ b/src/backend/optimizer/path/joinpath.c
@@ -24,6 +24,7 @@
 #include "optimizer/placeholder.h"
 #include "optimizer/planmain.h"
 #include "optimizer/restrictinfo.h"
+#include "pg_trace.h"
 #include "utils/lsyscache.h"
 #include "utils/typcache.h"
 
@@ -1139,6 +1140,8 @@ try_nestloop_path(PlannerInfo *root,
 	}
 	else
 	{
+		TRACE_POSTGRESQL_JOIN_PATH_SKIPPED(joinrel, T_NestLoop,
+										   &workspace, required_outer);
 		/* Waste no memory when we reject a path here */
 		bms_free(required_outer);
 	}
@@ -1338,6 +1341,8 @@ try_mergejoin_path(PlannerInfo *root,
 	}
 	else
 	{
+		TRACE_POSTGRESQL_JOIN_PATH_SKIPPED(joinrel, T_MergeJoin,
+										   &workspace, required_outer);
 		/* Waste no memory when we reject a path here */
 		bms_free(required_outer);
 	}
@@ -1491,6 +1496,8 @@ try_hashjoin_path(PlannerInfo *root,
 	}
 	else
 	{
+		TRACE_POSTGRESQL_JOIN_PATH_SKIPPED(joinrel, T_HashJoin,
+										   &workspace, required_outer);
 		/* Waste no memory when we reject a path here */
 		bms_free(required_outer);
 	}
diff --git a/src/backend/optimizer/util/pathnode.c b/src/backend/optimizer/util/pathnode.c
index 5f28174..e126f3b 100644
--- a/src/backend/optimizer/util/pathnode.c
+++ b/src/backend/optimizer/util/pathnode.c
@@ -28,6 +28,7 @@
 #include "optimizer/planmain.h"
 #include "optimizer/tlist.h"
 #include "parser/parsetree.h"
+#include "pg_trace.h"
 #include "utils/memutils.h"
 #include "utils/selfuncs.h"
 
@@ -656,7 +657,10 @@ add_path(RelOptInfo *parent_rel, Path *new_path)
 		 * new_path cannot dominate any other elements of the pathlist.
 		 */
 		if (!accept_new)
+		{
+			TRACE_POSTGRESQL_PATH_REJECTED(parent_rel, new_path, old_path);
 			break;
+		}
 	}
 
 	if (accept_new)
diff --git a/src/backend/utils/probes.d b/src/backend/utils/probes.d
index f70577b..53c8579 100644
--- a/src/backend/utils/probes.d
+++ b/src/backend/utils/probes.d
@@ -52,6 +52,12 @@ provider postgresql {
 	probe query__rewrite__done(const char *);
 	probe query__plan__start();
 	probe query__plan__done();
+
+	/* Planner objects are valid only for the duration of the probe. */
+	probe path__rejected(void *, void *, void *);
+	probe base__paths__ready(void *, void *);
+	probe join__path__skipped(void *, int, void *, void *);
+
 	probe query__execute__start();
 	probe query__execute__done();
 	probe query__start(const char *);
''',
'queries.txt': r'''pk|SELECT oid FROM pg_catalog.pg_class WHERE oid = 1259
cf|SELECT s.oid, t.oid FROM pg_catalog.pg_class s LEFT JOIN ( WITH c AS (SELECT oid FROM pg_catalog.pg_type) SELECT * FROM c ) t ON t.oid = s.reltype
join3|SELECT a.oid,b.oid,c.oid FROM pg_catalog.pg_class a JOIN pg_catalog.pg_type b ON a.reltype=b.oid JOIN pg_catalog.pg_namespace c ON a.relnamespace=c.oid
''',
}
if __name__=='__main__':
    try:sys.exit(main())
    except (RuntimeError, OSError, sp.CalledProcessError) as e:
        print('ERROR:',e,file=sys.stderr)
        sys.exit(1)
