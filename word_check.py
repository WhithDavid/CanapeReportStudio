"""Opt-in pagination check for trusted, newly generated local drafts only."""
import json
import os
from pathlib import Path
import subprocess
from zipfile import ZipFile

from lxml import etree

from batch_images import normalize
from prepare import fingerprint


def preflight(path):
    if path.suffix.lower()!='.docx' or str(path).startswith('\\\\'):
        raise ValueError('只允许本地 DOCX 审核稿')
    parser=etree.XMLParser(resolve_entities=False,no_network=True)
    with ZipFile(path) as doc:
        for name in doc.namelist():
            part=name.lower()
            if ('vbaproject' in part or '/embeddings/' in part or '/activex/' in part or
                    (part=='[content_types].xml' and b'macroenabled' in doc.read(name).lower())):
                raise ValueError('文档包含宏或嵌入对象')
            if part.endswith('.rels'):
                for rel in etree.fromstring(doc.read(name),parser):
                    if rel.get('TargetMode','').lower()=='external':
                        raise ValueError('文档包含外部关系')
            if part.startswith('word/') and part.endswith('.xml'):
                xml=etree.fromstring(doc.read(name),parser)
                fields=''.join(xml.xpath('//*[local-name()="instrText"]/text() | //@*[local-name()="instr"]')).upper()
                if any(tag in fields for tag in ('DDE','INCLUDETEXT','INCLUDEPICTURE','DATABASE','LINK ')):
                    raise ValueError('文档包含外部域')


def probe(path):
    if os.name!='nt':
        return {'status':'skipped','reason':'requires_windows'}
    exe=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    script=Path(__file__).with_name('tools')/'CheckLayout.ps1'
    result=subprocess.run([str(exe),'-NoProfile','-NonInteractive','-File',str(script),str(path)],
        capture_output=True,timeout=120,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        return {'status':'skipped','reason':'word_or_script_unavailable'}
    return json.loads(result.stdout.decode('utf-8-sig'))


def inspect(draft,rows):
    try:
        path=Path(draft).resolve()
        before=fingerprint(path)
        preflight(path)
        report=probe(path)
        if fingerprint(path)!=before:
            return dict(status='review',reason='draft_changed')
        if report['status']!='checked':
            return report
        pages=set()
        failed=[]
        for i,row in enumerate(rows,1):
            aliases={normalize(title) for title in row['headings']}
            matches=[fig for fig in report['figures'] if normalize(fig['title']) in aliases]
            if (len(matches)!=1 or matches[0]['page']<1 or matches[0]['page']!=matches[0]['heading_page']
                    or matches[0]['width']<=0 or matches[0]['width']>matches[0]['area']+1):
                failed.append(i)
            else:
                pages.add(matches[0]['page'])
        return dict(status='review' if failed else 'passed',checked=len(rows),
                    pages=sorted(pages),failed=len(failed),first_failed=failed[:5])
    except subprocess.TimeoutExpired:
        return dict(status='review',reason='word_timeout_check_background_process')
    except Exception as exc:
        return dict(status='review',reason=str(exc)[:160])
