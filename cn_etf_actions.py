"""Infer cash distributions and integer splits from Tencent raw and adjusted bars."""
from statistics import median


def actions(previous, opening, adjusted_open, scale):
    raw_close=previous[""][1]
    adj_close=previous["qfq"][1]
    ratio=(raw_close/opening)*(adjusted_open/adj_close)
    integer=round(ratio) if ratio>=1 else 1/max(1,round(1/ratio))
    split=integer if abs(ratio/integer-1)<.05 else 1
    # Convert the adjusted difference to pre-event units for pre-split history.
    dividend=round((raw_close-scale*adj_close)-(split*opening-scale*adjusted_open),3)
    return split,dividend if dividend>.001*max(1,scale) else 0.


def event_calendar(days,frame):
    events={}
    slopes=[]
    for i,day in enumerate(days):
        bar=frame[day]
        if i:
            scale=median(slopes[-15:]) if slopes else 1
            scale=max(1,round(scale)) if scale>=1 else 1/max(1,round(1/scale))
            split,cash=actions(frame[days[i-1]],bar[""][0],bar["qfq"][0],scale)
            if split!=1 or cash:
                events[day]=(split,cash)
            if split!=1:
                slopes=[]
        change=bar["qfq"][1]-bar["qfq"][0]
        if abs(change)>.002:
            slope=(bar[""][1]-bar[""][0])/change
            if slope>0:
                slopes.append(slope)
    return events
