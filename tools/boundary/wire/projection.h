/* The projection is identical in userspace and the kernel. The includer
 * supplies rd() and reserve(). All unused words are zero on every use. */
PP_FUNC U mask(U p){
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
PP_FUNC int expression(U e){
    struct row *r=reserve(4);
    U tag;
    if(!r)return 0;
    tag=rd(e,Node_type);
    r->v[1]=tag;
    if(tag==T_Var){
        r->v[2]=rd(e,Var_varno);
        r->v[3]=rd(e,Var_varattno);
        r->v[4]=rd(e,Var_vartype);
        r->v[5]=rd(e,Var_vartypmod);
        r->v[6]=rd(e,Var_varcollid);
        r->v[7]=rd(e,Var_varlevelsup);
        r->v[8]=mask(rd(e,Var_varnullingrels));
    }
    return 0;
}
PP_FUNC int pathkey(U p){
    struct row *r=reserve(3);
    unsigned n;
    U ec, ms;
    if(!r)return 0;
    ec=rd(p,PathKey_pk_eclass);
    ms=rd(ec,EquivalenceClass_ec_members);
    r->v[1]=rd(p,PathKey_pk_opfamily);
    r->v[2]=rd(p,PathKey_pk_cmptype);
    r->v[3]=rd(p,PathKey_pk_nulls_first);
    r->v[4]=mask(rd(ec,EquivalenceClass_ec_relids));
    r->v[5]=rd(ec,EquivalenceClass_ec_sortref);
    r->v[6]=rd(ec,EquivalenceClass_ec_collation);
    n=count(ms);r->v[7]=n;
    for(int i=0;i<MAXLIST && i<n;i++)
        expression(rd(cell(ms,i),EquivalenceMember_em_expr));
    return 0;
}
PP_FUNC int path(U p){
    struct row *r=reserve(2);
    unsigned n,m;
    U tag=rd(p,Node_type),rel=rd(p,Path_parent),pi=rd(p,Path_param_info);
    U t=rd(p,Path_pathtarget),keys=rd(p,Path_pathkeys),es=rd(t,PathTarget_exprs);
    if(!r)return 0;
    if(rd(rel,Node_type)!=T_RelOptInfo || rd(t,Node_type)!=T_PathTarget || tag==T_CustomPath) st.error=5;
    r->v[1]=tag;
    r->v[2]=rd(p,Path_pathtype);
    r->v[3]=rd(rel,RelOptInfo_reloptkind);
    r->v[4]=mask(rd(rel,RelOptInfo_relids));
    r->v[5]=rd(p,Path_rows);
    r->v[6]=rd(p,Path_disabled_nodes);
    r->v[7]=rd(p,Path_startup_cost);
    r->v[8]=rd(p,Path_total_cost);
    r->v[9]=rd(p,Path_parallel_aware);
    r->v[10]=rd(p,Path_parallel_safe);
    r->v[11]=rd(p,Path_parallel_workers);
    if(pi){
        r->v[12]=mask(rd(pi,ParamPathInfo_ppi_req_outer));
        r->v[13]=1;
        r->v[14]=rd(pi,ParamPathInfo_ppi_rows);
    }
    n=count(keys);m=count(es);
    r->v[15]=n;
    r->v[16]=rd(t,PathTarget_width);
    r->v[17]=rd(t,PathTarget_cost_startup);
    r->v[18]=rd(t,PathTarget_cost_per_tuple);
    r->v[19]=m;
    if(tag==T_IndexPath){
        r->v[20]=rd(rd(p,IndexPath_indexinfo),IndexOptInfo_indexoid);
        r->v[21]=rd(p,IndexPath_indexscandir);
    }
    for(int i=0;i<MAXLIST && i<n;i++) pathkey(cell(keys,i));
    for(int i=0;i<MAXLIST && i<m;i++) expression(cell(es,i));
    return 0;
}
PP_FUNC int snapshot(U rel,U op,U id,U leave,U candidate){
    struct row *r=reserve(1);
    unsigned n,m;
    U a,b;
    if(!r)return 0;
    if(rd(rel,Node_type)!=T_RelOptInfo) st.error=6;
    a=rd(rel,RelOptInfo_pathlist);b=rd(rel,RelOptInfo_partial_pathlist);
    n=count(a);m=count(b);
    r->v[1]=op;r->v[2]=id;r->v[3]=leave;
    r->v[4]=rd(rel,RelOptInfo_reloptkind);
    r->v[5]=mask(rd(rel,RelOptInfo_relids));
    r->v[6]=n;r->v[7]=m;
    if(!leave && op<=2) path(candidate);
    for(int i=0;i<MAXLIST && i<n;i++) path(cell(a,i));
    for(int i=0;i<MAXLIST && i<m;i++) path(cell(b,i));
    return 0;
}
