"""Usage: python active_backtest.py CACHE_DIR [train OUT.json] (needs numpy).

Active trading candidates, fixed before any result: 1h bars, next-open entry, TP/SL/timeout exits, SL first
when one bar touches both. Select on 2022-23, judge on 2024-26. The model only sees trades finished before each refit."""
import json,os,sys,time,urllib.request,concurrent.futures as cf,numpy as np
A=["BTC","ETH","BNB","XRP","SOL"]; C=sys.argv[1]; HR=3600000
def ms(s): return int(np.datetime64(s,'ms').astype('int64'))
def get(a):
    p=f"{C}/{a}-1h-2021.npy"
    if os.path.exists(p): return np.load(p)
    def page(t):
        u=f"https://data-api.binance.vision/api/v3/klines?symbol={a}USDT&interval=1h&startTime={t}&limit=1000"
        for k in range(5):
            try: return [[float(x) for x in b[:6]] for b in json.load(urllib.request.urlopen(u,timeout=15)) if b[6]<time.time()*1000]
            except Exception:
                if k==4: raise
                time.sleep(2)
    with cf.ThreadPoolExecutor(3) as ex: r=[z for g in ex.map(page,range(ms("2020-12-01"),int(time.time()*1000),1000*HR)) for z in g]
    x=np.array(r); x=x[np.unique(x[:,0],return_index=True)[1]]; np.save(p,x); return x
with cf.ThreadPoolExecutor(2) as ex: X=dict(zip(A,ex.map(get,A)))
def ema(x,n):
    o=x.copy(); k=2/(n+1); v=x[0]
    for i,z in enumerate(x): v+=k*(z-v); o[i]=v
    return o
def wil(x,n):
    o=x.copy(); v=x[0]
    for i,z in enumerate(x): v+=(z-v)/n; o[i]=v
    return o
def roll(x,n,f):
    o=np.full(len(x),np.nan); o[n-1:]=f(np.lib.stride_tricks.sliding_window_view(x,n),axis=1); return o
def lag(x,n): return np.r_[np.full(n,np.nan),x[:-n]]
D={}
for a,x in X.items():
    t,o,h,l,c,v=x.T; pc=np.r_[c[0],c[:-1]]; d=c-pc; up=wil(np.maximum(d,0),14); dn=wil(np.maximum(-d,0),14)
    rsi=100*up/(up+dn+1e-12); at=wil(np.maximum(h-l,np.maximum(abs(h-pc),abs(l-pc))),14)/c
    e50,e200,e1200=ema(c,50),ema(c,200),ema(c,1200); hi=lag(roll(h,48,np.max),1); lo=lag(roll(l,48,np.min),1); vr=v/(lag(roll(v,48,np.mean),1)+1e-9)
    r=lambda n:np.log(c/lag(c,n))
    F=[r(n)/(at*n**.5) for n in(1,4,24,72,168)]+[(rsi-50)/20,(c/e50-1)/at/5,(c/e200-1)/at/10,(c/e1200-1)/at/20,(c/hi-1)/at,(c/lo-1)/at/5,np.log(at*100),np.log(vr+.01)]
    D[a]=dict(t=t,o=o,h=h,l=l,c=c,rsi=rsi,at=at,e200=e200,e1200=e1200,hi=hi,vr=vr,F=F,r24=r(24))
for a in A:
    d=D[a]; j=np.clip(np.searchsorted(D["BTC"]["t"],d["t"]),0,len(D["BTC"]["t"])-1); d["F"]=np.column_stack(d["F"]+[D["BTC"]["r24"][j]*20]).clip(-5,5)
def outcomes(d,tp,sl,H):
    n=len(d["o"]); e=np.r_[d["o"][1:],np.nan]; g=np.full(n,np.nan); w=np.zeros(n,bool); x=np.full(n,n); live=~np.isnan(e)
    for k in range(1,H+1):
        ix=np.arange(n)+k; ok=live&(ix<n); i=np.flatnonzero(ok); q=i+k; E=e[i]; s=d["l"][q]<=E*(1-sl); p=(d["h"][q]>=E*(1+tp))&~s
        g[i[s]]=np.minimum(d["o"][q[s]],E[s]*(1-sl))/E[s]; g[i[p]]=np.maximum(d["o"][q[p]],E[p]*(1+tp))/E[p]; w[i[p]]=True; x[i[s|p]]=q[s|p]; live[i[s|p]]=False
        if k==H: z=~(s|p); g[i[z]]=d["c"][q[z]]/E[z]; x[i[z]]=q[z]; live[i[z]]=False
    return g,w,x
def cross(a,b): return (a>b)&(lag(a,1)<=(lag(b,1) if isinstance(b,np.ndarray) else b))
SET={"kontrol: masuk terus":lambda d:np.ones(len(d["c"]),bool),
 "beli saat turun (RSI pulih, tren naik)":lambda d:cross(d["rsi"],35.)&(d["c"]>d["e1200"]),
 "beli saat turun (tanpa filter tren)":lambda d:cross(d["rsi"],30.),
 "breakout 48 jam + volume":lambda d:cross(d["c"],d["hi"])&(d["vr"]>1.5)&(d["c"]>d["e200"]),}
SET["turun + breakout"]=lambda d:SET["beli saat turun (RSI pulih, tren naik)"](d)|SET["breakout 48 jam + volume"](d)
BAR=[(.03,.02,48),(.05,.03,96),(.08,.04,168)]
COST={"Ajaib":(1/(1.001*1.003))*.999*(1-.0051),"Indodax":(1/(1.001*1.002))*.999*(1-.0041)}
def port(sig,out,a,b,cost):
    a,b=ms(a),ms(b); days=np.zeros(int((b-a)//86400000)+1); tr=[]; fin=0
    for k in A:
        d=D[k]; g,w,x=out[k]; i,end=np.searchsorted(d["t"],[a,b]); eq=1.; s=np.flatnonzero(sig[k][:end]); lr=np.zeros(len(days))
        while True:
            j=np.searchsorted(s,i)
            if j>=len(s) or np.isnan(g[s[j]]) or x[s[j]]>=end: break
            q=s[j]; r=g[q]*cost; eq*=r; tr.append(r-1); lr[int((d["t"][x[q]]-a)//86400000)]+=np.log(r); i=x[q]
        fin+=eq/5; days+=np.exp(np.cumsum(lr))/5
    tr=np.array(tr) if tr else np.zeros(1); q=np.diff(days)/days[:-1]
    return f"{(fin-1)*100:+5.0f}% DD{(1-days/np.maximum.accumulate(days)).max()*100:3.0f} n{len(tr):5d} win{(tr>0).mean()*100:3.0f}% avg{tr.mean()*100:+.2f}%", (q.mean()/q.std()*365**.5 if q.std()>0 else 0)
def model(out,cost,thr):
    F=np.vstack([D[k]["F"] for k in A]); T=np.concatenate([D[k]["t"] for k in A]); G=np.concatenate([out[k][0] for k in A]); W=np.concatenate([out[k][1] for k in A]).astype(float)
    XT=np.concatenate([np.r_[D[k]["t"],np.inf][np.minimum(out[k][2],len(D[k]["t"]))] for k in A]); ok=~np.isnan(F).any(1); ev=np.full(len(T),-1.); P=np.full(len(T),np.nan)
    Q=[np.datetime64("2022-01")+np.timedelta64(3*i,"M") for i in range(20)]
    for q0,q1 in zip(Q,Q[1:]+[Q[-1]+np.timedelta64(3,"M")]):
        a,b=ms(q0),ms(q1); tr=np.flatnonzero(ok&(XT<a)&~np.isnan(G))[::3]; te=np.flatnonzero(ok&(T>=a)&(T<b)); 
        if not len(te): continue
        m,s=F[tr].mean(0),F[tr].std(0)+1e-9; Z=np.c_[np.ones(len(tr)),(F[tr]-m)/s]; y=W[tr]; w=np.zeros(Z.shape[1]); w[0]=np.log(y.mean()/(1-y.mean()))
        for _ in range(6):
            p=1/(1+np.exp(-Z@w)); w+=np.linalg.solve((Z*(p*(1-p))[:,None]).T@Z+np.eye(len(w))*50,Z.T@(y-p)-50*np.r_[0,w[1:]])
        p=1/(1+np.exp(-np.c_[np.ones(len(te)),(F[te]-m)/s]@w)); P[te]=p; gw,gl=G[tr][y==1].mean(),G[tr][y==0].mean(); ev[te]=(p*gw+(1-p)*gl)*cost-1
    n=np.cumsum([0]+[len(D[k]["t"]) for k in A]); te=~np.isnan(P)&~np.isnan(G)&(T>=ms("2024-01-01")); r=np.argsort(np.argsort(P[te])); y=W[te]==1; auc=(r[y].mean()-(y.sum()-1)/2)/(~y).sum()
    return {k:ev[n[i]:n[i+1]]>thr for i,k in enumerate(A)},auc
def train(path):
    """Fit the selected model (TP 5 %, SL 3 %, 96 h) on every finished trade and store it for app.virtual.active."""
    tp,sl,H=BAR[1]; out={k:outcomes(D[k],tp,sl,H) for k in A}
    F=np.vstack([D[k]["F"] for k in A]); G=np.concatenate([out[k][0] for k in A]); W=np.concatenate([out[k][1] for k in A]).astype(float)
    tr=np.flatnonzero(~np.isnan(F).any(1)&~np.isnan(G))[::3]; m,s=F[tr].mean(0),F[tr].std(0)+1e-9; Z=np.c_[np.ones(len(tr)),(F[tr]-m)/s]; y=W[tr]
    w=np.zeros(Z.shape[1]); w[0]=np.log(y.mean()/(1-y.mean()))
    for _ in range(6):
        p=1/(1+np.exp(-Z@w)); w+=np.linalg.solve((Z*(p*(1-p))[:,None]).T@Z+np.eye(len(w))*50,Z.T@(y-p)-50*np.r_[0,w[1:]])
    json.dump(dict(trained_until=str(np.datetime64(int(D["BTC"]["t"][-1]),"ms")),samples=len(tr),target=tp,stop=sl,max_hours=H,
        weights=w.tolist(),mean=m.tolist(),std=s.tolist(),gross_win=float(G[tr][y==1].mean()),gross_other=float(G[tr][y==0].mean())),open(path,"w"),indent=1)
if len(sys.argv)>3 and sys.argv[2]=="train": train(sys.argv[3]); sys.exit()
print("bars",{k:len(D[k]["t"]) for k in A})
rows=[]
for tp,sl,H in BAR:
    out={k:outcomes(D[k],tp,sl,H) for k in A}
    S={n:({k:np.nan_to_num(f(D[k])).astype(bool) for k in A},None) for n,f in SET.items()}
    for thr in(0,.003): S[f"model probabilitas, EV>{thr*100:.1f}%"]=model(out,COST["Ajaib"],thr)
    for n,(s,auc) in S.items():
        a,sh=port(s,out,"2022-01-01","2024-01-01",COST["Ajaib"]); b,s2=port(s,out,"2024-01-01","2026-12-31",COST["Ajaib"]); c,_=port(s,out,"2024-01-01","2026-12-31",COST["Indodax"]); z,_=port(s,out,"2024-01-01","2026-12-31",1.)
        rows.append((sh,f"TP{tp*100:.0f}/SL{sl*100:.0f}/{H}j {n:40s}| pilih {a} Sh{sh:5.2f} | uji {b} Sh{s2:5.2f} | Indodax {c[:6]} | tanpa biaya {z[:6]}"+(f" AUC{auc:.3f}" if auc else "")))
for _,r in sorted(rows,key=lambda z:-z[0]): print(r)
