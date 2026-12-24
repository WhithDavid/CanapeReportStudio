"""Scoped, resumable CLI workflow. No implicit approval, retry or desktop actions."""
from collections import Counter, defaultdict
from pathlib import Path

import batch_jobs as jobs
import opening_plan as op
import project_rules as rules
import project_space as ps
import rule_store as store
import workflow as w


def inventory(space,cfg,root):
    root=root.resolve()
    if not root.is_dir() or root.name.casefold()!=cfg['root'].casefold():
        raise ValueError('数据根目录不匹配')
    path=space/'index'/'inventory.json'
    previous=w.read_json(path) if path.exists() else {}
    items={}
    for item in sorted(root.rglob('*')):
        if item.suffix.lower()!='.mf4' or not item.is_file():
            continue
        file=item.resolve()
        if not file.is_relative_to(root):
            continue
        rel=file.relative_to(root).as_posix()
        info=file.stat()
        stamp=[info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_ino]
        cached=previous.get(rel,{})
        entry=items[rel]=dict(stamp=stamp)
        try:
            entry['cond']=op.condition(file,cfg)
        except ValueError as e:
            entry['issue']=str(e)
        if cached.get('stamp')==stamp and cached.get('sha'):
            entry['sha']=cached['sha']
    w.save_json(path,items)
    return items


def resolve_conditions(cfg,temperature,direction,grade):
    if temperature not in cfg.get('temperatures',{}).values():
        raise ValueError('未知温度，须使用项目配置中的温度值')
    slopes=cfg['slopes']
    label=slopes.get(direction.lower(),direction)
    if label not in slopes.values():
        raise ValueError('坡向不在配置中，未扩大筛选范围')
    grades=[0] if label=='平地' else cfg['grades']
    if grade is not None:
        if grade not in grades:
            raise ValueError('坡度百分比不在配置中')
        grades=[grade]
    return [f'{temperature}℃{label}'+(f'{g}%' if g else '') for g in grades]


def select(space,cfg,root,conditions):
    items=inventory(space,cfg,root)
    paths=[]
    found=set()
    by_content=defaultdict(set)
    for rel,entry in items.items():
        path=root/rel
        if not any(word.lower() in path.name.lower() for word in cfg['filters']):
            continue
        cond=entry.get('cond')
        if not cond:
            continue
        # Index copies across conditions; selection is always checked against the actual bytes.
        if cond in conditions or not entry.get('sha'):
            entry['sha']=w.fingerprint(path)
        by_content[entry['sha']].add(cond)
        if cond in conditions:
            paths.append(path)
            found.add(cond)
    w.save_json(space/'index'/'inventory.json',items)
    if not paths:
        raise ValueError('没有匹配动作日志：'+', '.join(conditions))
    return dict(conditions=conditions,paths=paths,missing=sorted(set(conditions)-found),
                conflicts={sha for sha,labels in by_content.items() if len(labels)>1})


def scan(space,limit,offset):
    root=Path(w.read_json(space/'project.json')['root'])
    items=inventory(space,store.catalog(store.entry(space)),root)
    issues=[dict(file=k,reason=v['issue']) for k,v in items.items() if 'issue' in v]
    return dict(logs=len(items),conditions=len({v['cond'] for v in items.values() if 'cond' in v}),
                index=str(space/'index'/'inventory.json'),unresolved=len(issues),issues=issues[offset:offset+limit])


def run(a):
    space=a.space.resolve()
    project=w.read_json(space/'project.json')
    view=a.view or store.catalog(store.entry(space)).get('sections',{}).get(a.section)
    if not view:
        raise ValueError('章节没有绑定视图，先核实规则')
    cfg=store.read(space,view)
    rules.validate(cfg,view)
    if a.every<1 or (a.execute and (not a.project or not a.project.is_dir())):
        raise ValueError('抽检间隔须为正；实机导出需 --project 指向工程目录')
    if a.out and (not project.get('report') or a.out.exists() or a.out.suffix.lower()!='.docx'):
        raise ValueError('需要绑定模板及未占用的新 .docx 路径')
    if a.word_check and not a.out:
        raise ValueError('--word-check 仅检查本次 --out 生成的草稿')
    conditions=resolve_conditions(cfg,a.temperature,a.direction,a.grade)
    selected=select(space,cfg,Path(project['root']),conditions)
    plan,stats=ps.sync(space,view,white=a.white_preview,selection=selected)
    data=jobs.read(plan)
    ps.current(plan,data)
    rows=data['rows']
    approved=any(r['status'] in (jobs.DONE,jobs.FILLED) for r in rows)
    pending=any(r['status']==jobs.REVIEW for r in rows)
    ready=[i for i,r in enumerate(rows) if r['status']==jobs.READY]
    failed=any(r['status'] in (jobs.FAILED,jobs.RUN,jobs.CHECK) for r in rows)
    submitted=[]
    if a.execute and ready and not failed and not pending:
        selected_ids=ready if approved else ready[:1]
        try:
            data=jobs.export(plan,a.project.resolve(),selected_ids)
            rows=data['rows']
            submitted=[i+1 for i in selected_ids]
        finally:
            ps.remember(plan,jobs.read(plan))
    queue=ps.queue(plan,data,a.every)
    issues=[dict(cond=cond,reason='未找到日志') for cond in selected['missing']]
    if selected['missing'] and not stats['resumed']:
        ps.note(space,'issue',f'{plan.parent.name} 缺少日志：'+', '.join(selected['missing']))
    issues.extend(item for item in queue if item['kind']=='issue')
    samples=[item for item in queue if item['kind']!='issue']
    result=dict(plan=str(plan),view=view,white_preview=a.white_preview,**stats,
                matched=len(selected['paths']),submitted=len(submitted),
                issues=len(issues),exceptions=issues[a.offset:a.offset+a.limit],
                sample_count=len(samples),sample_ids=[item['id'] for item in samples[a.offset:a.offset+a.limit]])
    if issues:
        result.update(ok=False,next='check_issues')
    elif any(r['status']==jobs.REVIEW for r in rows):
        result['next']='review_batch' if approved else 'confirm_sample'
    elif any(r['status']==jobs.READY for r in rows):
        result['next']='export_batch' if approved else 'export_sample'
    elif a.out:
        data,message=jobs.insert(plan,Path(project['report']),a.out)
        ps.remember(plan,data)
        rows=data['rows']
        missing=[i for i,r in enumerate(rows,1) if r['status']!=jobs.FILLED or r.get('detail')!=str(a.out)]
        result.update(ok=not missing,next='check_slots' if missing else 'done',message=message,
                      output=str(a.out.resolve()) if a.out.exists() else None)
        if missing:
            ps.note(space,'issue',f'{plan.parent.name} 插图跳过：{missing}')
        elif a.word_check:
            import word_check
            result['layout']=word_check.inspect(a.out,rows)
            if result['layout']['status']!='passed':
                result.update(ok=False,next='manual_layout')
                ps.note(space,'issue',f'{plan.parent.name} 排版待复核：{result["layout"]}')
    else:
        result['next']='done' if all(r['status']==jobs.FILLED for r in rows) else 'insert'
    result['counts']=dict(Counter(r['status'] for r in rows))
    return result
