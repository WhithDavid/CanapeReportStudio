"""Per-user runtime settings; diagnostics never initialize ASAP3."""
import json
import os
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = Path(os.environ.get('LOCALAPPDATA', Path.home()))/'CanapeReportStudio'/'environment.json'

def defaults():
    python = ROOT/'.venv/Scripts/python.exe'
    return {'python':str(python if python.exists() else Path(sys.executable).with_name('python.exe')),
            'api':'', 'bridge':str(ROOT/'tools/bin/Asap3ReadOnlyProbe.exe'), 'transport':'dll'}

def load():
    result=defaults()
    if CONFIG.exists():
        data=json.loads(CONFIG.read_text(encoding='utf-8-sig'))
        result.update({k:v for k,v in data.items() if k in result and isinstance(v,str)})
    return result

def save(data):
    CONFIG.parent.mkdir(parents=True,exist_ok=True)
    tmp=CONFIG.with_suffix('.tmp')
    tmp.write_text(json.dumps({k:data[k] for k in defaults()},ensure_ascii=False,indent=2),encoding='utf-8')
    tmp.replace(CONFIG)

def detect():
    candidates=[]
    override=os.environ.get('CANAPE_API_DLL')
    if override:candidates.append(Path(override))
    directory=os.environ.get('CANAPE_API_DIR')
    if directory:candidates.append(Path(directory)/'CANapAPI64.dll')
    for base in [Path('C:/'),Path('D:/'),Path(os.environ.get('ProgramFiles','C:/Program Files'))]:
        if base.exists():
            for folder in base.glob('*CANape*'):
                candidates.extend(folder.glob('CANapeAPI/CANapAPI64.dll'))
            for folder in base.glob('Vector*'):
                candidates.extend(folder.glob('*CANape*/CANapeAPI/CANapAPI64.dll'))
    return sorted({str(p.resolve()) for p in candidates if p.is_file()})

def machine(path):
    with open(path,'rb') as stream:
        if stream.read(2)!=b'MZ':raise ValueError('不是 Windows PE 文件')
        stream.seek(60);offset=struct.unpack('<I',stream.read(4))[0]
        stream.seek(offset)
        if stream.read(4)!=b'PE\0\0':raise ValueError('无效 PE 文件')
        return struct.unpack('<H',stream.read(2))[0]

def resolve_api(data):
    chosen = data.get('api') or os.environ.get('CANAPE_API_DLL')
    if not chosen and os.environ.get('CANAPE_API_DIR'):
        chosen = Path(os.environ['CANAPE_API_DIR'])/'CANapAPI64.dll'
    if not chosen:
        found = detect()
        if len(found) != 1:
            raise ValueError('未找到唯一的 CANape API，请在运行环境设置中选择 CANapAPI64.dll')
        chosen = found[0]
    path = Path(chosen)
    if not path.is_absolute() or path.name.lower() != 'canapapi64.dll' or machine(path) != 0x8664:
        raise ValueError('请选择 x64 CANapAPI64.dll 的完整路径')
    return path.resolve()


def check(data):
    lines=[]
    direct = data.get('transport','dll') == 'dll'
    if direct:
        try:
            data = dict(data, api=str(resolve_api(data)))
        except Exception as exc:
            lines.append(str(exc))
    for key in (('python','api') if direct else ('python','bridge','api')):
        path=data[key]
        try:
            if machine(path)!=0x8664:raise ValueError('需要 x64 文件')
            lines.append(key+': x64 OK')
        except Exception as error:lines.append(key+': '+str(error))
    try:
        code='import tkinter,numpy,PIL,docx; from asammdf import MDF; print("Python dependencies OK")'
        run=subprocess.run([data['python'],'-c',code],capture_output=True,timeout=20)
        lines.append((run.stdout+run.stderr).decode(errors='replace'))
    except Exception as error:lines.append(str(error))
    # Read PE exports without loading or executing third-party DLL code.
    try:
        import pefile
        import re
        if direct:
            from asap_session import SIGNATURES
            required=set(SIGNATURES)
        else:
            required=set(re.findall(r'extern\s+\w+\s+(Asap3\w+)\(', (ROOT/'tools/Asap3ReadOnlyProbe.cs').read_text()))
        with pefile.PE(data['api']) as pe:
            exports={s.name.decode() for s in pe.DIRECTORY_ENTRY_EXPORT.symbols if s.name}
        missing=sorted(required-exports)
        lines.append('API 缺少函数: '+', '.join(missing) if missing else '所需 API 导出函数 OK')
    except Exception as error:lines.append('API 检查未完成: '+str(error))
    return '\n'.join(lines)

def add_tab(notebook):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    frame=ttk.Frame(notebook,padding=20);notebook.add(frame,text='运行环境设置')
    values={k:tk.StringVar(value=v) for k,v in load().items()}
    ttk.Label(frame,text='连接方式：dll = 单会话（默认）；bridge = 旧桥接（仅手动选择，不自动回退）').pack(anchor='w')
    ttk.Combobox(frame,textvariable=values['transport'],values=('dll','bridge'),state='readonly').pack(anchor='w')
    for key,label in [('python','Python 解释器'),('api','CANapAPI64.dll'),('bridge','旧桥接程序（仅 bridge 模式使用）')]:
        ttk.Label(frame,text=label).pack(anchor='w')
        row=ttk.Frame(frame);row.pack(fill='x',pady=6)
        ttk.Entry(row,textvariable=values[key]).pack(side='left',fill='x',expand=True)
        def choose(k=key):
            path=filedialog.askopenfilename(parent=frame,title='选择 '+k)
            if path:values[k].set(path)
        ttk.Button(row,text='选择文件',command=choose).pack(side='right')
    output=tk.Text(frame,height=12);output.pack(fill='both',expand=True,pady=10)
    def show(text):output.delete('1.0','end');output.insert('end',text)
    def autodetect():
        paths=detect()
        if len(paths)==1:values['api'].set(paths[0])
        show('\n'.join(paths) if paths else '未找到 API，请手动选择。')
        if len(paths)>1:messagebox.showinfo('多个版本','发现多个 API，请选择与当前 CANape 对应的 DLL。')
    def persist():
        save({k:v.get() for k,v in values.items()});show('已保存本机配置。Python 更改下次启动生效；不保存到工况模板。')
    def restore():
        for k,v in defaults().items():values[k].set(v)
        show('已恢复默认输入，点击保存后生效。')
    row=ttk.Frame(frame);row.pack(fill='x')
    for label,action in [('恢复默认',restore),('自动检测',autodetect),('检查环境',lambda:show(check({k:v.get() for k,v in values.items()}))),('保存设置',persist)]:
        ttk.Button(row,text=label,command=action).pack(side='left',padx=4)
