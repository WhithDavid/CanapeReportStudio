"""Declarative capture recipes. No executable paths, callbacks or scripts in projects."""
import math
from pathlib import Path
import re
import workflow as w
import framing

DEFAULT = w.read_json(w.ROOT/'projects/door.json')


def validate(cfg,view):
    if cfg.get('schema')!=1 or view not in cfg['views']:
        raise ValueError('项目版本或视图不正确，可选：'+', '.join(cfg['views']))
    w.identifier(cfg['id'])
    w.identifier(view)
    rule=cfg['views'][view]
    if rule['detector'] not in ('motion','intervals'):
        raise ValueError('仅支持 motion / intervals')
    names=rule['signals']
    if not isinstance(names,list) or not cfg['suffixes'] or not rule['headings']:
        raise ValueError('请配置 signals、suffixes 和 headings')
    if any(not isinstance(v,str) or any(c in v for c in '\r\n\x00') for v in names+cfg['suffixes']):
        raise ValueError('信号名或后缀无效')
    display=cfg['display']
    if set(display)-{'axis_mode','paper_mm','legend_width','ranges','y_range'}:
        raise ValueError('不支持的 display 设置')
    w.validate_profile(dict(display,signals=names))
    if 'paper_mm' not in display or 'axis_mode' not in display:
        raise ValueError('必须指定 paper_mm 和 axis_mode')
    for k in ('before','after','center_margin'):
        val=cfg['window'][k]
        if not math.isfinite(val) or val<0:
            raise ValueError('窗口留白应为非负秒数')
    if rule['detector']=='motion':
        if 'focus' in rule:
            framing.validate(rule)
        if 'reverse' in rule:
            reverse=rule['reverse']
            if set(reverse)!={'prior','start','via','end','headings'}:
                raise ValueError('反向动作需要 prior/start/via/end/headings')
            combo={**rule,**reverse}
            del combo['reverse']
            validate({**cfg,'views':{view:combo}},view)
        if rule['state'] not in names or rule['position'] not in names or rule['blue'] not in ('previous','entry'):
            raise ValueError('motion 需要状态、位置和蓝游标规则')
        for key in ('prior','via','end','targets'):
            values=rule[key]
            if not isinstance(values,list) or (not values and key!='via') or not all(map(math.isfinite,values)):
                raise ValueError('状态或目标数组错误：'+key)
        if not math.isfinite(rule['start']) or rule['hold']<=rule['max_gap'] or rule['max_gap']<=0:
            raise ValueError('动作状态或采样间隔不正确')
        for k in ('max_start','max_drift','max_overshoot','hold','max_gap','tolerance'):
            if not math.isfinite(rule[k]) or rule[k]<0:
                raise ValueError('检测参数无效：'+k)
    titles(rule,'test',1)
    return rule


def variant(rule,row):
    return {**rule,**rule['reverse']} if row.get('direction')=='close' else rule


def titles(rule,cond,angle):
    label=rule.get('labels',{}).get(str(angle),str(angle)+'°' if rule['detector']=='motion' else str(angle))
    targets=[]
    for template in rule['headings']:
        if '{cond}' not in template or not ('{label}' in template or '{angle}' in template):
            raise ValueError('标题模板须包含 {cond} 和 {label} 或 {angle}')
        targets.append(re.sub(r'\{(angle|label|cond)\}',lambda m:str({'cond':cond,'angle':angle,'label':label}[m[1]]),template))
    return targets


def source_check(path,cfg):
    path=Path(path).resolve()
    parts=[s.lower() for s in path.parts]
    root=cfg['root'].lower()
    if not root or root not in parts or path.suffix.lower()!='.mf4':
        raise ValueError('MF4 路径不属于项目目录 '+cfg['root'])
    if any(k in parts and k!=root for k in ('ppod','dpod','rpod','lpod')):
        raise ValueError('来源车门冲突')
    return path


def interval(path,view,request,cfg):
    """Generic capture of an AI-selected time interval; bounds come from the actual channels."""
    from asammdf import MDF
    from opening_plan import channels,window
    import numpy as np
    rule=cfg['views'][view]
    source=source_check(path,cfg)
    cond=request['cond']
    label=request.get('label',request.get('angle'))
    if any(not isinstance(s,str) or not s.strip() or len(s)>120 for s in (cond,label)):
        raise ValueError('cond 和 label 必须是非空短文本')
    first,last=float(request['t1']),float(request['t2'])
    with MDF(source) as mdf:
        signals=channels(mdf,view,cfg)
        low=max(0.,max(float(sig.timestamps[0]) for _,sig in signals.values()))
        high=min(float(sig.timestamps[-1]) for _,sig in signals.values())
        seg=window(first,last,low,high,cfg)
        for name,sig in signals.values():
            idx=(sig.timestamps>=seg['start'])&(sig.timestamps<=seg['end'])
            if not idx.any() or not np.isfinite(sig.samples[idx]).all() or (
                    sig.invalidation_bits is not None and np.any(sig.invalidation_bits[idx])):
                raise ValueError('选段无有效数据：'+name)
    return dict(file=str(source),cond=cond,angle=label,view=view,sha256=w.fingerprint(source),
                signals=[n for n,_ in signals.values()],t1=first,t2=last,segment=seg)


def intervals(root,view,source_plan,cfg,progress):
    if not source_plan:
        raise ValueError('intervals 需要 --input 时间段清单')
    requests=w.read_json(source_plan)
    if not isinstance(requests,list) or not requests:
        raise ValueError('清单应为非空数组')
    rows=[]
    for i,it in enumerate(requests,1):
        progress(f'{i}/{len(requests)}')
        try:
            path=(root/it['file']).resolve()
            if not path.is_relative_to(root):
                raise ValueError('日志不在指定根目录')
            rows.append(interval(path,view,it,cfg))
        except Exception as error:
            rows.append(dict(file=str(it.get('file','')),cond=it.get('cond','?'),angle=it.get('label','?'),issue=str(error)))
    return rows
