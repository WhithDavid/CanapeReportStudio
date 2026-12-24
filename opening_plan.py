"""Shared motion detection, task planning and duplicate-source checks."""
from pathlib import Path
from collections import defaultdict
import math
import re
import workflow as w

import project_rules as rules
from project_rules import DEFAULT

# v0.2 GUI and legacy callers use the bundled project.
VIEWS = {k:tuple(r['signals']) for k,r in DEFAULT['views'].items()}
STATE,ANGLE,IMU,SPEED = VIEWS['timing']


def condition(path,cfg=DEFAULT):
    parts = [s.lower() for s in Path(path).parts]
    rules.source_check(path,cfg)
    root=cfg['root'].lower()
    tail = '/'.join(parts[parts.index(root)+1:])
    if 'temperatures' not in cfg:
        return Path(path).stem
    temps = {v for k,v in cfg['temperatures'].items() if k in parts}
    slopes = {v for k,v in cfg['slopes'].items() if k in tail}
    if len(temps)!=1 or len(slopes)!=1:
        raise ValueError('温度或坡向缺失/冲突')
    direction = slopes.pop()
    grades = set(re.findall(r'(?<!\d)(\d+)percent',tail))
    if direction == '平地' and not grades:
        return f'{temps.pop()}℃平地'
    if direction == '平地' or len(grades)!=1 or not grades <= set(map(str,cfg['grades'])):
        raise ValueError('需明确的坡度百分比')
    return f'{temps.pop()}℃{direction}{grades.pop()}%'


def window(t1,t2,lo,hi,cfg=DEFAULT):
    if not all(math.isfinite(t) for t in (lo,t1,t2,hi)) or not lo <= t1 < t2 <= hi:
        raise ValueError('双游标超出共用记录时间')
    dt = t2-t1
    pad=cfg['window']
    width = min(hi-lo,max(dt+pad['before']+pad['after'],2*dt+pad['center_margin']))
    start = max(lo,min(t1-pad['before'],hi-width))
    return dict(id='open',start=start,end=min(start+width,hi),cursor=t1,difference=t2)


def channels(mdf, view,cfg=DEFAULT):
    import numpy as np
    result = {}
    for key in cfg['views'][view]['signals']:
        for suffix in cfg['suffixes']:
            name=key+suffix
            matches = mdf.whereis(name)
            if len(matches)>1:
                raise ValueError('通道重名：'+name)
            if matches:
                break
        else:
            raise ValueError('缺少信号：'+key)
        g,i = matches[0]
        sig = mdf.get(group=g,index=i,raw=True).physical(ignore_value2text_conversions=True)
        if (len(sig.timestamps)<2 or not np.all(np.isfinite(sig.timestamps))
                or np.any(np.diff(sig.timestamps)<=0) or sig.samples.dtype.kind not in 'biuf'):
            raise ValueError('时间轴或信号无效：'+name)
        result[key] = (name,sig)
    return result


def events(data, view,cfg=DEFAULT):
    import numpy as np
    rule=cfg['views'][view]
    duration,gap=rule['hold'],rule['max_gap']
    s,a = data[rule['state']][1],data[rule['position']][1]
    st,t = s.samples,s.timestamps
    cuts = np.r_[0, np.flatnonzero(st[1:]!=st[:-1])+1, len(st)]
    lo = max(0.,max(float(sig.timestamps[0]) for _,sig in data.values()))
    hi = min(float(sig.timestamps[-1]) for _,sig in data.values())
    for k in range(1,len(cuts)-2):
        i = cuts[k]
        if st[i]!=rule['start'] or st[i-1] not in rule['prior']:
            continue
        j = k+1
        if st[cuts[j]] in rule['via']:
            j += 1
        if j>=len(cuts)-1 or st[cuts[j]] not in rule['end']:
            continue
        t1 = float(t[i-1 if rule['blue']=='previous' else i])
        t2 = float(t[cuts[j]])
        if t1<lo or t2+duration>hi or (cuts[j+1]<len(t) and t[cuts[j+1]]<t2+duration):
            continue
        def clean(sig):
            left = max(0,np.searchsorted(sig.timestamps,t1,'right')-1)
            right = np.searchsorted(sig.timestamps,t2+duration,'right')
            ts = sig.timestamps[left:right]
            return (len(ts)>1 and ts[0]<=t1 and ts[-1]>=t2+duration-gap and
                    np.max(np.diff(ts))<gap and np.isfinite(sig.samples[left:right]).all() and
                    (sig.invalidation_bits is None or not np.any(sig.invalidation_bits[left:right])))
        if not all(clean(sig) for _,sig in data.values()):
            continue
        ts = a.timestamps
        y = a.samples.astype(float)
        begin,finish = np.searchsorted(ts,[t1,t2],'right')-1
        at_end = float(y[finish])
        hold = y[finish+1:np.searchsorted(ts,t2+duration,'right')]
        if not len(hold) or abs(y[begin])>rule['max_start'] or np.ptp(hold)>rule['max_drift'] or np.max(y[begin:finish+1])>at_end+rule['max_overshoot']:
            continue
        stable = float(np.median(hold))
        target = min(rule['targets'],key=lambda v:abs(v-stable))
        yield dict(angle=target,t1=t1,t2=t2,end_deg=at_end,stable_deg=stable,
                   end_state=int(st[cuts[j]]),segment=window(t1,t2,lo,hi,cfg))


def inspect(path,view,requests=None,cfg=DEFAULT):
    from asammdf import MDF
    rule=cfg['views'][view]
    cond = condition(path,cfg)
    digest = w.fingerprint(path)
    with MDF(path) as mdf:
        data = channels(mdf,view,cfg)
        motions = list(events(data,view,cfg))
    rows = []
    for req in requests if requests is not None else [{'angle':n} for n in rule['targets']]:
        angle = req['angle']
        row = dict(file=str(path),cond=cond,angle=angle,view=view,sha256=digest,
                   signals=[name for name,_ in data.values()])
        rows.append(row)
        matches = [m for m in motions if m['angle']==angle]
        if requests is not None:
            matches = [m for m in matches if all(abs(m[key]-float(req[key]))<=.001 for key in ('t1','t2'))]
        if not matches:
            row['issue']='缺完整动作或游标与实测不符'
            continue
        row.update(matches[-1])
        if any(abs(row[k]-angle)>rule['tolerance'] for k in ('end_deg','stable_deg')):
            row['issue']=f"终点或停稳角度超出 ±{rule['tolerance']}°"
    return rows


def create(root,view,source_plan=None,progress=lambda text:None,cfg=DEFAULT):
    root = Path(root).resolve()
    rule=rules.validate(cfg,view)
    door=cfg['root'].lower()
    if root.name.lower()!=door or not root.is_dir():
        raise ValueError('请选择目录 '+cfg['root'])
    if rule['detector']=='intervals':
        return deduplicate(rules.intervals(root,view,source_plan,cfg,progress))
    rows, groups = [],defaultdict(list)
    if source_plan:
        raw = w.read_json(source_plan)
        if not isinstance(raw,list) or not raw:
            raise ValueError('导入需要同事版 JSON 数组；已生成的任务请用“打开批次”')
        for it in raw:
            try:
                rel = Path(it.get('rel') or it['file'])
                if rel.is_absolute():
                    pieces = [p.lower() for p in rel.parts]
                    if door not in pieces:
                        raise ValueError('拒绝非本项目来源')
                    rel = Path(*rel.parts[pieces.index(door)+1:])
                path = (root/rel).resolve()
                if not path.is_relative_to(root) or path.suffix.lower()!='.mf4':
                    raise ValueError('路径不在项目根目录')
                if any(k in str(it.get('file','')).lower() for k in ('ppod','dpod','rpod','lpod') if k!=door):
                    raise ValueError('来源车门冲突')
                if condition(path,cfg)!=it['cond'] or it['angle'] not in rule['targets']:
                    raise ValueError('工况与文件路径或目标角度不符')
                groups[path].append(it)
            except (ValueError,KeyError,TypeError) as exc:
                rows.append(dict(cond=it.get('cond','?'),angle=it.get('angle','?'),file=str(it.get('file','')),issue=str(exc)))
    else:
        for p in sorted(root.rglob('*.mf4')):
            if any(word.lower() in p.name.lower() for word in cfg['filters']) and p.resolve().is_relative_to(root):
                groups[p.resolve()] = None
    seen = {}
    for i,(path,requests) in enumerate(groups.items(),1):
        progress(f'解析 {i}/{len(groups)} · {path.name}')
        try:
            found = inspect(path,view,requests,cfg)
            if not found:
                continue
            identity = (found[0]['cond'],found[0]['sha256'])
            if requests is None and identity in seen:
                continue
            seen[identity] = path
            rows.extend(found)
        except Exception as exc:
            for req in requests or [{}]:
                rows.append(dict(cond=req.get('cond','待确认'),angle=req.get('angle','—'),file=str(path),issue=str(exc)))
    if not rows:
        raise ValueError('未找到匹配项目规则的日志')
    return deduplicate(rows)


def deduplicate(rows):
    by_hash,by_target = defaultdict(set),defaultdict(list)
    for row in rows:
        if 'sha256' in row:
            by_hash[row['sha256']].add(row['cond'])
            by_target[row['cond'],row['angle']].append(row)
    for row in rows:
        if 'sha256' in row and len(by_hash[row['sha256']])>1:
            row['issue']='不同工况使用同一文件内容'
        elif not row.get('issue') and len(by_target[row['cond'],row['angle']])>1:
            row['issue']='同一工况角度存在多个来源，请核对'
    return rows
