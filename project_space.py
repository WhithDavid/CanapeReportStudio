"""Local project memory and content-indexed planning. Never starts CANape."""
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import shutil

import batch_jobs as jobs
import opening_plan as op
import project_rules as rules
import rule_store as store
import workflow as w

ENGINE=1
FILES={'requirement':'需求记录.md','issue':'问题与解决.md','fix':'问题与解决.md','summary':'项目说明.md'}
LABELS={'requirement':'需求','issue':'问题','fix':'解决','summary':'摘要'}


def key(value):
    return sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False).encode()).hexdigest()


def init(space,config,root,report=None):
    cfg=store.load(config)
    for view in cfg['views']:
        rules.validate(cfg,view)
    root=root.resolve()
    if not root.is_dir() or root.name.casefold()!=cfg['root'].casefold():
        raise ValueError('数据根目录不匹配：'+cfg['root'])
    meta=dict(id=cfg['id'],root=str(root))
    if report:
        if report.suffix.lower()!='.docx':
            raise ValueError('模板应为 docx')
        meta.update(report=str(report.resolve()),report_sha=w.fingerprint(report))
    space.mkdir(parents=True,exist_ok=False)
    for name in ('index','batches','samples','drafts'):
        (space/name).mkdir()
    w.save_json(space/'project.json',meta)
    store.install(space,cfg)
    w.save_json(space/'progress.json',dict(plans={}))
    for file in set(FILES.values()):
        (space/file).write_text('# '+Path(file).stem+' · '+cfg['id']+'\n',encoding='utf-8')
    note(space,'summary','公共规则见 common.json，功能配置见 rules，来源见 project.json。首图先审，正文只插图。')
    return dict(space=str(space),views=list(cfg['views']))


def note(space,kind,text):
    if not (space/'project.json').is_file() or not text.strip():
        raise ValueError('项目未初始化或记录为空')
    stamp=datetime.now().isoformat(timespec='seconds')
    path=space/FILES[kind]
    with path.open('a',encoding='utf-8') as f:
        f.write('\n- '+stamp+' ['+LABELS[kind]+'] '+' '.join(text.splitlines())+'\n')
    return dict(record=str(path))


def brief(space,limit,view=None,section=None):
    meta=w.read_json(space/'project.json')
    path=store.entry(space)
    catalog=store.catalog(path)
    if section is not None:
        view=catalog.get('sections',{}).get(section)
        if not view:
            raise ValueError('未绑定章节：'+section)
    if view:
        cfg=store.load(path,view)
        rules.validate(cfg,view)
        samples=sample_list(space,cfg,view)
        return dict(project=meta['id'],view=view,common=str(path),
                    rule=str(space/'rules'/catalog['rule_files'][view]) if 'rule_files' in catalog else str(path),
                    samples=samples[:limit],sample_count=len(samples))
    index=w.read_json(space/'progress.json')
    logs={}
    for file in sorted(set(FILES.values())):
        lines=(space/file).read_text(encoding='utf-8').splitlines()
        logs[file]=[s for s in lines if s.strip()][-limit:]
    return dict(project=meta,views=store.names(catalog),common=str(path),sections=catalog.get('sections',{}),
                latest=index.get('latest'),history=logs)


def sample_list(space,cfg,view):
    folder=space/'samples'/w.identifier(view)
    manifest=folder/'index.json'
    if not manifest.is_file():
        return []
    items=[]
    for sample in w.read_json(manifest):
        ext=Path(sample['file']).suffix.lower()
        if ext not in ('.jpg','.png','.jpeg'):
            raise ValueError('样图格式不支持')
        path=store.child(folder,sample['file'],ext)
        status=sample['role']
        if not path.is_file() or w.fingerprint(path)!=sample['sha256']:
            status='missing_or_changed'
        elif status=='confirmed' and sample.get('spec')!=spec(cfg,view,sample.get('white_preview',False)):
            status='outdated'
        items.append(dict(path=str(path),status=status,note=sample['note'],
                          white_preview=sample.get('white_preview')))
    return items


def sample(space,view,note_text,reference=None,plan=None,task=None,confirmed=False):
    """Archive a reference or an explicitly confirmed example, never a task approval."""
    from PIL import Image
    cfg=store.read(space,view)
    rules.validate(cfg,view)
    if not note_text.strip():
        raise ValueError('请注明样图用途')
    info=dict(note=note_text,role='reference')
    if plan is not None:
        plan=plan.resolve()
        if not confirmed or reference or location(plan)!=space or not task or task<1:
            raise ValueError('需本项目已审核任务编号及用户确认')
        data=jobs.read(plan)
        current(plan,data)
        if data['view']!=view or task>len(data['rows']):
            raise ValueError('样图任务与功能不匹配')
        row=data['rows'][task-1]
        if not verified(plan,row):
            raise ValueError('未确认的图片不能作为标准图')
        source=jobs.picture(plan,row)
        info.update(role='confirmed',spec=row['spec'],white_preview=data['managed']['white'],
                    batch=plan.parent.name,task=task)
        prefix='白底审核标准' if info['white_preview'] else '正式版式标准'
    else:
        if reference is None or task is not None or confirmed:
            raise ValueError('外部图片只能作为参考')
        source=reference.resolve()
        prefix='版式参考'
    with Image.open(source) as im:
        ext={'PNG':'.png','JPEG':'.jpg'}.get(im.format)
        if not ext:
            raise ValueError('只支持 PNG 和 JPEG')
        im.verify()
    digest=w.fingerprint(source)
    if plan and digest!=row['image_sha']:
        raise ValueError('原图已变化')
    folder=space/'samples'/view
    if folder.resolve()!=folder:
        raise ValueError('样图目录不可重定向')
    folder.mkdir(parents=True,exist_ok=True)
    manifest=folder/'index.json'
    items=w.read_json(manifest) if manifest.exists() else []
    dest=store.child(folder,prefix+'_'+digest[:12]+ext,ext)
    info.update(file=dest.name,sha256=digest)
    if not dest.exists():
        with source.open('rb') as inp,dest.open('xb') as out:
            shutil.copyfileobj(inp,out)
    if w.fingerprint(dest)!=digest:
        raise ValueError('已有样图内容不一致，拒绝覆盖')
    if info not in items:
        w.save_json(manifest,[info,*items])
    return dict(path=str(dest),role=info['role'])


def spec(cfg,view,white):
    # Changing an unrelated view does not invalidate this view.
    active={**cfg,'views':{view:cfg['views'][view]}}
    active.pop('sections',None)  # Routing aliases are not capture settings.
    return key([ENGINE,active,white])


def location(plan):
    return Path(plan).resolve().parents[2]


def validate_plan(plan,data):
    space=location(plan)
    meta=data['managed']
    cfg=data['recipe']
    view=data['view']
    if (meta['spec']!=spec(cfg,view,meta['white']) or
        any(r.get('spec')!=meta['spec'] or r.get('white_preview',False)!=meta['white'] for r in data['rows'])):
        raise ValueError('规范摘要不一致')
    import framing
    display=dict(cfg['display'])
    if 'focus' in cfg['views'][view]:
        display.update(framing.style(cfg['views'][view]['focus']))
    if data['display']!=display or Path(plan).resolve().parents[1]!=space/'batches':
        raise ValueError('版式或项目路径不一致')


def current(plan,data):
    space=location(plan)
    meta=data['managed']
    cfg=store.read(space,data['view'])
    index=w.read_json(space/'progress.json')
    if (spec(cfg,data['view'],meta['white'])!=meta['spec'] or
            index['plans'].get(meta['scope'])!=str(Path(plan).resolve())):
        raise ValueError('规则或活动批次已更新，请使用 sync 返回的新清单')


def log_issues(plan,data,command,issues):
    if data.get('managed'):
        for issue in issues:
            note(location(plan),'issue',f'{command} {plan.parent.name} #{issue["id"]} {issue["reason"]}')


def remember(plan,data):
    if not data.get('managed'):
        return
    space=location(plan)
    progress=w.read_json(space/'progress.json')
    progress['latest']=dict(plan=str(plan),view=data['view'],white_preview=data['managed']['white'],
                            counts=dict(Counter(r['status'] for r in data['rows'])))
    w.save_json(space/'progress.json',progress)


def source_key(row):
    return key([row.get(k) for k in ('file','sha256','cond','angle','direction','issue','segment','signals','framing')])


def verified(plan,row):
    try:
        if row['status'] not in (jobs.DONE,jobs.FILLED) or row.get('review_key')!=jobs.review_key(row):
            return False
        if not jobs.valid(plan,row):
            return False
        jobs.images.check_picture(jobs.picture(plan,row),None,row)
        return True
    except (OSError,KeyError,ValueError):
        return False


def sync(space,view,file=None,white=False,requests=None,*,selection=None):
    cfg=store.read(space,view)
    project=w.read_json(space/'project.json')
    root=Path(project['root'])
    rule=rules.validate(cfg,view)
    if cfg['id']!=project['id'] or root.name.casefold()!=cfg['root'].casefold():
        raise ValueError('项目不匹配')
    digest=spec(cfg,view,white)
    progress=w.read_json(space/'progress.json')
    counts=Counter(parsed=0,cached=0,reused=0)
    def load(path):
        path=path.resolve()
        if not path.is_relative_to(root):
            raise ValueError('日志不属于本项目')
        stamp=w.fingerprint(path)
        token=key([digest,str(path),stamp])
        dest=space/'index'/(token+'.json')
        if dest.exists():
            entry=w.read_json(dest)
            if entry.get('checksum')!=key([token,entry['rows']]):
                raise ValueError('索引校验失败：'+str(dest))
            counts['cached']+=1
            return entry['rows']
        rows=op.inspect(path,view,cfg=cfg)
        if any(r['sha256']!=stamp for r in rows) or w.fingerprint(path)!=stamp:
            raise ValueError('解析期间源文件发生变化')
        w.save_json(dest,dict(rows=rows,checksum=key([token,rows])))
        counts['parsed']+=1
        return rows
    if selection is not None:
        if file or requests or rule['detector']!='motion':
            raise ValueError('工况筛选仅适用于自动动作')
        def checked(path):
            rows=load(path)
            if rows[0]['sha256'] in selection['conflicts']:
                raise ValueError('同一日志内容标有不同工况，请核实')
            return rows
        rows=op.create(root,view,cfg=cfg,loader=checked,paths=selection['paths'])
    elif rule['detector']=='intervals':
        if file or not requests:
            raise ValueError('intervals 需要 --input 清单，不使用 --file')
        rows=op.create(root,view,requests,cfg=cfg)
        counts['parsed']=len(rows)
    elif requests:
        raise ValueError('自动动作不需要 --input')
    elif file:
        rows=load(file)
    else:
        rows=op.create(root,view,cfg=cfg,loader=load)
    scope=key([view,white,str(file.resolve()) if file else None,str(requests.resolve()) if requests else None])
    if selection is not None:
        scope=key([view,white,'conditions',selection['conditions']])
    meta=dict(scope=scope,spec=digest,white=white)
    previous={}
    for active in sorted(set(progress['plans'].values())):
        prior=Path(active)
        if not prior.is_file():
            continue
        old=jobs.read(prior)
        if old['managed']['spec']!=digest:
            continue
        palette=rule.get('focus',{}).get('colors')
        if (old['managed']==meta and all(r.get('colors')==palette for r in old['rows'])
                and list(map(source_key,rows))==list(map(source_key,old['rows']))):
            if all(r['status'] not in (jobs.DONE,jobs.FILLED,jobs.REVIEW) or
                   (r.get('review_key')==jobs.review_key(r) and jobs.valid(prior,r)) for r in old['rows']):
                counts['reused']=sum(r['status'] in (jobs.DONE,jobs.FILLED) for r in old['rows'])
                remember(prior,old)
                return prior,dict(counts,resumed=True)
        for r in old['rows']:
            if r['status'] in (jobs.DONE,jobs.FILLED):
                previous[source_key(r)]=(prior,r)
    plan=jobs.save_batch(space/'batches',rows,view,cfg['display'],cfg,managed=meta,white=white)
    data=jobs.read(plan)
    for i,r in enumerate(data['rows'],1):
        if r.get('issue'):
            note(space,'issue',f'{plan.parent.name} #{i} {r.get("file")} {r["issue"]}')
            continue
        match=previous.get(source_key(r))
        if not match:
            continue
        prior,old=match
        if jobs.review_key(r)==jobs.review_key(old) and verified(prior,old):
            src=jobs.picture(prior,old)
            dst=plan.parent/'images'/src.name
            with src.open('rb') as inp,dst.open('xb') as out:
                shutil.copyfileobj(inp,out)
            if w.fingerprint(dst)!=old['image_sha']:
                raise ValueError('复用图片发生变化')
            r.update(status=jobs.DONE,image=dst.name,image_sha=old['image_sha'],review_key=jobs.review_key(r),
                     detail='复用已确认图：'+str(prior))
            counts['reused']+=1
    w.save_json(plan,data)
    progress['plans'][scope]=str(plan)
    w.save_json(space/'progress.json',progress)
    remember(plan,data)
    return plan,dict(counts,resumed=False)


def queue(plan,data,every):
    """Review suggestions only. No automatic approval."""
    issues,samples,ready=[],[],[]
    approved=False
    seen=Counter()
    for i,row in enumerate(data['rows'],1):
        item=dict(id=i,cond=row.get('cond'),angle=row.get('angle'),direction=row.get('direction'))
        if row['status']==jobs.READY:
            ready.append(item)
            continue
        if row['status'] not in (jobs.REVIEW,jobs.DONE,jobs.FILLED):
            issues.append(dict(item,kind='issue',reason=row.get('issue') or row.get('detail') or row['status']))
            continue
        try:
            if row.get('review_key')!=jobs.review_key(row) or not jobs.valid(plan,row):
                raise ValueError('源文件或图片已变化')
            img=jobs.picture(plan,row)
            jobs.images.check_picture(img,None,row)
            item['image']=str(img)
        except Exception as err:
            issues.append(dict(item,kind='issue',reason=str(err)))
            log_issues(plan,data,'queue',[dict(id=i,reason=str(err))])
            continue
        if row['status']!=jobs.REVIEW:
            approved=True
            continue
        group=(row.get('direction'),row['angle'])
        if '副本' in row.get('detail',''):
            issues.append(dict(item,kind='issue',reason=row['detail']))
        elif seen[group]%every==0:
            samples.append(dict(item,kind='sample',reason='首张/分组抽检'))
        seen[group]+=1
    if ready and not samples and not approved:
        samples.append(dict(ready[0],kind='first',reason='先导出单张样图，待用户确认'))
    return issues+samples


def audit(args,result):
    if args.cmd in ('init','record','brief','status','info'):
        return
    root=getattr(args,'space',None)
    tag=args.cmd
    if getattr(args,'plan',None):
        plan=args.plan.resolve()
        if not plan.is_file() or plan.parent.parent.name!='batches':
            return
        root=location(plan)
        tag+=' '+plan.parent.name
        if (root/'project.json').is_file() and args.cmd in ('approve','insert','export'):
            data=jobs.read(plan)
            remember(plan,data)
            if args.cmd=='insert':
                for i,row in enumerate(data['rows'],1):
                    if row['status']==jobs.DONE and row.get('detail') and not row['detail'].startswith('复用'):
                        note(root,'issue',f'{tag} #{i} {row["detail"]}')
    if not root or not (root/'project.json').is_file():
        return
    if result.get('error'):
        note(root,'issue',tag+' '+result['error'])
