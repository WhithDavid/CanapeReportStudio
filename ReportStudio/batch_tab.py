"""Batch controls. CANape actions run only from the explicit export button."""
import json
import os
import threading
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
import model
import batch_jobs as jobs
import opening_plan as op
import workflow

SECTIONS={'3.3 开门精度 · 2 信号':'accuracy','3.6.3 开门运行时间 · 4 信号':'timing'}


class BatchTab:
    def __init__(self,app):
        self.app=app
        self.plan=None
        self.data=None
        self.cancel=threading.Event()
        tab=ttk.Frame(app.tabs,padding=10)
        app.tabs.add(tab,text='  PPOD 批量出图与 Word  ')
        options=ttk.LabelFrame(tab,text='新批次设置 · 使用配置页的工程、图片比例、图例宽度和固定范围',padding=8)
        options.pack(fill='x')
        self.section=tk.StringVar(value=next(iter(SECTIONS)))
        self.axis=tk.StringVar(value='独立自适应 (B)')
        for variable,values in [(self.section,SECTIONS),(self.axis,model.AXES)]:
            ttk.Combobox(options,textvariable=variable,values=list(values),width=25,state='readonly').pack(side='left',padx=4)
        def button(parent,text,fn):
            app.button(parent,text,fn).pack(side='left',padx=3)
        button(options,'设置范围',lambda:self.ranges(True))
        button(options,'扫描 PPOD 目录',lambda:self.create(False))
        button(options,'导入同事清单',lambda:self.create(True))
        line=ttk.Frame(tab);line.pack(fill='x',pady=8)
        button(line,'打开批次',self.open)
        button(line,'取消选择',lambda:self.tree.selection_remove(*self.tree.selection()))
        button(line,'导出所选 / 续跑',self.export)
        ttk.Button(line,text='本张后暂停',command=self.cancel.set).pack(side='left')
        button(line,'查看图片',self.preview)
        button(line,'确认所选图片',self.approve)
        button(line,'插入 Word 副本',self.fill)
        button(line,'批次目录',lambda:self.plan and os.startfile(self.plan.parent))
        self.summary=tk.StringVar(value='新建时先选 PPOD 文件夹，再选批次保存位置。打开批次请选择本软件保存的 plan.json。')
        ttk.Label(tab,textvariable=self.summary,style='Hint.TLabel').pack(anchor='w',pady=(0,6))
        box=ttk.Frame(tab);box.pack(fill='both',expand=True)
        cols=['状态','工况','角度','蓝 / s','黄 / s','时长 / s','终点 °','停稳 °','说明']
        self.tree=ttk.Treeview(box,columns=cols,show='headings',selectmode='extended')
        for name,width in zip(cols,[80,128,55,94,94,84,74,74,300]):
            self.tree.heading(name,text=name)
            self.tree.column(name,width=width,minwidth=45,stretch=name=='说明')
        scroll=ttk.Scrollbar(box,command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y');self.tree.pack(fill='both',expand=True)
        self.tree.tag_configure('problem',foreground='#ad3d11')
        self.tree.bind('<Double-1>',lambda e:self.preview())
        self.tree.bind('<<TreeviewSelect>>',lambda e:self.details())
        self.tree.bind('<Escape>',lambda e:self.tree.selection_remove(*self.tree.selection()))
        self.detail=tk.StringVar()
        ttk.Label(tab,textvariable=self.detail,wraplength=1000).pack(anchor='w',pady=5)
        ttk.Label(tab,text='不选行时续跑全部未完成项；Ctrl / Shift 多选。待核项不出图。Word 只使用本批已确认图片，已有内容不替换。',style='Hint.TLabel').pack(anchor='w')

    def ranges(self,batch):
        values=json.loads(self.app.vars['axis_ranges'].get())
        names=[key+'._Copy1' for key in op.VIEWS[SECTIONS[self.section.get()]]] if batch else self.app.signals
        if not names:
            messagebox.showinfo('范围','请先选择观测量');return
        win=tk.Toplevel(self.app.root);win.title('独立固定范围 · 每行填写最小值和最大值')
        win.transient(self.app.root);win.grab_set()
        fields=[]
        body=ttk.Frame(win,padding=10);body.pack()
        page=tk.IntVar(value=0)
        for name in names:
            pair=[]
            for value in values.get(name,('','')):
                pair.append(tk.StringVar(value=value))
            fields.append((name,pair))
        def draw():
            for child in body.winfo_children():child.destroy()
            for i,(name,pair) in enumerate(fields[page.get():page.get()+12]):
                ttk.Label(body,text=name).grid(row=i,column=0,sticky='w')
                for j,v in enumerate(pair):
                    ttk.Entry(body,width=14,textvariable=v).grid(row=i,column=j+1,padx=4,pady=3)
        def save():
            try:
                for name,(lo,hi) in fields:
                    values[name]=[float(lo.get()),float(hi.get())]
                workflow.validate_profile(dict(signals=names,axis_mode='fixed',ranges=values))
            except ValueError as exc:
                messagebox.showerror('请填写所有上下限',str(exc),parent=win);return
            self.app.vars['axis_ranges'].set(json.dumps(values,ensure_ascii=False))
            (self.axis if batch else self.app.vars['export_axis']).set('独立固定范围')
            win.destroy()
        def flip(step):
            if 0<=page.get()+step<len(fields):
                page.set(page.get()+step);draw()
        draw()
        if len(fields)>12:
            for title,step in [('上一页',-12),('下一页',12)]:
                ttk.Button(win,text=title,command=lambda n=step:flip(n)).pack(side='left')
        ttk.Button(win,text='应用',command=save).pack(pady=8)

    def create(self,external):
        source=None
        if external:
            source=filedialog.askopenfilename(title='选择同事的 plan.json',filetypes=[('JSON','*.json')])
            if not source:return
        root=filedialog.askdirectory(title='选择 PPOD 文件夹，包含温度子目录')
        if not root:return
        parent=filedialog.askdirectory(title='选择保存批次的位置',initialdir=self.app.vars['save_directory'].get() or root)
        if not parent:return
        view=SECTIONS[self.section.get()]
        try:
            cfg=model.display_settings(dict(self.app.collect(),export_axis=self.axis.get()))
            workflow.validate_profile(dict(cfg,signals=[k+'._Copy1' for k in op.VIEWS[view]]))
        except Exception as exc:
            messagebox.showerror('检查版式',str(exc));return
        def work():
            plan=jobs.new_batch(parent,root,view,cfg,source,lambda msg:self.app.queue.put(('batch_progress',msg)))
            return 'batch',(plan,jobs.read(plan),'')
        self.app.start_worker(work,'正在离线核对 MF4…')

    def open(self):
        path=filedialog.askopenfilename(title='打开已有批次',filetypes=[('Plan','plan.json')])
        if path:
            try:self.finish(Path(path),jobs.read(path),'')
            except Exception as exc:messagebox.showerror('打开失败',str(exc))

    def show_row(self,i,r):
        def num(k):return f'{r[k]:.5f}' if k in r else '—'
        dt=f"{r['t2']-r['t1']:.5f}" if 't1' in r else '—'
        values=(r['status'],r['cond'],r['angle'],num('t1'),num('t2'),dt,num('end_deg'),num('stable_deg'),r.get('issue') or r.get('detail',''))
        tags=('problem',) if r['status'] in (jobs.BLOCKED,jobs.FAILED) else ()
        if self.tree.exists(str(i)):self.tree.item(str(i),values=values,tags=tags)
        else:self.tree.insert('','end',iid=str(i),values=values,tags=tags)

    def finish(self,plan,data,msg):
        self.plan,self.data=plan,data
        self.app.current_run=plan.parent
        self.tree.delete(*self.tree.get_children())
        self.detail.set('')
        for i,row in enumerate(data['rows']):self.show_row(i,row)
        counts=Counter(r['status'] for r in data['rows'])
        mode=next(k for k,v in model.AXES.items() if v==data['display']['axis_mode'])
        self.summary.set(f'{plan.parent.name} · {mode}  |  '+'    '.join(f'{k} {n}' for k,n in counts.items()))
        self.app.status.set('批次已保存')
        if msg:messagebox.showinfo('批量任务',msg)

    def progress(self,payload):
        if isinstance(payload,str):self.app.status.set(payload);return
        i,row=payload
        self.data['rows'][i]=row;self.show_row(i,row)
        self.app.status.set(f"{i+1}/{len(self.data['rows'])} · {row['status']}")

    def selected(self):
        return [int(k) for k in self.tree.selection()]

    def details(self):
        indices=self.selected()
        if indices:
            row=self.data['rows'][indices[0]]
            self.detail.set(row['file']+'    '+(row.get('issue') or row.get('detail','')))

    def preview(self):
        if not self.selected():return
        row=self.data['rows'][self.selected()[0]]
        if row.get('image'):
            path=jobs.picture(self.plan,row)
            if path.exists():os.startfile(path);return
        self.details()

    def export(self):
        if not self.plan:return
        project=self.app.vars['project'].get()
        selected=self.selected()
        if not messagebox.askyesno('原生导出','确认工程正确、ASAP3 已启用且测量已停止。将替换 FILE1 并创建图窗，不启动测量或写 ECU。\n'+project+'\n'+('仅处理选中行' if selected else '续跑全部未完成任务')+'？'):return
        self.cancel.clear()
        def work():
            try:
                data=jobs.export(self.plan,project,selected,lambda i,r:self.app.queue.put(('batch_progress',(i,r))),self.cancel.is_set)
                return 'batch',(self.plan,data,'已暂停' if self.cancel.is_set() else '已完成本轮处理，请查看列表中的失败或待核项。')
            except Exception as exc:
                return 'batch',(self.plan,jobs.read(self.plan),'本轮已停止：'+str(exc))
        self.app.start_worker(work,'原生批量导出中…')

    def approve(self):
        indices=self.selected()
        if not indices:return
        if messagebox.askyesno('图片复核','已检查选中图片的工况、信号、游标和无编号波形，允许插入 Word 草稿？'):
            self.app.start_worker(lambda:('batch',(self.plan,jobs.approve(self.plan,indices),'')),'正在核对源文件…')

    def fill(self):
        if not self.plan:return
        source=filedialog.askopenfilename(title='选择 PPOD 报告原件',filetypes=[('Word','*.docx')])
        if not source:return
        target=filedialog.asksaveasfilename(title='另存 Word 草稿，不覆盖已有文件',initialfile=Path(source).stem+'_插图草稿.docx',defaultextension='.docx')
        if not target:return
        self.app.start_worker(lambda:('batch',(self.plan,*jobs.insert(self.plan,source,target))),'正在匹配标题与复核嵌图…')
