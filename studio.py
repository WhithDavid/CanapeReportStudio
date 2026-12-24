"""Scriptable CanapeReportStudio. Exactly one JSON result on stdout per command."""
import argparse
from collections import Counter
import contextlib
import io
import json
from pathlib import Path
import sys

import batch_jobs as jobs
import opening_plan as op
import project_rules as rules
import workflow as w

VERSION=(w.ROOT/'VERSION').read_text().strip()
COMMANDS=('info','signals','events','analyze','plan','status','prepare','export','verify','approve','insert')


class Parser(argparse.ArgumentParser):
    def error(self,message):
        raise ValueError(message)


def parser():
    root=Parser(description=__doc__,allow_abbrev=False)
    sub=root.add_subparsers(dest='cmd',required=True)
    for name in COMMANDS:
        p=sub.add_parser(name,allow_abbrev=False)
        if name in ('signals','events','analyze'):
            p.add_argument('--file',type=Path,required=True)
        if name=='signals':
            p.add_argument('--filter',default='')
        if name=='events':
            p.add_argument('--signal',required=True)
            p.add_argument('--from',dest='prior',type=float)
            p.add_argument('--to',dest='after',type=float)
        if name=='analyze':
            p.add_argument('--signal',action='append',required=True)
            p.add_argument('--start',type=float)
            p.add_argument('--end',type=float)
        if name=='plan':
            p.add_argument('--config',type=Path,required=True)
            p.add_argument('--view',required=True)
            src=p.add_mutually_exclusive_group(required=True)
            src.add_argument('--root',type=Path)
            src.add_argument('--file',type=Path)
            p.add_argument('--input',type=Path)
            p.add_argument('--out',type=Path,required=True)
        if name in ('status','prepare','export','verify','approve','insert'):
            p.add_argument('--plan',type=Path,required=True)
        if name in ('prepare','export'):
            p.add_argument('--project',type=Path,required=True,help='CANape project directory')
        if name in ('status','verify','prepare','approve','export'):
            group=p.add_mutually_exclusive_group(required=name in ('export','approve'))
            group.add_argument('--ids',help='Comma-separated 1-based task numbers')
            if name=='export':
                group.add_argument('--all',action='store_true')
        if name=='export':
            p.add_argument('--execute',action='store_true',help='Submit to CANape; otherwise prepare only')
        if name=='approve':
            p.add_argument('--reviewed',action='store_true',required=True)
        if name=='insert':
            p.add_argument('--report',type=Path,required=True)
            p.add_argument('--out',type=Path,required=True)
        if name=='status':
            p.add_argument('--issues',action='store_true')
        p.add_argument('--limit',type=int,default=10)
        p.add_argument('--offset',type=int,default=0)
    return root


def page(rows,a):
    return dict(total=len(rows),offset=a.offset,items=rows[a.offset:a.offset+a.limit])


def query(a):
    from asammdf import MDF
    import numpy as np
    if a.file.suffix.lower()!='.mf4' or not a.file.is_file():
        raise ValueError('需要本地 MF4 文件')
    with MDF(a.file) as mdf:
        if a.cmd=='signals':
            rows=[dict(name=c.name,unit=c.unit,group=g,index=i)
                  for g,group in enumerate(mdf.groups) for i,c in enumerate(group.channels)
                  if a.filter.casefold() in c.name.casefold()]
            return page(rows,a)
        result=[]
        for name in ([a.signal] if a.cmd=='events' else a.signal):
            matches=mdf.whereis(name)
            if len(matches)!=1:
                raise ValueError(f'{name}: 匹配到 {len(matches)} 个通道，需唯一通道')
            g,i=matches[0]
            sig=mdf.get(group=g,index=i,raw=True).physical(ignore_value2text_conversions=True)
            t,y=sig.timestamps,sig.samples
            if (not len(t) or y.ndim!=1 or y.dtype.kind not in 'biuf' or
                    not np.isfinite(t).all() or np.any(np.diff(t)<=0)):
                raise ValueError('非数值或时间轴异常：'+name)
            if a.cmd=='events':
                if not np.isfinite(y).all() or (sig.invalidation_bits is not None and np.any(sig.invalidation_bits)):
                    raise ValueError('状态含无效样本')
                mask=y[1:]!=y[:-1]
                if a.prior is not None:mask &= y[:-1]==a.prior
                if a.after is not None:mask &= y[1:]==a.after
                changes=np.flatnonzero(mask)+1
                return dict(total=len(changes),offset=a.offset,items=[
                    dict(time=float(t[j]),previous_time=float(t[j-1]),before=float(y[j-1]),after=float(y[j]))
                    for j in changes[a.offset:a.offset+a.limit]])
            start=t[0] if a.start is None else a.start
            end=t[-1] if a.end is None else a.end
            if not t[0]<=start<end<=t[-1]:
                raise ValueError('选段超出记录范围：'+name)
            lo,hi=int(t.searchsorted(start)),int(t.searchsorted(end,'right'))
            v=y[lo:hi]
            if not len(v) or not np.isfinite(v).all() or (
                    sig.invalidation_bits is not None and np.any(sig.invalidation_bits[lo:hi])):
                raise ValueError('选段无有效数据：'+name)
            result.append(dict(name=name,unit=sig.unit,count=len(v),start=float(t[lo]),end=float(t[hi-1]),
                min=float(v.min()),min_at=float(t[lo+v.argmin()]),max=float(v.max()),max_at=float(t[lo+v.argmax()])))
        return page(result,a)


def summary(plan,data):
    return dict(plan=str(plan),counts=dict(Counter(r['status'] for r in data['rows'])),tasks=len(data['rows']))


def dispatch(a):
    if a.limit<1 or a.offset<0:
        raise ValueError('limit 必须为正数，offset 不得为负')
    if a.cmd=='info':
        return dict(version=VERSION,profiles={p.stem:list(w.read_json(p)['views'])
                    for p in (w.ROOT/'projects').glob('*.json')},commands=COMMANDS)
    if a.cmd in ('signals','events','analyze'):
        return query(a)
    if a.cmd=='plan':
        cfg=w.read_json(a.config)
        rule=rules.validate(cfg,a.view)
        if a.file:
            if a.input or rule['detector']!='motion':
                raise ValueError('--file 仅用于单个 motion 日志，不与 --input 同用')
            path=rules.source_check(a.file,cfg)
            rows=op.inspect(path,a.view,cfg=cfg)
            plan=jobs.save_batch(a.out.resolve(),rows,a.view,cfg['display'],cfg)
        else:
            plan=jobs.new_batch(a.out.resolve(),a.root,a.view,cfg['display'],a.input,cfg=cfg)
        return summary(plan,jobs.read(plan))
    plan=a.plan.resolve()
    data=jobs.read(plan)
    rows=data['rows']
    indices=list(range(len(rows)))
    if getattr(a,'ids',None) is not None:
        indices=list(dict.fromkeys(int(v)-1 for v in a.ids.split(',')))
        if not indices or not all(0<=i<len(rows) for i in indices):
            raise ValueError('无效任务编号，编号从 1 开始')
    if a.cmd=='status':
        items=[]
        for i in indices:
            row=rows[i]
            if a.issues and not (row.get('issue') or row['status'] in (jobs.FAILED,jobs.RUN,jobs.CHECK)):
                continue
            item={k:row[k] for k in ('cond','angle','status','t1','t2','stable_deg','issue','detail') if k in row}
            if row.get('image'):item['image']=str(jobs.picture(plan,row))
            items.append(dict(id=i+1,**item))
        return {**summary(plan,data),**page(items,a)}
    if a.cmd=='verify':
        issues=[]
        for i in indices:
            row=rows[i]
            try:
                if row['status'] not in (jobs.REVIEW,jobs.DONE,jobs.FILLED):
                    raise ValueError(row.get('issue') or row.get('detail') or row['status'])
                if row.get('review_key')!=jobs.review_key(row) or not jobs.valid(plan,row):
                    raise ValueError('清单、图片或源文件已改变')
                jobs.images.check_picture(jobs.picture(plan,row),None,row)
            except Exception as exc:
                issues.append(dict(id=i+1,reason=str(exc)))
        return dict(checked=len(indices),passed=len(indices)-len(issues),issues=page(issues,a),ok=not issues)
    if a.cmd=='approve':
        if any(rows[i]['status']!=jobs.REVIEW for i in indices):
            raise ValueError('只能确认待看图任务')
        return summary(plan,jobs.approve(plan,indices))
    if a.cmd=='insert':
        data,message=jobs.insert(plan,a.report,a.out)
        return dict(**summary(plan,data),message=message,output=str(a.out.resolve()) if a.out.is_file() else None,
                    ok=a.out.is_file())
    project=a.project.resolve()
    if not project.is_dir():
        raise ValueError('CANape 工程目录不存在')
    if a.cmd=='export' and a.execute:
        data=jobs.export(plan,project,indices)
        return dict(**summary(plan,data),executed=True,ok=all(data['rows'][i]['status'] in
                    (jobs.REVIEW,jobs.DONE,jobs.FILLED) for i in indices))
    prepared=[]
    failures=[]
    for i in indices:
        try:
            manifest=jobs.prepare(plan,data,i,project)
            prepared.append(dict(id=i+1,manifest=str(manifest)))
        except Exception as err:
            failures.append(dict(id=i+1,reason=str(err)))
    return dict(executed=False,ok=not failures,prepared=page(prepared,a),issues=page(failures,a))


def main(argv=None):
    try:
        args=parser().parse_args(argv)
        with contextlib.redirect_stdout(io.StringIO()):
            result=dispatch(args)
        payload=dict(ok=True,command=args.cmd)
        payload.update(result)
        line=json.dumps(payload,ensure_ascii=False,allow_nan=False)
    except Exception as exc:
        print(json.dumps(dict(ok=False,error=str(exc),type=type(exc).__name__),ensure_ascii=False))
        return 2
    print(line)
    return 0 if payload['ok'] else 1


if __name__=='__main__':
    sys.exit(main())
