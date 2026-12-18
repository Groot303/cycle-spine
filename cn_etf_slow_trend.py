"""Two equal-budget sleeves. All decisions for an opening use the prior close."""
from collections import Counter
from math import log, floor
from statistics import mean, stdev
from cn_real_fill_sim import RetailAccountProfile

NAME = "V2_ETF_RISK_PARITY_TREND"
BOND = "sh511010"
DEFENSE = ("sh518880","sh510880",BOND)
ATTACK = ("sh510300","sz159915","sh512100","sh513100","sh518880","sh510880")


def indicators(values):
    returns = [log(b/a) for a,b in zip(values[-21:-1],values[-20:])]
    return (log(values[-1]/values[-41])/max(stdev(returns),1e-8),
            values[-1]>mean(values[-20:]),values[-1]>mean(values[-60:]))


def targets(features):
    safe = [c for c in DEFENSE if features[c][2]]
    risk = [c for c in ATTACK if all(features[c][1:]) and features[c][0]>0]
    defense = max(safe,key=lambda c:features[c][0]) if safe else BOND
    return defense,max(risk,key=lambda c:features[c][0]) if risk else BOND


def simulate(days,frames,period,mode):
    from cn_walkforward_lab import metrics
    fee=RetailAccountProfile(min_commission=5 if mode in ("retail","stress_25bps") else 0,
        commission_rate=0 if mode=="theory" else .00025,stamp_duty_sell=0).fee
    slip={"theory":0,"stress_25bps":.0025}.get(mode,.001)
    cash=13751.15
    equity=[cash]
    idle=[]
    curve=[]
    closed=[]
    held={}
    prev=(None,None)
    attack_basis=None
    fees=0
    for i,day in enumerate(days):
        if not period[0]<=day<=period[1]:
            continue
        prior=days[i-1]
        desired=prev
        if i>=60 and i%15==0:
            features={c:indicators([frames[c][d]["qfq"][1] for d in days[i-60:i]]) for c in (*ATTACK,BOND)}
            desired=targets(features)
        elif attack_basis and prev[1]!=BOND:
            series=[frames[prev[1]][d]["qfq"][1] for d in days[i-60:i]]
            if series[-1]<mean(series) and series[-1]<attack_basis*.94:
                desired=(prev[0],BOND)
        for c,pos in held.items():
            r=frames[c]
            # Carry ex-date total return as a cash equivalent; keep units in whole lots.
            reference=r[day][""][0]*r[prior]["qfq"][1]/r[day]["qfq"][0]
            dividend=r[prior][""][1]-reference
            if abs(dividend)>max(.002,r[prior][""][1]*.001):
                cash+=pos[0]*dividend
                pos[1]-=pos[0]*dividend
        if desired!=prev:
            counts=Counter(desired)
            previous=Counter(prev)
            value=cash+sum(qty*frames[c][day][""][0] for c,(qty,_) in held.items())
            for c in sorted(set(held)|set(desired),key=lambda c:counts[c]-previous[c]):
                if counts[c]==previous[c]:
                    continue
                opening=frames[c][day][""][0]
                buy=counts[c]>previous[c]
                px=round(opening*(1+slip if buy else 1-slip),3)
                qty,cost=held.get(c,(0,0))
                budget=value*counts[c]/2
                target=max(0,floor((budget-fee(budget))/(px*100))*100)
                delta=target-qty
                if buy:
                    delta=min(delta,max(0,floor((cash-fee(cash))/(px*100))*100))
                if not delta or (delta>0)!=buy:
                    continue
                charge=fee(abs(delta)*px)
                fees+=charge
                cash-=delta*px+charge
                if delta<0:
                    closed.append(-delta*(px-cost/qty)-charge)
                    cost*=target/qty
                else:
                    cost+=delta*px+charge
                if qty+delta:
                    held[c]=[qty+delta,cost]
                else:
                    held.pop(c,None)
            if desired[1]!=prev[1]:
                attack_basis=frames[desired[1]][day]["qfq"][0]*(1+slip) if desired[1] in held else None
            prev=desired
        idle.append(cash)
        equity.append(cash+sum(qty*frames[c][day][""][1] for c,(qty,_) in held.items()))
        curve.append([day,round(equity[-1],2)])
    return dict(**metrics(equity,closed,idle),fees=round(fees,2),curve=curve)
