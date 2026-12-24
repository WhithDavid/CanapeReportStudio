"""Fit native axes without changing values or moving signal timestamps."""
import math
import re
import workflow as w


def validate(rule):
    f=rule['focus']
    names=rule['signals']
    w.validate_profile(dict(signals=names, **style(f)))
    if not 0 < f['margin_fraction'] <= 1 or not 0 <= f['min_margin'] <= 60:
        raise ValueError('特写留白配置无效')
    keys=[]
    for group in f['axes']:
        for name,scale in group['signals'].items():
            if not math.isfinite(scale) or scale<=0:
                raise ValueError('显示比例必须为正数')
            keys.append(name)
        for pair in (group['range'],group.get('reverse_range',group['range'])):
            if len(pair)!=2 or not all(map(math.isfinite,pair)) or not pair[0]<0<pair[1]:
                raise ValueError('特写轴须包含零点')
    if sorted(keys)!=sorted(names):
        raise ValueError('每个信号须且只能配置一次特写轴')


def style(f):
    return {k:f[k] for k in ('paper_mm','legend_width','colors','line_widths') if k in f}


def focus(t1,t2,lo,hi,f):
    pad=max(f['min_margin'],f['margin_fraction']*(t2-t1))
    start,end=max(lo,t1-pad),min(hi,t2+pad)
    seg=dict(id='open',start=start,end=end,cursor=t1,difference=t2)
    # Force CANape to scroll back to the event midpoint when an off-screen seek exists.
    for anchor in (max(.1,lo+.001),hi-.001):
        if lo<=anchor<=hi and (start-anchor>end-start or anchor-end>end-start):
            seg['seek']=anchor
            break
    return seg


def fit(data,row,f):
    import numpy as np
    seg=row['segment']
    limits={}
    stats={}
    for group in f['axes']:
        lo,hi=group.get('reverse_range',group['range']) if row.get('direction')=='close' else group['range']
        if group.get('by_target'):
            lo,hi=lo*row['angle'],hi*row['angle']
        factor=1.
        for key,scale in group['signals'].items():
            name,sig=data[key]
            left=sig.timestamps.searchsorted(seg['start'])
            right=sig.timestamps.searchsorted(seg['end'],'right')
            y=sig.samples[left:right]
            if not len(y) or not np.isfinite(y).all() or (
                    sig.invalidation_bits is not None and sig.invalidation_bits[left:right].any()):
                raise ValueError('留白区间有无效样本：'+name)
            low,high=float(y.min()),float(y.max())
            stats[name]=[low,high]
            factor=max(factor,low*scale/lo*1.03,high*scale/hi*1.03)
        # Expand the entire group together if a peak would be clipped.
        for key,scale in group['signals'].items():
            limits[key]=[lo*factor/scale,hi*factor/scale]
    return dict(ranges=limits,extrema=stats)


def inclination(mdf,cond,cfg,rule):
    import numpy as np
    from opening_plan import resolve_signal
    test=rule['inclination']
    direction,= [key for key in test['directions'] if key in cond]
    grade=re.search(r'(\d+)%$',cond)
    deg=test['degrees'][grade[1] if grade else '0']
    measured={}
    for key,sign in zip(test['signals'],test['directions'][direction],strict=True):
        name,sig=resolve_signal(mdf,key,cfg)
        y=sig.samples.astype(float)
        if not np.isfinite(y).all() or (sig.invalidation_bits is not None and sig.invalidation_bits.any()):
            raise ValueError('倾角无效：'+name)
        measured[name]=float(np.median(y))
        if np.max(np.abs(y-sign*deg))>test['tolerance']:
            raise ValueError(f'{cond} 倾角冲突：{name} 实测 {y.min():.2f}~{y.max():.2f}°，预计 {sign*deg:g}°')
    return measured
