"""Project storage only: expand selected views to the unchanged v1 recipe."""
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import project_rules as rules
import workflow as w

# Only share motion checks with identical values; never infer signal or cursor mappings.
SHARED=('tolerance','hold','max_gap','max_start','max_drift','max_overshoot')


def entry(space):
    space=Path(space)
    path=space/'common.json'
    if path.is_file():
        return path
    if (space/'legacy'/'rules.json').exists() or (space/'rules').exists():
        raise ValueError('缺少 common.json，拒绝回退到历史规则')
    return space/'rules.json'


def catalog(path):
    raw=w.read_json(path)
    if 'views' in raw:
        return raw
    if raw.get('layout')!='split-v1' or not raw.get('rule_files'):
        raise ValueError('无效的公共规则或功能目录')
    if any(v not in raw['rule_files'] for v in raw.get('sections',{}).values()):
        raise ValueError('章节指向了不存在的功能')
    return raw


def names(raw):
    return list(raw['views'] if 'views' in raw else raw['rule_files'])


def child(base,name,suffix):
    if (not isinstance(name,str) or not re.fullmatch(r'[\w. -]+',name)
            or not name.endswith(suffix) or name.startswith('.')):
        raise ValueError('非法项目文件名：'+str(name))
    path=base/name
    if path.resolve().parent!=base.resolve() or base.is_symlink() or base.resolve()!=base.parent.resolve()/base.name:
        raise ValueError('文件不在项目指定子目录')
    return path


def load(path,view=None):
    path=Path(path)
    raw=catalog(path)
    if view is not None and view not in names(raw):
        raise ValueError('未知功能：'+str(view))
    if 'views' in raw:
        if view is not None:
            raw['views']={view:raw['views'][view]}
        return raw
    raw.pop('layout')
    files=raw.pop('rule_files')
    defaults=raw.pop('motion_defaults',{})
    if set(defaults)-set(SHARED):
        raise ValueError('公共动作规则包含未知参数')
    raw['views']={}
    for key in ([view] if view is not None else files):
        w.identifier(key)
        filename=files[key]
        target=child(path.parent/'rules',filename,'.json')
        if not target.is_file():
            raise ValueError(f'{key} 功能规则不存在：{target}')
        rule=w.read_json(target)
        if rule.pop('view_id',None)!=key:
            raise ValueError('文件和功能标识不一致：'+key)
        if rule.get('detector')=='motion':
            rule={**defaults,**rule}
        raw['views'][key]=rule
    return raw


def read(space,view):
    return load(entry(space),view)


def parts(cfg):
    common=dict(cfg)
    views=common.pop('views')
    motion=[r for r in views.values() if r['detector']=='motion']
    shared={k:motion[0][k] for k in SHARED if len(motion)>1 and
            all(json.dumps(r[k])==json.dumps(motion[0][k]) for r in motion)}
    files={}
    contents={}
    for view,rule in views.items():
        w.identifier(view)
        section=next((k for k,v in cfg.get('sections',{}).items() if v==view and
                      re.fullmatch(r'\d+(\.\d+)*',k)),None)
        name=(section+'_' if section else '')+view+'.json'
        if name.casefold() in {f.casefold() for f in files.values()}:
            raise ValueError('功能文件名冲突：'+name)
        files[view]=name
        data=dict(rule,view_id=view)
        if rule['detector']=='motion':
            for k in shared:
                del data[k]
        contents[name]=data
    common.update(layout='split-v1',motion_defaults=shared,rule_files=files)
    return common,contents


def install(space,cfg):
    """Validate in a staging directory before publishing; never replace existing edits."""
    space=Path(space).resolve()
    if (space/'common.json').exists() or (space/'rules').exists():
        raise FileExistsError('目标已包含规则，拒绝覆盖')
    for view in cfg['views']:
        rules.validate(cfg,view)
    common,contents=parts(cfg)
    with TemporaryDirectory(dir=space,prefix='.split-') as temp:
        stage=Path(temp)
        (stage/'rules').mkdir()
        for name,data in contents.items():
            w.save_json(child(stage/'rules',name,'.json'),data)
        w.save_json(stage/'common.json',common)
        rebuilt=load(stage/'common.json')
        if json.dumps(rebuilt,sort_keys=True)!=json.dumps(cfg,sort_keys=True):
            raise ValueError('拆分前后规则不一致，未启用')
        (stage/'rules').rename(space/'rules')
        (stage/'common.json').rename(space/'common.json')
    return common['rule_files']


def split(space):
    space=Path(space).resolve()
    project=w.read_json(space/'project.json')
    config=entry(space)
    if config.name=='common.json':
        cfg=load(config)
        for view in cfg['views']:
            rules.validate(cfg,view)
        return dict(changed=False,common=str(config),views=names(cfg))
    cfg=load(config)
    if cfg['id']!=project['id'] or Path(project['root']).name.casefold()!=cfg['root'].casefold():
        raise ValueError('数据根目录或项目编号不符')
    legacy=space/'legacy'/'rules.json'
    if legacy.exists() or config.is_symlink() or legacy.parent.resolve()!=space/'legacy':
        raise ValueError('旧版备份路径不安全或已有备份')
    legacy.parent.mkdir(exist_ok=True)
    files=install(space,cfg)
    config.rename(legacy)
    return dict(changed=True,common=str(space/'common.json'),files=files,previous=str(legacy))
