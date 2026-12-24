"""Reusable offline MF4 -> native CANape export. No measurement/ECU writes."""
import argparse
import os
import configparser
import json
import math
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager, nullcontext
from pathlib import Path
from prepare import fingerprint, quoted, valid_png, replay_copy
from asap_session import Session
from report_catalog import condition_key, validate_mapping

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'deps'))


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def save_json(path, data):
    # Replace atomically so interruption cannot leave a half-written state file.
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', value):
        raise ValueError(f'Invalid identifier: {value}')
    return value


def segment_values(segment):
    start, end, cursor = (float(segment[k]) for k in ('start', 'end', 'cursor'))
    if not all(math.isfinite(v) for v in (start, end, cursor)) or not 0 <= start <= cursor <= end or start == end:
        raise ValueError('Require 0 <= start <= cursor <= end, start < end')
    if segment.get('difference') is not None and not cursor < float(segment['difference']) <= end:
        raise ValueError('第二根游标须在第一根之后，且不超过选段终点')
    return start, end, cursor


def validate_profile(profile):
    if profile.get('status') == 'pending_user_spec':
        raise ValueError('Function profile is awaiting user specification; no default signals will be substituted')
    names = profile['signals']
    if not names or any(not isinstance(n, str) or not n for n in names) or len(set(names)) != len(names):
        raise ValueError('Signal list must be nonempty and unique')
    mode = profile.get('axis_mode', 'common')
    for key,low,high in (('colors',0,0xffffff),('line_widths',1,6)):
        if key in profile and (not isinstance(profile[key],list) or len(profile[key])!=len(names)
                or any(type(v) is not int or not low<=v<=high for v in profile[key])):
            raise ValueError('请按信号顺序设置 '+key)
    if mode not in ('common', 'fit_above', 'fixed'):
        raise ValueError('未知导出轴模式')
    if mode == 'fixed':
        for name in names:
            pair = profile.get('ranges', {}).get(name)
            if (not isinstance(pair, list) or len(pair) != 2 or
                not all(type(x) in (int,float) and math.isfinite(x) for x in pair) or pair[0] >= pair[1]):
                raise ValueError(f'{name}：请设置有效的 Y 轴上下限')
    if profile.get('selection_mode', 'manual') != 'manual':
        raise ValueError('Automatic event selection reserved, not implemented')
    width = profile.get('legend_width', 480)
    if type(width) is not int or not 250 <= width <= 700:
        raise ValueError('legend_width must be 250..700')
    paper = profile.get('paper_mm')
    if paper is not None and (not isinstance(paper, list) or len(paper) != 2 or
            any(not isinstance(v, (int, float)) or not math.isfinite(v) or not 80 <= v <= 600 for v in paper) or paper[0] < paper[1]):
        raise ValueError('paper_mm must be landscape [width, height], each 80..600 mm')
    limits = profile.get('y_range', 'auto')
    if limits != 'auto':
        if not isinstance(limits, list) or len(limits) != 2 or not all(math.isfinite(float(v)) for v in limits) or not limits[0] < limits[1]:
            raise ValueError('y_range must be auto or [min, max]')


def analyze(mdf, names, segment, cache=None):
    import numpy as np
    cache = {} if cache is None else cache
    start, end, cursor = segment_values(segment)
    rows = []
    for name in names:
        if name not in cache:
            occurrences = mdf.whereis(name)
            if len(occurrences) != 1:
                raise ValueError(f'{name}: missing or ambiguous channel ({len(occurrences)} matches)')
            cache[name] = mdf.get(name, raw=True).physical(ignore_value2text_conversions=True)
        signal = cache[name]
        values, times = signal.samples, signal.timestamps
        if values.ndim != 1 or values.dtype.kind not in 'biuf' or not len(times):
            raise ValueError(f'{name}: unsupported/non-numeric channel')
        if start < times[0] or end > times[-1]:
            raise ValueError(f'{name}: requested segment outside recorded time range')
        indices = np.flatnonzero((times >= start) & (times <= end))
        if not len(indices):
            raise ValueError(f'{name}: no samples in segment')
        invalid = signal.invalidation_bits
        if invalid is not None and np.any(invalid[indices]):
            raise ValueError(f'{name}: invalid samples in selected interval')
        selected = values[indices].astype(float)
        if not np.all(np.isfinite(selected)):
            raise ValueError(f'{name}: nonfinite values')
        rows.append({'name': name, 'unit': signal.unit, 'min': float(selected.min()),
                     'max': float(selected.max()), 'samples': len(indices)})
    low, high = min(r['min'] for r in rows), max(r['max'] for r in rows)
    span = high - low or max(abs(high), 1)
    step = 10 ** math.floor(math.log10(span / 8))
    limits = [math.floor((low - span*.03)/step)*step, math.ceil((high + span*.03)/step)*step]
    return rows, limits


def native_config(source, names, title, layout, segment, profile, limits, target):
    cfg = configparser.RawConfigParser(interpolation=None)
    cfg.optionxform = str
    cfg.read(ROOT / 'templates/common_axis_v4.cna', encoding='gbk')
    channels = {cfg[s]['ChannelName']: (dict(cfg[s]), dict(cfg[s+'_DISPLAY_1']))
                for s in cfg.sections() if re.fullmatch(r'MDF_OBJECT_\d+', s)}
    default = next(iter(channels.values()))
    for section in list(cfg.sections()):
        if section.startswith('MDF_OBJECT_'):
            cfg.remove_section(section)
    cfg['MASTER_CONFIG']['DisplayName'] = title
    cfg['DISPLAY_PAGE_1'].update({'Name': title, 'PrintLayout': layout})
    cfg['MDF_LIST']['Count'] = str(len(names))
    start, end, cursor = segment_values(segment)
    width = profile.get('legend_width', 480)
    cfg['WINDOW_1'].update({'Title': title, 'XMin': str(round(start*1000)),
        'XMax': str(round(end*1000)), 'XStart': str(round(start*1000)),
        'XLen': str(round((end-start)*1000)), 'MARKER_TIME_1': str(round(cursor*1e9)),
        'LegendPixWidth': str(width)})
    cfg['WINDOW_1_LEG_COLUMNS']['COL_0'] = f'31, {width}'
    mode = profile.get('axis_mode','common')
    if segment.get('difference') is not None:
        cfg['WINDOW_1']['MARKER_TIME_2'] = str(round(float(segment['difference'])*1e9))
    if mode == 'common':
        cfg['Y_COMMON_AXIS_1'].update(dict(zip(('YMin','YMax','YMin-Home','YMax-Home'), map(str,limits*2))))
    else:
        cfg.remove_section('Y_COMMON_AXIS_1')
        cfg['Y_COMMON_AXIS_LIST']['Count'] = '0'
    for i, name in enumerate(names, 1):
        base, display = channels.get(name, default)
        if mode != 'common':
            display = {**display, 'YAxis_ID':'0', 'LockScaling':'0', 'ShowYAxis':'1'}
        lo, hi = profile['ranges'][name] if mode == 'fixed' else limits
        cfg[f'MDF_OBJECT_{i}'] = {**base, 'ChannelName': name, 'OrginalFileName': str(source), 'FileID': 'FILE1'}
        palette=[65280,255,65535,16776960,16711935,33023,16744448,16777215,
                 32768,128,32896,8421376,8388736,16512,8388608,8454143]
        if 'line_widths' in profile:
            display={**display,'LineWidth':str(profile['line_widths'][i-1])}
        color=profile['colors'][i-1] if 'colors' in profile else palette[(i-1)%len(palette)]
        cfg[f'MDF_OBJECT_{i}_DISPLAY_1'] = {**display, 'Color':str(color), 'Index': str(len(names)-i),
            'StoredFocused': str(int(i==1)), 'YMin': str(lo), 'YMax': str(hi),
            'YMinHome': str(lo), 'YMaxHome': str(hi)}
    printing = configparser.RawConfigParser(interpolation=None)
    printing.optionxform = str
    printing.read(ROOT / 'templates/no_indices.cna', encoding='utf-8')
    for section in printing.sections():
        if section.startswith('PRINT_LAYOUT_'):
            cfg[section] = dict(printing[section])
    cfg['PRINT_LAYOUT_0']['Name'] = layout
    if profile.get('hide_title'):
        cfg['PRINT_LAYOUT_0']['ShowWindowTitle'] = '0'
    if 'paper_mm' in profile:
        paper_width, paper_height = profile['paper_mm']
        cfg['PRINT_LAYOUT_0'].update({'PaperSize': '0', 'PaperOrientation': '2',
            'PaperWidth': str(paper_width), 'PaperLength': str(paper_height)})
    with target.open('w', encoding='gbk') as stream:
        cfg.write(stream, space_around_delimiters=False)


def prepare_case(case_path, output, *, loaded=None):
    from asammdf import MDF
    case = read_json(case_path)
    profiles = read_json(ROOT/'profiles.json')
    purpose = case.get('purpose', 'preview')
    if purpose not in ('preview','report'):
        raise ValueError('purpose must be preview or report')
    catalog = None
    if purpose == 'report':
        if not case.get('catalog'):
            raise ValueError('Formal report jobs require catalog')
        catalog_path = Path(case['catalog'])
        if not catalog_path.is_absolute():
            catalog_path = Path(case_path).resolve().parent/catalog_path
        catalog = read_json(catalog_path)
    # Validate every mapping before creating files or reading large MF4 data.
    for job in case['jobs']:
        base = profiles[job['profile']]
        if base.get('status') == 'pending_user_spec':
            raise ValueError('Function profile pending user specification: '+job['profile'])
        if any(k in job.get('display',{}) for k in ('status','function_id','confirmation_note')):
            raise ValueError('display cannot override profile approval or function identity')
        if purpose == 'report':
            validate_mapping(job,base,catalog)
            if 'signals' in job.get('display',{}):
                raise ValueError('Formal signal changes require a separately confirmed profile')
        elif job.get('report_item_id'):
            raise ValueError('A report_item_id requires purpose=report; preview cannot silently fill a report')
        elif 'temperature_c' in job.get('condition',{}):
            condition_key(job['condition'])
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    manifest = {'version': 2, 'purpose':purpose, 'run_id': uuid.uuid4().hex[:12], 'project': case['project'],
                'probe': case['probe'], 'jobs': []}
    if catalog is not None:
        manifest['catalog'] = str(catalog_path.resolve())
        manifest['catalog_sha256'] = fingerprint(catalog_path)
    seen = set()
    if not case['jobs']:
        raise ValueError('No jobs')
    for job in case['jobs']:
        profile = {**profiles[job['profile']], **job.get('display', {})}
        validate_profile(profile)
        source = Path(job['mf4']).resolve()
        if not source.is_file() or source.suffix.lower() != '.mf4':
            raise ValueError(f'Missing MF4: {source}')
        str(source).encode('gbk')
        digest = fingerprint(source)
        if not job['segments']:
            raise ValueError('No segments')
        reuse = loaded and loaded['source']==source and loaded['digest']==digest
        with (nullcontext(None) if reuse else MDF(source)) as mdf:
            signal_cache = loaded['signals'] if reuse else {}
            for segment in job['segments']:
                key = identifier(job['id'])+'__'+identifier(segment['id'])
                if key in seen:
                    raise ValueError(f'Duplicate output id: {key}')
                seen.add(key)
                rows, limits = analyze(mdf, profile['signals'], segment, signal_cache)
                if profile.get('y_range', 'auto') != 'auto':
                    limits = profile['y_range']
                folder = output/key
                folder.mkdir()
                title = 'REPORT_'+manifest['run_id']+'_'+str(len(seen))
                layout = 'LAYOUT_'+manifest['run_id']+'_'+str(len(seen))
                cna = folder/'display.cna'
                # The native template must never refer to an original log.
                native_config('replay.mf4', profile['signals'], title, layout, segment, profile, limits, cna)
                manifest['jobs'].append({'id': key, 'mf4': str(source), 'source_sha256': digest,
                    'report_item_id': job.get('report_item_id'), 'profile_id':job['profile'],
                    'condition': job.get('condition', {}), 'report_slot': job.get('report_slot'),
                    'profile': profile, 'segment': segment, 'analysis': rows, 'y_range': limits,
                    'title': title, 'layout': layout, 'cna': str(cna), 'cna_sha256': fingerprint(cna)})
    save_json(output/'manifest.json', manifest)
    save_json(output/'case_snapshot.json', case)
    print(f'PREPARED {len(manifest["jobs"])} image(s): {output}')
    return output/'manifest.json'


def stage_replay(job, attempt):
    """Bind both FILE1 and the legend channels to the same per-attempt copy.

    Rebind old generated CNAs as well: they contained absolute original paths.
    The manifest still identifies the original and its SHA-256.
    """
    source = Path(job['mf4'])
    replay = attempt/'replay.mf4'
    cna = attempt/'display.cna'
    template = Path(job['cna']).read_text(encoding='gbk')
    rendered, count = re.subn(r'(?im)^OrginalFileName=.*$', lambda _: 'OrginalFileName='+str(replay), template)
    if count != len(job['profile']['signals']) or str(source).casefold() in rendered.casefold():
        raise RuntimeError('模板未能安全绑定 MF4 副本，请重新准备任务')
    cna.write_text(rendered, encoding='gbk')
    replay_copy(source, replay, job['source_sha256'])
    return dict(job, mf4=str(replay), cna=str(cna))


def make_script(job, attempt, initialize, token):
    log, image = attempt/'canape.csv', attempt/'image.png'
    def check(expr):
        return f'rc={expr};\nif(rc!=0){{Write("FAILED {token} rc=%d",rc);ExportWriteWindow({quoted(log)},1,1);return;}}\n'
    body = 'long rc;\ndouble actual;\n'
    body += check(f'ReplaceMeasurementFile("FILE1",{quoted(job["mf4"])},1)')
    if initialize:
        body += check(f'LoadConfiguration({quoted(job["cna"])})')
    body += f'ShowWindow({quoted(job["title"])});\nSleep(1000);\n'
    if initialize:
        for command in ('CM_LEGEND_SELECT_ALL', 'CM_LEGEND_LN_VALUE', 'CM_MEASURE_POINT'):
            body += check(f'ExecuteWindowMenuCommand({quoted(command)},{quoted(job["title"])},1)')
        body += f'Write("INITIALIZED {token}");\nExportWriteWindow({quoted(log)},1,1);\n'
    cursor = float(job['segment']['cursor'])
    second = job['segment'].get('difference')
    body += check('SetGlobalCursorMode(2)' if second is not None else 'SetGlobalCursorMode(1)')
    if second is not None and 'seek' in job['segment']:
        anchor=float(job['segment']['seek'])
        if not math.isfinite(anchor) or anchor<0:
            raise ValueError('无效定位点')
        for pos in (anchor,round((cursor+float(second))/2,9)):
            body += check(f'SetGlobalCursor({pos})')+'Sleep(180);\n'
    body += check(f'SetGlobalCursor({cursor})')
    if second is not None:
        body += check(f'SetDifferenceCursor({float(second)},1)')
    if job.get('profile',{}).get('axis_mode') == 'fit_above':
        body += check(f'ExecuteWindowMenuCommand("CM_FIT_ABOVE",{quoted(job["title"])},1)')
    body += 'Sleep(500);\n' + check('GetGlobalCursor(actual)')
    body += f'if(abs(actual-{cursor})>0.001){{Write("FAILED {token} cursor");ExportWriteWindow({quoted(log)},1,1);return;}}\n'
    if second is not None:
        body += check('GetDifferenceCursor(actual)')
        body += f'if(abs(actual-{float(second)})>0.001){{Write("FAILED {token} second cursor");ExportWriteWindow({quoted(log)},1,1);return;}}\n'
    body += check(f'ExportWindow({quoted(job["title"])},{quoted(image)},0,"PRINT_LAYOUT \'{job["layout"]}\'",1)')
    body += f'Write("EXPORTED {token}");\nExportWriteWindow({quoted(log)},1,1);\n'
    return body


def image_check(path, black_required=True):
    if not valid_png(path):
        return {'ok': False, 'reason': 'missing_or_invalid_png'}
    from PIL import Image
    with Image.open(path) as source:
        source.load()
        rgb = source.convert('RGB')
        # Right-central region avoids white legend and outside page margins.
        region = rgb.crop((int(rgb.width*.55), int(rgb.height*.12), int(rgb.width*.95), int(rgb.height*.85)))
        pixels = region.get_flattened_data() if hasattr(region, 'get_flattened_data') else region.getdata()
        dark = sum(max(p)<45 for p in pixels)/len(pixels)
        ok = not black_required or dark > .60
        return {'ok': ok, 'reason': 'needs_visual_review' if ok else 'print_background_not_black',
                'dark_ratio': round(dark, 4), 'size': list(rgb.size)}


def replay_status(job, path):
    """CANape may rewrite channel limits. If so, compare actual plotted data."""
    from asammdf import MDF
    import numpy as np
    try:
        if fingerprint(path) == job['source_sha256']:
            return 'identical'
        with MDF(Path(job['mf4'])) as source, MDF(path) as replay:
            for name in job['profile']['signals']:
                a, b = (m.get(name, raw=True).physical(ignore_value2text_conversions=True)
                        for m in (source, replay))
                if (a.unit != b.unit or not np.array_equal(a.timestamps, b.timestamps)
                        or not np.array_equal(a.samples, b.samples, equal_nan=True)
                        or not np.array_equal(a.invalidation_bits, b.invalidation_bits)):
                    return 'signal_mismatch'
        return 'signals_identical'
    except PermissionError:
        # No attempt to unlock a file in CANape. The preflight copy hash and
        # postflight original hash are independent of this optional reread.
        return 'locked_needs_review'
    except Exception:
        return 'invalid_replay'


def check_attempt(job, state):
    attempt = Path(state['attempt'])
    log = attempt/'canape.csv'
    text = log.read_text(errors='replace') if log.exists() else ''
    result = image_check(attempt/'image.png', job['profile'].get('require_black_background', True))
    result['export_marker'] = 'EXPORTED '+state['token'] in text
    result['source_unchanged'] = fingerprint(Path(job['mf4'])) == job['source_sha256']
    if not result['source_unchanged']:
        result['reason'] = 'original_mf4_changed'
    elif not result['export_marker']:
        result['reason'] = 'missing_export_marker'
    result['ok'] = result['ok'] and result['export_marker'] and result['source_unchanged']
    if 'replay_check' in state:
        result['replay_check'] = state['replay_check']
        if state['replay_check'] in ('signal_mismatch', 'invalid_replay'):
            result.update(ok=False, reason=state['replay_check'])
    return result


def verify_case(manifest_path):
    manifest_path = Path(manifest_path)
    manifest = read_json(manifest_path)
    summary = []
    for job in manifest['jobs']:
        state_path = Path(job['cna']).parent/'state.json'
        state = read_json(state_path) if state_path.exists() else {}
        result = check_attempt(job, state) if 'attempt' in state else {'ok': False, 'reason': 'not_run'}
        summary.append({'id': job['id'], 'condition': job['condition'], 'report_slot': job['report_slot'],
            'report_item_id':job.get('report_item_id'), 'purpose':manifest.get('purpose','preview'),
            'segment': job['segment'], 'signals': job['profile']['signals'],
            'image': str(Path(state['attempt'])/'image.png') if 'attempt' in state else None,
            'verification': result, 'visual_review': 'required'})
    save_json(manifest_path.parent/'summary.json', summary)
    print('SUMMARY '+str(manifest_path.parent/'summary.json'))
    return all(item['verification']['ok'] for item in summary)


@contextmanager
def exclusive_run():
    import msvcrt
    path = ROOT/'runs/.workflow.lock'
    path.parent.mkdir(exist_ok=True)
    with path.open('a+b') as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b'0'); stream.flush()
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise RuntimeError('Another report workflow is running') from error
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def probe(manifest, log, script=None, *, session):
    mode = session.settings.get('transport', 'dll')
    if mode == 'dll':
        return session.probe(Path(manifest['project']).resolve(), log, script)
    if mode != 'bridge':
        raise RuntimeError('未知连接方式：'+mode)
    return bridge_probe(manifest, log, script)


def bridge_probe(manifest, log, script=None):
    command = [manifest['probe'], manifest['project']]
    if script:
        command.append(str(script))
    try:
        import environment_config
        config=environment_config.load()
        env=dict(os.environ)
        if config['api']:
            env['CANAPE_API_DIR']=str(Path(config['api']).parent)
        elif not env.get('CANAPE_API_DIR'):
            candidates=environment_config.detect()
            if len(candidates)==1:
                env['CANAPE_API_DIR']=str(Path(candidates[0]).parent)
        result = subprocess.run(command, capture_output=True, timeout=55, env=env)
    except subprocess.TimeoutExpired as error:
        log.write_bytes((error.stdout or b'')+(error.stderr or b'')+b'\nPROBE_TIMEOUT')
        raise RuntimeError('Connection timed out; confirm ASAP3 Active and close setting dialogs. No automatic retry.') from error
    text = (result.stdout+result.stderr).decode('utf-8', errors='replace')
    log.write_text(text, encoding='utf-8')
    if result.returncode or 'MeasurementState=0' not in text:
        raise RuntimeError('CANape unavailable/not idle. Confirm ASAP3 Active; see '+str(log))
    match = re.search(r'ConnectedProjectDirectory=(.+)', text)
    if not match or Path(match[1].strip()).resolve() != Path(manifest['project']).resolve():
        raise RuntimeError('Connected CANape project mismatch')
    return text


@contextmanager
def export_session():
    # A file still loaded by CANape may only unlock after the next FILE1 switch.
    session = Session()
    session.replays = []
    try:
        with session:
            yield session
    finally:
        cleanup_replays(session)


def cleanup_replays(session):
    retained = []
    for path in session.replays:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            retained.append(path)
    session.replays = retained


def run_case(manifest_path, repeat=False, *, session=None):
    manifest_path = Path(manifest_path).resolve()
    manifest = read_json(manifest_path)
    if manifest.get('purpose') == 'report':
        catalog_path = Path(manifest['catalog'])
        if fingerprint(catalog_path) != manifest['catalog_sha256']:
            raise RuntimeError('Report catalog changed; prepare again')
        catalog = read_json(catalog_path)
        for job in manifest['jobs']:
            validate_mapping(job,job['profile'],catalog)
    with exclusive_run(), (nullcontext(session) if session is not None else export_session()) as session:
        verified_sources = set()
        for job in manifest['jobs']:
            source = Path(job['mf4'])
            if str(source) not in verified_sources:
                if fingerprint(source) != job['source_sha256']:
                    raise RuntimeError('MF4 changed: '+str(source))
                verified_sources.add(str(source))
            if fingerprint(Path(job['cna'])) != job['cna_sha256']:
                raise RuntimeError('Generated template changed; prepare a new run')
            folder = Path(job['cna']).parent
            state_path = folder/'state.json'
            state = read_json(state_path) if state_path.exists() else {'initialized': False}
            if state.get('execution_pending'):
                old = Path(state['attempt'])/'canape.csv'
                previous = old.read_text(errors='replace') if old.exists() else ''
                if not any(marker+state['token'] in previous for marker in ('EXPORTED ', 'FAILED ')):
                    raise RuntimeError('Previous script outcome uncertain; inspect its log before another submission')
                state['execution_pending'] = False
            if state.get('initialization_pending'):
                old = Path(state['attempt'])/'canape.csv'
                if old.is_file() and 'INITIALIZED '+state['token'] in old.read_text(errors='replace'):
                    state.update(initialized=True, initialization_pending=False)
                else:
                    raise RuntimeError('Initialization outcome uncertain; do not replay toggles. Inspect logs or prepare a new run.')
            if state.get('status') == 'API_OUTPUT_OK_NEEDS_VISUAL_REVIEW' and not repeat and check_attempt(job,state)['ok']:
                print('SKIP completed '+job['id']); continue
            token = uuid.uuid4().hex
            attempt = folder/('attempt_'+token[:12])
            attempt.mkdir()
            # Preflight occurs before reserving initialization; connection failures are safe to retry.
            probe(manifest, attempt/'preflight.txt', session=session)
            initialize = not state.get('initialized', False)
            script = attempt/'render.cns'
            runtime = stage_replay(job, attempt)
            state.pop('replay_check', None)
            try:
                script.write_text(make_script(runtime, attempt, initialize, token), encoding='gbk')
                state.update(attempt=str(attempt), token=token, initialization_pending=initialize,
                             execution_pending=True, status='SUBMITTING', replay=runtime['mf4'],
                             transport=session.settings['transport'])
                save_json(state_path, state)
            except Exception:
                session.replays.append(Path(runtime['mf4']))
                raise
            probe(manifest, attempt/'submission.txt', script, session=session)
            deadline = time.monotonic()+30
            log = attempt/'canape.csv'
            text = ''
            while time.monotonic()<deadline:
                text = log.read_text(errors='replace') if log.exists() else ''
                if 'EXPORTED '+token in text or 'FAILED '+token in text:
                    break
                time.sleep(.25)
            if 'INITIALIZED '+token in text:
                state.update(initialized=True, initialization_pending=False)
            state['execution_pending'] = not any(marker+token in text for marker in ('EXPORTED ','FAILED '))
            if not state['execution_pending']:
                replay = Path(runtime['mf4'])
                if 'EXPORTED '+token in text:
                    state['replay_check'] = replay_status(job, replay)
                if state.get('replay_check') not in ('signal_mismatch', 'invalid_replay'):
                    session.replays.append(replay)
                cleanup_replays(session)
            result = check_attempt(job, state)
            state['status'] = 'API_OUTPUT_OK_NEEDS_VISUAL_REVIEW' if result['ok'] else 'FAILED'
            save_json(attempt/'verification.json', result)
            save_json(state_path, state)
            print(job['id']+': '+state['status']+' '+str(attempt/'image.png'))
            if state['execution_pending'] or state['initialization_pending']:
                raise RuntimeError('脚本结果不确定，保留现场，请检查 '+str(log))
            if not result['source_unchanged']:
                raise RuntimeError('原始 MF4 已变化，已停止：'+str(source))
            if state.get('replay_check') in ('signal_mismatch', 'invalid_replay'):
                raise RuntimeError('回放副本信号不符或不可解析，保留副本并停止：'+runtime['mf4'])
            if not result['ok']:
                raise RuntimeError('Output rejected: '+result['reason']+'; inspect verification.json. No blind retry.')
        verify_case(manifest_path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    for command in ('prepare', 'all'):
        p = sub.add_parser(command)
        p.add_argument('case', type=Path); p.add_argument('output', type=Path)
    p = sub.add_parser('run'); p.add_argument('manifest', type=Path)
    p.add_argument('--repeat', action='store_true', help='Export again; never repeat initialization toggles')
    p = sub.add_parser('verify'); p.add_argument('manifest', type=Path)
    args = parser.parse_args()
    if args.command in ('prepare', 'all'):
        manifest = prepare_case(args.case, args.output)
        if args.command == 'all':
            run_case(manifest)
    elif args.command == 'run':
        run_case(args.manifest, args.repeat)
    elif not verify_case(args.manifest):
        raise SystemExit(1)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print('STOP: '+str(error), file=sys.stderr)
        raise SystemExit(1)
