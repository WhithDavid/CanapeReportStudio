"""Check native PNGs, retain originals and place only reviewed figures in a draft."""
from pathlib import Path
from io import BytesIO
import re
import workflow as w


def check_picture(source, target, row):
    import numpy as np
    from PIL import Image
    preview = row.get('white_preview',False)
    result = w.image_check(source,not preview)
    if not result['ok']:
        raise ValueError('原图不完整或非黑底')
    with Image.open(source) as im:
        pic = im.convert('RGB')
    width,height = pic.size
    if width<600 or height<250 or abs(width/height-row['ratio'])>.12:
        raise ValueError(f'图片尺寸异常 {width}×{height}')
    rgb = np.asarray(pic)
    # Identify the dark plot independently of the white legend. Never remove plot rows.
    dark = rgb.max(axis=2)<55
    rows = np.flatnonzero(dark[:,int(width*.60):int(width*.96)].mean(axis=1)>.52)
    if preview and result['dark_ratio']<.1:
        if (rgb[int(.1*height):int(.9*height),int(width*.6):].min(axis=2)>205).mean()<.55:
            raise ValueError('白底预览绘图区异常')
        rows=np.arange(int(.04*height),int(.93*height))
    if len(rows)<.65*height:
        raise ValueError('有效绘图区不足')
    top = int(rows[0])
    cut = 0
    if 3<top<height*.14:
        band = rgb[:top,:,:].astype(int)
        blue = (band[:,:,2]-band[:,:,0]>10) & (band[:,:,0]>80)
        if (blue.mean(axis=1)>.55).sum()>=2:
            cut = top-1
    red,green,blue = rgb[rows].astype(int).transpose(2,0,1)
    def line(mask):
        cols = np.flatnonzero(mask.mean(axis=0)>.49)
        groups = np.split(cols,np.flatnonzero(np.diff(cols)>3)+1)
        if len(groups)!=1 or not cols.size:
            raise ValueError('双游标缺失或不唯一，请核对配色和原图')
        return int(np.median(cols))
    first = line((green>85)&(blue>85)&(red<green*.55)&(red<blue*.55))
    last = line((red>100)&(green>95)&(blue<red*.55)&(abs(red-green)<55))
    if last-first<4:
        raise ValueError('游标顺序或间距错误')
    if row.get('framing'):
        seg=row['segment']
        fraction=(row['t2']-row['t1'])/(seg['end']-seg['start'])
        # Estimate the plot from the known time span and cursor spacing, not desktop pixels.
        plot_width=(last-first)/fraction
        start=first-(row['t1']-seg['start'])*plot_width/(seg['end']-seg['start'])
        if not (.35*width<=plot_width<=.94*width and start>=.06*width and
                .94*width<=start+plot_width<=1.03*width and first>start and last<width):
            raise ValueError('游标偏移或动作占比不符，请检查时间窗')
        # Native printing darkens the palette. Compare colour proportions, not brightness.
        band=rgb[rows,first+4:last-4].astype('float32')
        if not band.size:
            raise ValueError('有效曲线区域不足')
        peak=band.max(axis=2)
        normalized=band/(peak[:,:,None]+.01)
        for name,c in zip(row['signals'],row.get('colors',[])):
            ref=np.array([c%256,c//256%256,c//65536],dtype='float32')
            if ref.max()==0 or np.ptp(ref)<30:
                continue
            mask=(peak>40)&(np.abs(normalized-ref/ref.max()).max(axis=2)<.09)
            if np.count_nonzero(mask.any(axis=0))<.05*band.shape[1]:
                raise ValueError('未找到足够对应颜色的曲线，检查打印配色、遮挡或缺线：'+name)
    if target is None:
        return dict(positions=[first,last],size=[width,height])
    if not target.exists():
        with target.open('xb') as stream:
            pic.crop((0,cut,width,height)).save(stream,format='PNG')
    else:
        raise FileExistsError(target)
    return dict(crop=cut,positions=[first,last],size=[width,height-cut],image_sha=w.fingerprint(target))


def normalize(text):
    return re.sub(r'\s+','',text).translate(str.maketrans('（）：','():')).replace('°C','℃')


def heading(text):
    text = normalize(text)
    m = re.fullmatch(r'PPOD车门(?:电动)?(小角度|10°|40°|60°)(?:电动)?开门(精度|运行速度\(时间\))测试数据:\(([^()]+)\)',text)
    if m:
        angle = 10 if m[1]=='小角度' else int(m[1][:-1])
        return ('accuracy' if m[2]=='精度' else 'timing',m[3],angle)


def fill(source,target,entries):
    """Write to a new file only. No heading-order fallback or image replacement."""
    from docx import Document
    from docx.shared import Mm
    from docx.oxml.ns import qn
    from collections import defaultdict
    from hashlib import sha256
    if Path(target).suffix.lower()!='.docx' or Path(target).exists():
        raise ValueError('请选择新的 .docx 文件名，不覆盖已有文档')
    doc = Document(source)
    paras = doc.paragraphs
    slots = defaultdict(list)
    widths = {}
    aliases = {}
    for _,row,_ in entries:
        key=(row['view'],row['cond'],row['angle'],row.get('direction'))
        for label in row.get('headings',[]):
            label=normalize(label)
            if label in aliases and aliases[label]!=key:
                raise ValueError('多个任务匹配同一标题：'+label)
            aliases[label]=key
    def occupied(p):
        return bool(p._p.xpath('.//w:drawing|.//w:pict|.//w:object|.//w:fldChar|.//w:br|.//w:sectPr'))
    for i,p in enumerate(paras):
        key = aliases.get(normalize(p.text)) if aliases else heading(p.text)
        if key:
            if len(key)==3:
                key=(*key,None)
            slots[key].append(i+1)
            if i+1==len(paras):continue
            extent = paras[i+1]._p.xpath('.//wp:inline/wp:extent')
            if extent:
                widths.setdefault(key[0],int(extent[0].get('cx')))
    limit = min((int(s.page_width-s.left_margin-s.right_margin) for s in doc.sections
                 if None not in (s.page_width,s.left_margin,s.right_margin)),default=Mm(145))
    added,skipped = {},{}
    for index,row,path in entries:
        key = (row['view'],row['cond'],row['angle'],row.get('direction'))
        matches = slots.get(key,[])
        if len(matches)!=1:
            skipped[index]=f'标题匹配 {len(matches)} 处'
            continue
        pos = matches[0]
        if pos==len(paras):
            skipped[index]='标题后无空段'
            continue
        p = paras[pos]
        if p.text.strip() or occupied(p) or paras[pos-1]._p.getnext() is not p._p or occupied(paras[pos-1]):
            skipped[index]='已有内容或未找到紧邻空段'
            continue
        data = Path(path).read_bytes()
        if sha256(data).hexdigest()!=row['image_sha']:
            raise ValueError('已确认的图片发生变化，请重新检查')
        paras[pos-1].paragraph_format.keep_with_next=True
        p.add_run().add_picture(BytesIO(data),width=min(limit,widths.get(row['view'],Mm(145))))
        added[index]=(pos,row['image_sha'])
    if added:
        buf = BytesIO()
        doc.save(buf)
        buf.seek(0)
        verify = Document(buf)
        checked = verify.paragraphs
        if [p.text for p in paras]!=[p.text for p in checked]:
            raise ValueError('插图后正文不一致')
        for pos,digest in added.values():
            ref = checked[pos]._p.xpath('.//a:blip')[0].get(qn('r:embed'))
            if sha256(verify.part.related_parts[ref].blob).hexdigest()!=digest:
                raise ValueError('插入后图片校验失败')
        with Path(target).open('xb') as stream:
            stream.write(buf.getbuffer())
    return list(added),skipped
