"""One locally prepared manifest per task, with durable, independently resumable status."""
from pathlib import Path
from datetime import datetime
import uuid
import environment_config
import workflow as w
import opening_plan as op
import batch_images as images
import project_rules as rules
import framing

READY='待生成'
REVIEW='待看图'
DONE='已确认'
FILLED='已插图'
FAILED='失败'
BLOCKED='待核'
CHECK='图片验证'
RUN='生成中'


def new_batch(parent,root,view,display,source_plan=None,progress=lambda text:None,cfg=rules.DEFAULT):
    rows = op.create(root,view,source_plan,progress,cfg)
    return save_batch(parent,rows,view,display,cfg)


def save_batch(parent,rows,view,display,cfg,*,managed=None,white=False):
    rule=cfg['views'][view]
    if 'focus' in rule:
        display={**display,**framing.style(rule['focus'])}
    for row in rows:
        row['status'] = BLOCKED if row.get('issue') else READY
        row['ratio'] = display['paper_mm'][0]/display['paper_mm'][1]
        if not row.get('issue'):
            row['headings']=rules.titles(rules.variant(rule,row),row['cond'],row['angle'])
        if white:
            row['white_preview']=True
        if 'colors' in display:
            row['colors']=display['colors']
        if managed:
            row['spec']=managed['spec']
    directory = Path(parent)/(cfg['id']+'_'+view+'_'+datetime.now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6])
    directory.mkdir(parents=True)
    (directory/'images').mkdir()
    plan = directory/'plan.json'
    data=dict(version=2,recipe=cfg,view=view,display=display,rows=rows)
    if managed:
        data['managed']=managed
    w.save_json(plan,data)
    return plan


def read(plan):
    data = w.read_json(plan)
    if not isinstance(data,dict) or data.get('version') not in (1,2) or not data.get('rows'):
        raise ValueError('请选择本软件生成的 plan.json；外部清单请用“导入同事清单”')
    if data['version']==2:
        rule=rules.validate(data['recipe'],data['view'])
        for row in data['rows']:
            if not row.get('issue') and (row['view']!=data['view'] or
                    row['headings']!=rules.titles(rules.variant(rule,row),row['cond'],row['angle'])):
                raise ValueError('清单的视图或标题已被改动')
    if data.get('managed'):
        import project_space
        project_space.validate_plan(plan,data)
    return data


def picture(plan,row):
    path = (plan.parent/'images'/row['image']).resolve()
    if path.parent!=(plan.parent/'images').resolve() or path.suffix.lower()!='.png':
        raise ValueError('图片路径无效')
    return path


def valid(plan,row):
    path = picture(plan,row)
    source = Path(row['file'])
    return (path.is_file() and source.is_file() and ('headings' in row or op.condition(source)==row['cond'])
            and w.fingerprint(path)==row['image_sha'] and w.fingerprint(source)==row['sha256'])


def prepare(plan,data,index,project,cache=None):
    row = data['rows'][index]
    if row.get('issue'):
        raise ValueError(row['issue'])
    source = Path(row['file']).resolve()
    cfg=data.get('recipe',rules.DEFAULT)
    rule=rules.validate(cfg,row['view'])
    loaded=None
    if rule['detector']=='intervals':
        actual=rules.interval(source,row['view'],row,cfg)
    elif cache is not None and data.get('managed'):
        if cache.get('source')!=source or 'rows' not in cache:
            cache.clear()  # At most one decoded file in memory per command.
            cache['rows']=op.inspect(source,row['view'],cfg=cfg,loaded=cache)
        loaded=cache
        actual=next(r for r in cache['rows'] if (r['angle'],r.get('direction'))==(row['angle'],row.get('direction')))
    else:
        actual = op.inspect(source,row['view'],[row],cfg)[0]
    if actual.get('issue') or any(actual[k]!=row[k] for k in actual):
        raise ValueError('日志、信号或工况已变化，请重新生成清单')
    folder = plan.parent/f'task_{index:03d}'
    output = folder/'native'
    manifest = output/'manifest.json'
    display = dict(data['display'],signals=row['signals'],hide_title=True,require_black_background=not row.get('white_preview'))
    if 'focus' in rule:
        display.update(axis_mode='fixed',ranges=actual['framing']['ranges'])
    if display['axis_mode']=='fixed':
        ranges=display['ranges']
        display['ranges']={name:ranges.get(name,ranges.get(base,ranges.get(base+'._Copy1')))
                           for base,name in zip(rule['signals'],row['signals'])}
    segment = row['segment']
    if segment['cursor']!=row['t1'] or segment['difference']!=row['t2']:
        raise ValueError('清单游标被改动，请重新解析')
    task_id='capture' if 'recipe' in data else 'ppod'
    job = dict(id=task_id,profile='power_cycle',mf4=str(source),segments=[segment],
               display=display,condition={'door':cfg['root'],'label':row['cond'],'angle':row['angle']})
    case = dict(purpose='preview',project=str(project),probe=environment_config.load()['bridge'],jobs=[job])
    if not manifest.exists():
        if output.exists():
            raise ValueError('准备不完整，需新建批次')
        folder.mkdir(exist_ok=True)
        w.save_json(folder/'case.json',case)
        w.prepare_case(folder/'case.json',output,loaded=loaded)
    if w.read_json(output/'case_snapshot.json')!=case:
        raise ValueError('工程、桥接程序或配置已变化，请使用原设置或新建批次')
    m = w.read_json(manifest)
    if (m['project']!=str(project) or m['probe']!=case['probe'] or len(m['jobs'])!=1 or
            m['jobs'][0]['source_sha256']!=row['sha256'] or
            m['jobs'][0]['mf4']!=str(source) or m['jobs'][0]['segment']!=segment or
            Path(m['jobs'][0]['cna'])!=output/(task_id+'__open')/'display.cna' or
            m['jobs'][0]['title']!='REPORT_'+w.identifier(m['run_id'])+'_1' or
            m['jobs'][0]['layout']!='LAYOUT_'+m['run_id']+'_1'):
        raise ValueError('任务清单不匹配')
    return manifest


def export(plan,project,selected,progress=lambda i,r:None,cancel=lambda:False):
    data=read(plan)
    if data.get('managed'):
        import project_space
        project_space.current(plan,data)
    if data.get('managed') or 'focus' in data.get('recipe',{}).get('views',{}).get(data.get('view'),{}):
        verified=any(r['status'] in (DONE,FILLED) and r.get('review_key')==review_key(r)
                     and valid(plan,r) for r in data['rows'])
        if not verified:
            pending=[i for i,r in enumerate(data['rows']) if r['status']==REVIEW]
            new=[i for i,r in enumerate(data['rows']) if not r.get('issue') and (not selected or i in selected)]
            if pending or len(new)!=1:
                raise ValueError('新规范请先单独导出一张，审核通过后再批量执行')
        if any(r['status'] in (RUN,CHECK) for r in data['rows']):
            raise ValueError('存在未确认的上次执行，请先核查日志')
    with w.export_session() as session:
        return _export(plan,project,selected,progress,cancel,session)


def _export(plan,project,selected,progress,cancel,session):
    if not project or not Path(project).is_dir():
        raise ValueError('请先在工况与图片配置中选择 CANape 工程')
    data = read(plan)
    cache={}
    def status(state,detail=''):
        row.update(status=state,detail=detail)
        w.save_json(plan,data)
        if state==FAILED and data.get('managed'):
            import project_space
            project_space.note(project_space.location(plan),'issue',f'export {plan.parent.name} #{i+1} {detail}')
        progress(i,dict(row))
    for i,row in enumerate(data['rows']):
        if cancel():
            break
        if (selected and i not in selected) or row.get('issue'):
            continue
        try:
            if row['status'] in (REVIEW,DONE,FILLED):
                if valid(plan,row):
                    continue
                status(FAILED,'图片或源文件改变，请核查后再试')
                continue
            retry = row['status']==FAILED
            status(RUN)
            manifest = prepare(plan,data,i,Path(project).resolve(),cache)
            try:
                w.run_case(manifest,repeat=retry,session=session)
            except RuntimeError:
                raise
            except Exception as exc:
                # Disk/IPC errors after submission can leave a running script.
                raise RuntimeError('导出已中止，请核对任务日志：'+str(exc)) from exc
            status(CHECK)
            item = w.read_json(manifest.parent/'summary.json')[0]
            if not item['verification']['ok']:
                raise ValueError('未通过导出检查')
            import re
            prefix=data.get('recipe',rules.DEFAULT)['id']
            label=re.sub(r'[^\w%℃°.-]','_',f"{row['cond']}_{row['angle']}")[:70]
            if 'direction' in row:
                label+='_'+row['direction']
            name = f"{prefix}_{label}_{uuid.uuid4().hex[:6]}.png"
            target = plan.parent/'images'/name
            info = images.check_picture(Path(item['image']),target,row)
            row.update(info,image=name,review_key=review_key(row))
            locked = item['verification'].get('replay_check') == 'locked_needs_review'
            status(REVIEW,('副本仍被占用，未复核回放数据；' if locked else '')+'请检查曲线、编号和游标')
        except RuntimeError as exc:
            status(FAILED,str(exc))
            # A connection failure or uncertain submission must never trigger a new script.
            if 'Output rejected' not in str(exc):
                raise
            state = w.read_json(Path(w.read_json(manifest)['jobs'][0]['cna']).parent/'state.json')
            if state.get('execution_pending') or state.get('initialization_pending'):
                raise
        except Exception as exc:
            status(FAILED,str(exc))
    return data


def review_key(row):
    return [row[k] for k in ('view','cond','angle','file','sha256','signals','t1','t2','headings','segment','direction','framing','white_preview','spec','colors') if k in row and (k!='segment' or 'headings' in row)]


def approve(plan,indices):
    data = read(plan)
    if data.get('managed'):
        import project_space
        project_space.current(plan,data)
    for i in indices:
        row = data['rows'][i]
        if row['status']==REVIEW and not row.get('issue'):
            if row.get('review_key')!=review_key(row) or not valid(plan,row):
                raise ValueError('图片或 MF4 有变化，不能确认')
            images.check_picture(picture(plan,row),None,row)
            row.update(status=DONE,detail='')
    w.save_json(plan,data)
    return data


def insert(plan,source,target):
    data = read(plan)
    if data.get('managed'):
        import project_space
        project_space.current(plan,data)
        project=w.read_json(project_space.location(plan)/'project.json')
        if project.get('report') and (Path(source).resolve()!=Path(project['report']) or w.fingerprint(Path(source))!=project['report_sha']):
            raise ValueError('报告路径或内容变化，请核对模板')
    entries = []
    for i,row in enumerate(data['rows']):
        if row['status'] in (DONE,FILLED) and not row.get('issue'):
            if row.get('review_key')!=review_key(row) or not valid(plan,row):
                raise ValueError('图片或 MF4 有变化，不能插图')
            entries.append((i,row,picture(plan,row)))
    if not entries:
        raise ValueError('请先看图并确认要插入的图片')
    added,skipped = images.fill(source,target,entries)
    for i in added:
        data['rows'][i].update(status=FILLED,detail=str(target))
    for i,reason in skipped.items():
        data['rows'][i].update(detail=reason)
    w.save_json(plan,data)
    return data,f'插入 {len(added)} 张，跳过 {len(skipped)} 项。'+(str(target) if added else '未创建文档，原因见任务列表。')
