
import math
from importlib.util import find_spec
import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import ElasticNet, LogisticRegression, Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits
from .market import calendar, instrument_config, next_sessions
from .model_validation import MIN_REVIEW, interval_bounds, price_gate, probability_gate, recent_matured
from .research_candidates import available_candidates, candidate_predictions, garch_volatility

VERSION='1.0.6-pit'
HORIZONS=(1,3,5,20)
NAMES={'M00':'随机游走','M01':'量价 · Elastic Net','M02':'市场联动 · Ridge','M04-T':'梯度提升树','M04-F':'校准权重融合'}
SIGNALS=[
 ('fundamental','基本面','待对接','缺少点时财报数值及修订记录'),
 ('technical','量价因子','已计算','动量 · 反转 · 振幅 · 波动 · 相对成交量'),
 ('event','事件驱动','待对接','未获得可信的历史事件和首次可用时刻'),
 ('macro','宏观政策','部分覆盖','只使用同市场指数；不推断政策因果'),
 ('statistics','数学统计','已计算','Elastic Net、Logistic、波动缩放经验区间'),
 ('ml','机器学习','已计算','浅层梯度提升树；单标的样本外对照')]
def fmat(b,benchmark,session_index):
    x=np.asarray([row[1:] for row in b],float)
    a=np.log(x[:,5]); v=np.log(x[:,4]); r=np.diff(a,prepend=a[0])
    benchmark=[row for row in benchmark if row[0] in session_index]
    byday={row[0]:j for j,row in enumerate(benchmark)}
    benchmark_order=[session_index[row[0]] for row in benchmark]
    ba=np.log(np.asarray([row[6] for row in benchmark],float))
    feats=np.full((len(b),12),np.nan)
    for i in range(60,len(b)):
        feats[i,:9]=[a[i]-a[i-k] for k in (1,5,20,60)]+[
            r[i-19:i+1].std(),r[i-4:i+1].std(),v[i]-v[i-19:i+1].mean(),
            np.log(x[i,1]/x[i,2]),np.log(x[i,3]/x[i,0])]
        j=byday.get(b[i][0],-1)
        for pos,k in enumerate((1,5,20),9):
            if j>=k and benchmark_order[j]-benchmark_order[j-k]==k:
                feats[i,pos]=ba[j]-ba[j-k]
    return a,feats
def reg(code):
    if code=='M01': return make_pipeline(StandardScaler(),ElasticNet(alpha=.0005,l1_ratio=.2,max_iter=2500))
    if code=='M02': return make_pipeline(StandardScaler(),Ridge(alpha=30))
    return HistGradientBoostingRegressor(max_iter=62,max_leaf_nodes=7,min_samples_leaf=28,learning_rate=.06,l2_regularization=2,random_state=18)
def fit_predict(x,y,tr,indices,codes,h,candidate_context=None):
    ans={'M00':np.zeros(len(indices))}
    market_features=x[:,9:12]
    for key in codes:
        if key=='M00': continue
        if key in ('M05-LGB','M05-CB'):
            dates,peer=candidate_context
            ans[key]=candidate_predictions(key,np.c_[x[:,:9],x[:,12:]],y,tr,indices,dates,peer)
            continue
        # Select the tree's feature schema from training data only. HistGradientBoosting
        # supports missing values at inference; later rows must not select today's schema.
        end=9 if key=='M01' else (12 if key=='M02' or np.isfinite(market_features[tr]).all() else 9)
        if key=='M02':
            sub=tr[np.isfinite(market_features[tr]).all(axis=1)]
            z=np.full(len(indices),np.nan)
            ok=np.isfinite(market_features[indices]).all(axis=1)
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

def prepare_peers(research,h,width):
    batches=[]
    for symbol,bars in research['peer_rows']:
        cal=calendar(instrument_config(symbol))
        sessions={day.date().isoformat():i for i,day in enumerate(cal.sessions_in_range(bars[0][0],bars[-1][0]))}
        dates=np.asarray([row[0] for row in bars])
        order=np.asarray([sessions[day] for day in dates])
        price,x=fmat(bars,[],sessions)
        i=np.arange(60,len(bars)-h)
        i=i[(order[i+h]-order[i]==h)&(order[i]-order[i-60]==60)]
        if research.get('training_end'):
            i=i[dates[i+h]<=research['training_end']]
        if len(i):
            batches.append((np.c_[x[i,:9],np.full((len(i),width),np.nan)],price[i+h]-price[i],dates[i+h]))
    return tuple(np.concatenate(parts) for parts in zip(*batches)) if batches else None


def risk_experiment(log_prices,y,ci,test,blend,h):
    if find_spec('arch') is None:
        return {'status':'dependency_unavailable'}
    scale=np.full(len(y),np.nan)
    lower=[]; upper=[]
    for part in (ci,test):
        for offset in range(0,len(part),24):
            idx=part[offset:offset+24]
            try: scale[idx]=garch_volatility(log_prices,idx,h)
            except (ValueError,ArithmeticError,RuntimeError,ImportError,OSError): pass
            if part is ci:
                continue
            known=recent_matured(np.r_[ci,test[:offset]],idx[0],h)
            known=known[np.isfinite(scale[known])]
            if len(known)>=28:
                lo,hi=interval_bounds(y,blend,scale,known,blend[idx],scale[idx])
            else:
                lo=hi=np.full(len(idx),np.nan)
            lower.extend(lo); upper.extend(hi)
    lower=np.asarray(lower); upper=np.asarray(upper)
    ok=np.isfinite(lower)&np.isfinite(upper)
    if not any(ok):
        return {'status':'coverage_insufficient'}
    return {'status':'research_only','n':int(ok.sum()),'interval_coverage':float(np.mean((y[test][ok]>=lower[ok])&(y[test][ok]<=upper[ok]))),
            'interval_width':float(np.mean(upper[ok]-lower[ok]))}


def study(symbol,b,bm,h,research=None,*,training_end=None):
    with threadpool_limits(limits=2):
        return _study(symbol,b,bm,h,research,training_end)
def _study(symbol,b,bm,h,research=None,training_end=None):
    n=len(b)
    if n<330+3*h: raise ValueError('研究至少需要 %d 条合格历史日线'%(330+3*h))
    c=instrument_config(symbol); cal=calendar(c)
    start=min(b[0][0],bm[0][0]) if bm else b[0][0]
    dates=cal.sessions_in_range(start,b[-1][0]); ix={x.date().isoformat():i for i,x in enumerate(dates)}
    order=np.asarray([ix[x[0]] for x in b])
    a,x=fmat(b,bm,ix); y=np.full(n,np.nan)
    price=np.array([row[4] for row in b])
    for i in range(60,n-h):
        if order[i+h]-order[i]==h and order[i]-order[i-60]==60:
            y[i]=a[i+h]-a[i]
    day_labels=np.asarray([row[0] for row in b])
    development_n=int(np.searchsorted(day_labels,training_end,side='right')) if training_end else n
    usable=np.flatnonzero(np.isfinite(y))
    usable=usable[usable+h<development_n]
    first=int(development_n*.56); final=int(development_n*.77)
    recipe=research.get('recipe') if research else None
    matrix=research['matrix'].copy() if research else None
    if recipe:
        aligned_days=usable[np.isfinite(matrix[usable,5])]
        if len(aligned_days)>=86+2*h:
            first=aligned_days[max(30+h,int(len(aligned_days)*.42))]
            final=aligned_days[max(58+2*h,int(len(aligned_days)*.66))]
        elif recipe['mode']=='verified-ai':
            raise ValueError('尚未积累足够真实盘前冻结并审核的 AI 样本。')
    train=usable[usable+h<first]
    ci=usable[(usable>=first)&(usable+h<final)]
    test=usable[usable>=final]
    if min(len(train),len(ci),len(test))<28 or len(train)<100:
        raise ValueError('连续交易日不足，时间分割后无法可靠训练、校准和留出回测')
    codes=['M00','M01','M02','M04-T']
    candidate_context=None
    candidate_names={}
    if research is not None:
        if research['manifest']['mode']=='verified-ai' and (np.isfinite(matrix[train,-1]).sum()<30 or
                np.isfinite(matrix[ci,-1]).sum()<28):
            raise ValueError('审核通过且按时点可用的 AI 情报样本不足，暂不生成对照成绩。')
        if recipe:
            # A feature absent throughout fitting cannot appear only in the live input.
            matrix[:,~np.isfinite(matrix[train]).any(axis=0)]=np.nan
        x=np.c_[x,matrix]
        candidate_names=available_candidates()
        if research.get('allowed_models') is not None:
            candidate_names={key:name for key,name in candidate_names.items() if key in research['allowed_models']}
            codes=['M00']
        if not candidate_names:
            raise ValueError('请先安装 requirements-research.txt 中的候选模型依赖。')
        codes.extend(candidate_names)
        candidate_context=day_labels,prepare_peers({**research,'training_end':training_end},h,matrix.shape[1])
    cp,cprob,cbase=fit_predict(x,y,train,ci,codes,h,candidate_context)
    loss={k:float(np.mean(abs(cp[k]-y[ci]))) for k in codes if np.isfinite(cp[k]).all()}
    scale=np.maximum(x[:,4]*np.sqrt(h),.003)
    forecasts={code:np.full(n,np.nan) for code in codes}
    raw=np.full(n,np.nan); historical_base=np.full(n,np.nan); blend=np.full(n,np.nan)
    regime=(x[:,4]>np.median(x[train,4])*1.35).astype(int)*3+np.select([x[:,2]>.04,x[:,2]<-.04],[2,0],default=1)
    use_regime=bool(recipe and recipe['market_state'])
    shadow_code=recipe['model'] if recipe else None
    shadow_fraction=recipe['weights'][shadow_code] if recipe else None
    shadow=np.full(n,np.nan)
    shadow_lo=[]; shadow_hi=[]
    for code in codes:
        forecasts[code][ci]=cp[code]
    raw[ci]=cprob; historical_base[ci]=cbase
    weights,price_states=price_gate(loss,forecasts,y,np.empty(0,dtype=int))
    blend[ci]=fused(cp,weights)
    if recipe:
        shadow[ci]=cp[shadow_code]*shadow_fraction
    probs=[]; lo=[]; hi=[]; base_lo=[]; base_hi=[]; gates=[]
    for offset in range(0,len(test),24):
        idx=test[offset:offset+24]; tr=usable[usable+h<idx[0]]
        known=recent_matured(np.r_[ci,test[:offset]],idx[0],h)
        recent=recent_matured(test[:offset],idx[0],h,96)
        if use_regime:
            same_state=recent[regime[recent]==regime[idx[0]]]
            if len(same_state)>=MIN_REVIEW:
                recent=same_state
        weights,price_states=price_gate(loss,forecasts,y,recent)
        predictions,prob,hist=fit_predict(x,y,tr,idx,codes,h,candidate_context)
        probability,probability_state=probability_gate(y,raw,historical_base,known,h,prob,hist)
        center=fused(predictions,weights)
        lower,upper=interval_bounds(y,blend,scale,known,center,scale[idx])
        reference_lower,reference_upper=interval_bounds(y,forecasts['M00'],scale,known,predictions['M00'],scale[idx])
        if recipe:
            shadow[idx]=predictions[shadow_code]*shadow_fraction
            if np.isfinite(shadow[known]).sum()>=MIN_REVIEW:
                s_lo,s_hi=interval_bounds(y,shadow,scale,known,shadow[idx],scale[idx])
            else:
                s_lo=s_hi=np.full(len(idx),np.nan)
            shadow_lo.extend(s_lo); shadow_hi.extend(s_hi)
        lo.extend(lower); hi.extend(upper); base_lo.extend(reference_lower); base_hi.extend(reference_upper)
        probs.extend(probability)
        gates.append(dict(anchor=b[idx[0]][0],price=price_states,weights=weights,probability=probability_state,
                          market_state=int(regime[idx[0]]) if use_regime else None,review_n=len(recent)))
        for code in codes:
            forecasts[code][idx]=predictions[code]
        raw[idx]=prob; historical_base[idx]=hist; blend[idx]=center
    p={code: v[test] for code,v in forecasts.items()}
    p['M04-F']=blend[test]
    metrics={k:calc_metrics(y[test],v,price[test]) for k,v in p.items()}
    metrics['M04-F']=calc_metrics(y[test],p['M04-F'],price[test],np.asarray(probs),np.asarray(lo),np.asarray(hi))
    metrics['M00']=calc_metrics(y[test],p['M00'],price[test],historical_base[test],np.asarray(base_lo),np.asarray(base_hi))
    clean=order[-1]-order[-61]==60
    targets=next_sessions(c,b[-1][0],h)
    snapshot=None
    if clean and len(targets)==h:
        pl,pr,baseline=fit_predict(x,y,usable,np.asarray([n-1]),codes,h,candidate_context)
        recent=recent_matured(test,n-1,h,96)
        if use_regime:
            same_state=recent[regime[recent]==regime[-1]]
            if len(same_state)>=MIN_REVIEW:
                recent=same_state
        weights,price_states=price_gate(loss,forecasts,y,recent)
        known=recent_matured(np.r_[ci,test],n-1,h)
        prob,probability_state=probability_gate(y,raw,historical_base,known,h,pr,baseline)
        center=fused(pl,weights)
        low,high=interval_bounds(y,blend,scale,known,center,scale[-1])
        reference_lo,reference_hi=interval_bounds(y,forecasts['M00'],scale,known,np.zeros(1),scale[-1])
        ret=float(center[0]); anchor=float(price[-1])
        snapshot=dict(as_of=b[-1][0],target=targets[-1],return_log=ret,price=anchor*math.exp(ret),anchor=anchor,
            probability=float(prob[0]),baseline_probability=baseline,lo=anchor*math.exp(low[0]),hi=anchor*math.exp(high[0]),
            probability_gate=probability_state,price_gate=price_states,
            weights=weights,
            m00=dict(return_log=0.,price=anchor,probability=baseline,
                     lo=anchor*math.exp(reference_lo[0]),hi=anchor*math.exp(reference_hi[0])),
            model_returns={k:loc(v[0]) for k,v in pl.items()},
            regime=('高波动' if x[-1,4]>np.median(x[train,4])*1.35 else '常态波动')+' / '+('偏强' if x[-1,2]>.04 else '偏弱' if x[-1,2]<-.04 else '区间'))
        if recipe and np.isfinite(pl[shadow_code][0]) and np.isfinite(shadow[known]).sum()>=MIN_REVIEW:
            alternative=pl[shadow_code]*shadow_fraction
            s_lo,s_hi=interval_bounds(y,shadow,scale,known,alternative,scale[-1])
            snapshot['candidate_shadow']=dict(as_of=b[-1][0],target=targets[-1],return_log=float(alternative[0]),
                price=anchor*math.exp(alternative[0]),anchor=anchor,probability=float(prob[0]),
                lo=anchor*math.exp(s_lo[0]),hi=anchor*math.exp(s_hi[0]),
                weights=recipe['weights'],recipe=recipe['fingerprint'])
    final_base=metrics['M00']['mae']; final_model=metrics['M04-F']['mae']; improvement=(final_base-final_model)/max(final_base,1e-9)
    # One retrospective holdout is not production approval.
    signals=[dict(id=k,name=n,state=('待对接' if k=='macro' and not len(bm) else s),method=('缺少同市场指数' if k=='macro' and not len(bm) else d)) for k,n,s,d in SIGNALS]
    points=[dict(anchor=b[i][0],date=b[i+h][0],actual=float(y[i]),estimate=float(p['M04-F'][j]),lo=float(lo[j]),hi=float(hi[j]),probability=float(probs[j])) for j,i in enumerate(test)]
    benchmark_days={row[0] for row in bm}
    overlap=[row[0] for row in b if not bm or row[0]>=bm[0][0]]
    quality=dict(aligned_missing=sum(day not in benchmark_days for day in overlap),
                 lookback20_missing=int(np.count_nonzero(~np.isfinite(x[60:,11]))),
                 benchmark_last=bm[-1][0] if bm else None)
    if research is not None and research['manifest']['mode']=='verified-ai' and np.isfinite(matrix[test,-1]).sum()<28:
        raise ValueError('审核通过的 AI 情报在留出期覆盖不足，暂不发布对照成绩。')
    status='参考线持平' if all(item['weights']=={'M00':1.} for item in gates) else '留出改善 · 仍属研究' if improvement>.01 else '未优于基准'
    detail={} if research is None else dict(mode='market-state' if use_regime else research['manifest']['mode'],
        feature_coverage={key:int(np.isfinite(matrix[:,i]).sum()) for i,key in enumerate(research['coverage'])},
        research_manifest=research['manifest'],research_hash=research['fingerprint'],
        risk_candidate={'status':'separate_research'} if recipe else risk_experiment(a,y,ci,test,blend,h))
    if recipe:
        metrics['fixed_candidate']=calc_metrics(y[test],shadow[test],price[test],np.asarray(probs),np.asarray(shadow_lo),np.asarray(shadow_hi))
        detail.update(recipe=recipe,training_end=training_end,cohort=research.get('cohort'),
                      premarket_training_rows=int(np.isfinite(matrix[train,5]).sum()))
    return dict(symbol=symbol,horizon=h,version=VERSION,status=status,
        snapshot=snapshot,metrics=metrics,weights=weights,calibration_losses=loss,signals=signals,names={**NAMES,**candidate_names},
        gate_history=gates,benchmark_quality=quality,
        windows=dict(train=[b[train[0]][0],b[train[-1]][0],len(train)],cal=[b[ci[0]][0],b[ci[-1]][0],len(ci)],test=[b[test[0]][0],b[test[-1]+h][0],len(test)]),
        points=points,improvement=improvement,label='复权对数收益；价格为相同复权收益映射到最近原始收盘的研究参考，不预判未来公司行动',
        guard='只用已成熟标签，按交易日滚动，每 24 个观察重新拟合。校准与留出窗口隔离；多日观察可能重叠。',**detail)

