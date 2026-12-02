
import math
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import ElasticNet, LogisticRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits
from .market import calendar, instrument_config, next_sessions

VERSION='1.0.2-pit'
HORIZONS=(1,3,5,20)
NAMES={'M00':'随机游走','M01':'量价 · Elastic Net','M02':'市场联动 · Ridge','M04-T':'梯度提升树','M04-F':'校准权重融合'}
SIGNALS=[
 ('fundamental','基本面','待对接','缺少点时财报数值及修订记录'),
 ('technical','量价因子','已计算','动量 · 反转 · 振幅 · 波动 · 相对成交量'),
 ('event','事件驱动','待对接','未获得可信的历史事件和首次可用时刻'),
 ('macro','宏观政策','部分覆盖','只使用同市场指数；不推断政策因果'),
 ('statistics','数学统计','已计算','Elastic Net、Logistic、波动缩放经验区间'),
 ('ml','机器学习','已计算','浅层梯度提升树；单标的样本外对照')]
def fmat(b,benchmark):
    x=np.asarray([row[1:] for row in b],float)
    a=np.log(x[:,5]); v=np.log(x[:,4]); r=np.diff(a,prepend=a[0])
    byday={row[0]:i for i,row in enumerate(benchmark)}
    ba=np.log(np.asarray([row[6] for row in benchmark],float))
    feats=np.full((len(b),12),np.nan)
    for i in range(60,len(b)):
        feats[i,:9]=[a[i]-a[i-k] for k in (1,5,20,60)]+[
            r[i-19:i+1].std(),r[i-4:i+1].std(),v[i]-v[i-19:i+1].mean(),
            np.log(x[i,1]/x[i,2]),np.log(x[i,3]/x[i,0])]
        j=byday.get(b[i][0],-1)
        feats[i,9:] = [ba[j]-ba[j-k] for k in (1,5,20)] if j>=20 else [np.nan]*3
    return a,feats
def reg(code):
    if code=='M01': return make_pipeline(StandardScaler(),ElasticNet(alpha=.0005,l1_ratio=.2,max_iter=2500))
    if code=='M02': return make_pipeline(StandardScaler(),Ridge(alpha=30))
    return HistGradientBoostingRegressor(max_iter=62,max_leaf_nodes=7,min_samples_leaf=28,learning_rate=.06,l2_regularization=2,random_state=18)
def fit_predict(x,y,tr,indices,codes,h):
    ans={'M00':np.zeros(len(indices))}
    for key in codes:
        if key=='M00': continue
        # Select the tree's feature schema from training data only. HistGradientBoosting
        # supports missing values at inference; later rows must not select today's schema.
        end=9 if key=='M01' else (12 if key=='M02' or np.isfinite(x[tr,9:]).all() else 9)
        if key=='M02':
            sub=tr[np.isfinite(x[tr,9:]).all(axis=1)]
            z=np.full(len(indices),np.nan)
            ok=np.isfinite(x[indices,9:]).all(axis=1)
            if len(sub)>=110 and any(ok):
                z[ok]=reg(key).fit(x[sub,:end],y[sub]).predict(x[indices[ok],:end])
            ans[key]=z
        else:
            ans[key]=reg(key).fit(x[tr,:end],y[tr]).predict(x[indices,:end])
    label=(y[tr]>0).astype(int)
    freq=(label.sum()+1)/(len(label)+2)
    p=np.repeat(freq,len(indices))
    if len(np.unique(label))>1:
        p=make_pipeline(StandardScaler(),LogisticRegression(C=.15)).fit(x[tr,:9],label).predict_proba(x[indices,:9])[:,1]
    return ans,np.clip(p,.01,.99),float(freq)
def loc(v):
    return float(v) if np.isfinite(v) else None
def fused(p, weights):
    out=np.zeros(len(p['M00'])); norm=np.zeros(len(out))
    for key,w in weights.items():
        ok=np.isfinite(p[key]); out[ok]+=w*p[key][ok]; norm[ok]+=w
    return np.divide(out,norm,out=np.zeros_like(out),where=norm>0)
def calc_metrics(actual,pred,price,probs=None,lo=None,hi=None):
    ok=np.isfinite(actual)&np.isfinite(pred); y=actual[ok]; p=pred[ok]
    if not len(y): return None
    d=p-y
    direction=np.abs(p)>1e-12
    out=dict(n=int(len(y)),mae=float(np.mean(abs(d))),rmse=float(np.sqrt(np.mean(d*d))),
        equivalent_price_mae=float(np.mean(price[ok]*abs(np.exp(y)-np.exp(p)))),
        coverage=float(ok.mean()),direction_coverage=float(direction.mean()),
        direction_accuracy=float(np.mean((p[direction]>0)==(y[direction]>0))) if any(direction) else None)
    if probs is not None:
        t=(y>0).astype(int); pp=probs[ok]
        out.update(brier=float(np.mean((pp-t)**2)),prob_direction=float(np.mean((pp>=.5)==t)),observed_up=float(t.mean()),mean_prob=float(pp.mean()))
    if lo is not None:
        out.update(interval_coverage=float(np.mean((y>=lo[ok])&(y<=hi[ok]))),interval_width=float(np.mean(hi[ok]-lo[ok])))
    return out

def study(symbol,b,bm,h):
    with threadpool_limits(limits=2):
        return _study(symbol,b,bm,h)
def _study(symbol,b,bm,h):
    n=len(b)
    if n<330+3*h: raise ValueError('研究至少需要 %d 条合格历史日线'%(330+3*h))
    c=instrument_config(symbol); cal=calendar(c)
    dates=cal.sessions_in_range(b[0][0],b[-1][0]); ix={x.date().isoformat():i for i,x in enumerate(dates)}
    order=np.asarray([ix[x[0]] for x in b])
    a,x=fmat(b,bm); y=np.full(n,np.nan)
    price=np.array([row[4] for row in b])
    for i in range(60,n-h):
        if order[i+h]-order[i]==h and order[i]-order[i-60]==60:
            y[i]=a[i+h]-a[i]
    usable=np.flatnonzero(np.isfinite(y))
    first=int(n*.56); final=int(n*.77)
    train=usable[usable+h<first]
    ci=usable[(usable>=first)&(usable+h<final)]
    test=usable[usable>=final]
    if min(len(train),len(ci),len(test))<28 or len(train)<100:
        raise ValueError('连续交易日不足，时间分割后无法可靠训练、校准和留出回测')
    codes=['M00','M01','M02','M04-T']
    cp,cprob,cbase=fit_predict(x,y,train,ci,codes,h)
    loss={k:float(np.mean(abs(cp[k]-y[ci]))) for k in codes if np.isfinite(cp[k]).all()}
    base=loss['M00']
    # The committee excludes candidates that did not beat the baseline in calibration.
    eligible=[k for k,v in loss.items() if k!='M00' and v<base*.99]
    weights={'M00':1.}
    if eligible:
        inv={k:1/max(loss[k],1e-8) for k in eligible}
        weights={'M00':.35,**{k:.65*v/sum(inv.values()) for k,v in inv.items()}}
    cr=fused(cp,weights)
    scale=np.maximum(x[:,4]*np.sqrt(h),.003)
    low,high=np.quantile((y[ci]-cr)/scale[ci],[.1,.9])
    prob_cal=None
    if np.unique(y[ci]>0).size>1 and cprob.std()>.001:
        logits=np.log(cprob/(1-cprob)).reshape(-1,1)
        prob_cal=LogisticRegression(C=.5).fit(logits,y[ci]>0)
    def calibrate(p):
        return prob_cal.predict_proba(np.log(p/(1-p)).reshape(-1,1))[:,1] if prob_cal else np.full(len(p),cbase)
    chunks={k:[] for k in codes}; probs=[]; bases=[]; latest=None
    for offset in range(0,len(test),24):
        idx=test[offset:offset+24]; tr=usable[usable+h<idx[0]]
        p,prob,hist=fit_predict(x,y,tr,idx,codes,h)
        for k in codes: chunks[k].extend(p[k])
        probs.extend(calibrate(prob)); bases.extend([hist]*len(idx))
    p={k:np.asarray(v) for k,v in chunks.items()}
    p['M04-F']=fused(p,weights)
    lo=p['M04-F']+low*scale[test]; hi=p['M04-F']+high*scale[test]
    baseline_low,baseline_high=np.quantile((y[ci]-cp['M00'])/scale[ci],[.1,.9])
    metrics={k:calc_metrics(y[test],v,price[test]) for k,v in p.items()}
    metrics['M04-F']=calc_metrics(y[test],p['M04-F'],price[test],np.array(probs),lo,hi)
    metrics['M00']=calc_metrics(y[test],p['M00'],price[test],np.array(bases),
        p['M00']+baseline_low*scale[test],p['M00']+baseline_high*scale[test])
    clean=order[-1]-order[-61]==60
    targets=next_sessions(c,b[-1][0],h)
    snapshot=None
    if clean and len(targets)==h:
        pl,pr,baseline=fit_predict(x,y,usable,np.asarray([n-1]),codes,h)
        ret=float(fused(pl,weights)[0]); anchor=float(price[-1]); vol=scale[-1]
        snapshot=dict(as_of=b[-1][0],target=targets[-1],return_log=ret,price=anchor*math.exp(ret),anchor=anchor,
            probability=float(calibrate(pr)[0]),baseline_probability=baseline,lo=anchor*math.exp(ret+low*vol),hi=anchor*math.exp(ret+high*vol),
            model_returns={k:loc(v[0]) for k,v in pl.items()},
            regime=('高波动' if x[-1,4]>np.median(x[train,4])*1.35 else '常态波动')+' / '+('偏强' if x[-1,2]>.04 else '偏弱' if x[-1,2]<-.04 else '区间'))
    final_base=metrics['M00']['mae']; final_model=metrics['M04-F']['mae']; improvement=(final_base-final_model)/max(final_base,1e-9)
    # One retrospective holdout is not production approval.
    signals=[dict(id=k,name=n,state=('待对接' if k=='macro' and not len(bm) else s),method=('缺少同市场指数' if k=='macro' and not len(bm) else d)) for k,n,s,d in SIGNALS]
    points=[dict(anchor=b[i][0],date=b[i+h][0],actual=float(y[i]),estimate=float(p['M04-F'][j]),lo=float(lo[j]),hi=float(hi[j]),probability=float(probs[j])) for j,i in enumerate(test)]
    return dict(symbol=symbol,horizon=h,version=VERSION,status='参考线持平' if not eligible else '留出改善 · 仍属研究' if improvement>.01 else '未优于基准',
        snapshot=snapshot,metrics=metrics,weights=weights,calibration_losses=loss,signals=signals,names=NAMES,
        windows=dict(train=[b[train[0]][0],b[train[-1]][0],len(train)],cal=[b[ci[0]][0],b[ci[-1]][0],len(ci)],test=[b[test[0]][0],b[test[-1]+h][0],len(test)]),
        points=points,improvement=improvement,label='复权对数收益；价格为相同复权收益映射到最近原始收盘的研究参考，不预判未来公司行动',
        guard='只用已成熟标签，按交易日滚动，每 24 个观察重新拟合。校准与留出窗口隔离；多日观察可能重叠。')

