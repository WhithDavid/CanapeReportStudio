"""Synthetic MF4, local project and fake native export: no CANape process."""
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest
import contextlib
import io
import json
import shutil

from asammdf import MDF, Signal
import numpy as np
from PIL import Image, ImageDraw
from docx import Document
import workflow as w
import opening_plan as op
import batch_jobs as jobs
import project_space as space
import rule_store as store
import studio
import word_check


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.root=self.base/'PPOD'
        folder=self.root/'Roomtemperature'
        folder.mkdir(parents=True)
        self.log=folder/'BackwardTilt_DoorPowerOpenClose_11Degrees20Percent.mf4'
        self.folder=self.base/'local'
        self.cfg=self.base/'cfg.json'
        cfg=w.read_json(w.ROOT/'projects/door.json')
        cfg['views']['speed']['targets']=[10]
        w.save_json(self.cfg,cfg)
        space.init(self.folder,self.cfg,self.root)
        self.generate()
        self.shadow=patch.object(w,'probe',side_effect=self.simulate)
        self.bridge=self.shadow.start()
        self.addCleanup(self.shadow.stop)

    def generate(self,sign=-1,final=9):
        t=np.arange(1201)/100
        door=np.repeat([9,2,3,5,6,final],[400,60,40,100,100,501])
        a=np.interp(t,[4,5,6,7],[0,10,10,0])
        with MDF() as f:
            vals={op.STATE:door,op.ANGLE:a,op.IMU:np.gradient(a)*100,op.SPEED:np.gradient(a)*20000,
                  'DemoPitch_deg':np.full_like(t,sign*11.2),'DemoRoll_deg':t*0}
            f.append([Signal(samples=y,timestamps=t,name=k) for k,y in vals.items()])
            f.save(self.log,overwrite=True)

    def call(self,*args,expected=0):
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            rc=studio.main(list(map(str,args)))
        result=json.loads(output.getvalue())
        self.assertEqual(expected,rc,result)
        return result

    def sync(self,*extra):
        return self.call('sync','--space',self.folder,'--view','speed',*extra)

    def flow(self,*extra,expected=0):
        return self.call('run','--space',self.folder,'--section','3.6.3','--temperature',25,
                         '--direction','BackwardTilt','--white-preview',*extra,expected=expected)

    def test_scoped_run_and_review_stops(self):
        self.assertEqual(self.call('scan','--space',self.folder)['logs'],1)
        self.assertEqual(self.flow(expected=1)['issues'],3)
        self.flow('--grade',99,expected=2)
        self.flow('--grade',15,expected=2)
        dry=self.flow('--grade',20)
        self.assertEqual(dry['next'],'export_sample')
        self.bridge.assert_not_called()
        args=['--grade',20,'--project',self.base,'--execute']
        plan=Path(dry['plan'])
        self.assertEqual(self.flow(*args)['next'],'confirm_sample')
        self.assertEqual(self.flow(*args)['submitted'],0)
        self.call('approve','--plan',plan,'--ids',1,'--reviewed')
        self.assertEqual(self.flow(*args)['next'],'review_batch')
        self.assertEqual(self.bridge.call_count,4)
        self.call('approve','--plan',plan,'--ids',2,'--reviewed')
        report=self.base/'report.docx'
        output=self.base/'draft.docx'
        doc=Document()
        for row in jobs.read(plan)['rows']:
            doc.add_paragraph(row['headings'][0])
            doc.add_paragraph()
        doc.save(report)
        meta=w.read_json(self.folder/'project.json')
        meta.update(report=str(report.resolve()),report_sha=w.fingerprint(report))
        w.save_json(self.folder/'project.json',meta)
        with patch.object(word_check,'probe') as check:
            self.assertEqual(self.flow('--grade',20,'--out',output)['next'],'done')
            check.assert_not_called()
            check.return_value={'status':'skipped','reason':'word_not_installed'}
            alt=self.base/'other.docx'
            result=self.flow('--grade',20,'--out',alt,'--word-check',expected=1)
            self.assertEqual(result['next'],'manual_layout')
            self.assertEqual(len(Document(alt).inline_shapes),2)
        self.assertEqual(self.bridge.call_count,4)

    def test_cross_condition_conflict_before_export(self):
        target=self.root/'Lowtemperature'
        target.mkdir()
        shutil.copyfile(self.log,target/self.log.name)
        result=self.flow('--grade',20,'--project',self.base,'--execute',expected=1)
        self.assertIn('不同工况',result['exceptions'][0]['reason'])
        self.bridge.assert_not_called()

    def test_word_guard(self):
        from docx.opc.constants import RELATIONSHIP_TYPE as RT
        doc=Document()
        path=self.base/'draft.docx'
        doc.save(path)
        rows=[dict(headings=['上坡20%'])]
        figure=dict(title='上坡20%',page=3,heading_page=3,width=400,area=420)
        with patch.object(word_check,'probe',return_value=dict(status='checked',figures=[figure])) as probe:
            self.assertEqual(word_check.inspect(path,rows)['status'],'passed')
            figure['page']=4
            self.assertEqual(word_check.inspect(path,rows)['failed'],1)
            doc.part.relate_to('https://example.invalid',RT.HYPERLINK,is_external=True)
            doc.save(path)
            self.assertIn('外部',word_check.inspect(path,rows)['reason'])
            self.assertEqual(probe.call_count,2)

    def simulate(self,manifest,log,script=None,*,session):
        if not script:
            return
        body=script.read_text(encoding='gbk')
        self.assertIn('SetGlobalCursor(0.1)',body)
        self.assertIn('SetDifferenceCursor(',body)
        token=w.read_json(log.parent.parent/'state.json')['token']
        img=Image.new('RGB',(1352,834),'white')
        draw=ImageDraw.Draw(img)
        draw.line((597,0,597,830),fill='cyan')
        draw.line((1188,0,1188,830),fill='yellow')
        for i,color in enumerate([(0,47,123),(159,26,32),(202,114,0),(0,81,24)]):
            draw.line((493,200+i*120,1320,310+i*120),fill=color,width=2)
        img.save(log.parent/'image.png')
        (log.parent/'canape.csv').write_text(f'INITIALIZED {token}\nEXPORTED {token}')

    def test_motion_cache_and_slope(self):
        first=self.sync()
        self.assertEqual(first['parsed'],1)
        with patch.object(op,'inspect',side_effect=AssertionError('cache missed')):
            self.assertEqual(self.sync()['cached'],1)
        rows=jobs.read(Path(first['plan']))['rows']
        self.assertEqual([(r['direction'],r['t1'],r['t2']) for r in rows],[('open',4,5),('close',6,7)])
        ranges=rows[0]['framing']['ranges']
        self.assertGreater(ranges[op.SPEED][1],2000)
        self.assertAlmostEqual(ranges[op.IMU][1]*50,ranges[op.SPEED][1])
        self.generate(sign=1)
        second=self.sync()
        self.assertNotEqual(first['plan'],second['plan'])
        self.assertEqual(second['counts'],{jobs.BLOCKED:1})
        self.assertIn('倾角冲突',(self.folder/'问题与解决.md').read_text(encoding='utf-8'))
        self.generate(final=1)
        self.assertEqual(self.sync()['counts'],{jobs.READY:1,jobs.BLOCKED:1})

    def test_sample_review_resume_and_insert(self):
        batch=self.sync('--file',self.log,'--white-preview')
        plan=Path(batch['plan'])
        cmd=['export','--plan',plan,'--project',self.base,'--execute']
        self.call(*cmd,'--all',expected=2)
        self.bridge.assert_not_called()
        self.call(*cmd,'--ids',1)
        self.call(*cmd,'--all',expected=2)
        self.assertEqual(self.call('queue','--plan',plan)['items'][0]['id'],1)
        archive=['sample','--space',self.folder,'--view','speed','--plan',plan,
                 '--id',1,'--confirmed','--note','白底速度样图']
        self.call(*archive,expected=2)
        self.call('approve','--plan',plan,'--ids',1,'--reviewed')
        first=self.call(*archive)
        self.assertEqual(self.call(*archive),first)
        summary=self.call('brief','--space',self.folder,'--section','3.6.3')
        self.assertEqual(summary['sample_count'],1)
        self.assertEqual(summary['samples'][0]['status'],'confirmed')
        self.assertTrue(summary['samples'][0]['white_preview'])
        self.call(*cmd,'--all')
        self.call('approve','--plan',plan,'--ids',2,'--reviewed')
        self.call(*cmd,'--all')
        self.assertEqual(self.bridge.call_count,4)
        doc=Document()
        rows=jobs.read(plan)['rows']
        for r in rows:
            doc.add_paragraph(r['headings'][0])
            doc.add_paragraph('')
        src=self.base/'example.docx'
        target=self.base/'result.docx'
        doc.save(src)
        self.call('insert','--plan',plan,'--report',src,'--out',target)
        self.assertEqual(len(Document(target).inline_shapes),2)
        self.assertEqual([p.text for p in Document(target).paragraphs],[p.text for p in doc.paragraphs])
        expanded=self.sync('--white-preview')
        self.assertEqual(expanded['reused'],2)
        self.assertEqual(self.sync()['reused'],0)
        jobs.picture(plan,rows[0]).write_bytes(b'bad')
        self.call('verify','--plan',plan,expected=1)
        self.assertNotEqual(plan,Path(self.sync('--file',self.log,'--white-preview')['plan']))

    def test_notes_and_invalidations(self):
        self.call('record','--space',self.folder,'--kind','requirement','--text','新规范')
        first=self.sync()
        self.call('verify','--plan',first['plan'],'--limit',1,expected=1)
        history=self.call('brief','--space',self.folder)['history']
        self.assertIn('新规范',history['需求记录.md'][-1])
        self.assertIn('#2',history['问题与解决.md'][-1])
        catalog=w.read_json(self.folder/'common.json')
        path=self.folder/'rules'/catalog['rule_files']['accuracy']
        cfg=w.read_json(path)
        cfg['max_drift']=2
        w.save_json(path,cfg)
        self.assertTrue(self.sync()['resumed'])
        path=self.folder/'rules'/catalog['rule_files']['speed']
        cfg=w.read_json(path)
        cfg['focus']['min_margin']=.35
        w.save_json(path,cfg)
        self.call('prepare','--plan',first['plan'],'--project',self.base,expected=2)
        self.assertNotEqual(first['plan'],self.sync()['plan'])
        self.bridge.assert_not_called()

    def test_duplicate_log_is_not_another_condition(self):
        copy=self.root/'Hightemperature'
        copy.mkdir()
        shutil.copyfile(self.log,copy/self.log.name)
        self.assertEqual(self.sync()['counts'],{jobs.BLOCKED:4})

    def test_legacy_migration_preserves_plan_and_cache(self):
        old=self.base/'old'
        old.mkdir()
        for name in ('index','batches','samples'):
            (old/name).mkdir()
        for name in ('project.json','progress.json',*set(space.FILES.values())):
            shutil.copyfile(self.folder/name,old/name)
        shutil.copyfile(self.cfg,old/'rules.json')
        self.folder=old
        plan=Path(self.sync()['plan'])
        before=w.fingerprint(plan)
        self.assertTrue(self.call('split','--space',old)['changed'])
        self.assertFalse(self.call('split','--space',old)['changed'])
        self.assertEqual(w.fingerprint(old/'legacy/rules.json'),w.fingerprint(self.cfg))
        self.assertEqual(store.load(old/'common.json'),w.read_json(self.cfg))
        self.assertEqual(self.sync()['cached'],1)
        self.assertEqual(self.sync()['plan'],str(plan))
        self.assertEqual(w.fingerprint(plan),before)
        self.call('prepare','--plan',plan,'--project',self.base)
        self.bridge.assert_not_called()

    def test_only_selected_rule_loaded(self):
        brief=self.call('brief','--space',self.folder,'--section','3.6.3')
        self.assertEqual(brief['view'],'speed')
        other=self.call('brief','--space',self.folder,'--section','3.3')
        w.save_json(Path(other['rule']),{'view_id':'wrong'})
        self.assertEqual(self.flow('--grade',20)['counts'],{jobs.READY:2})
        self.call('sync','--space',self.folder,'--view','accuracy',expected=2)
        self.call('brief','--space',self.folder,'--section','99',expected=2)
        self.assertEqual(self.call('scan','--space',self.folder)['logs'],1)
        self.assertEqual(set(store.read(self.folder,'speed')['views']),{'speed'})
        self.call('plan','--config',brief['common'],'--view','speed','--file',self.log,'--out',self.base)

    def test_shared_defaults_and_path_guard(self):
        path=self.folder/'common.json'
        cfg=w.read_json(path)
        plan=Path(self.sync()['plan'])
        cfg['motion_defaults']['tolerance']=2
        w.save_json(path,cfg)
        self.assertEqual(store.read(self.folder,'accuracy')['views']['accuracy']['tolerance'],2)
        self.call('prepare','--plan',plan,'--project',self.base,expected=2)
        self.assertNotEqual(str(plan),self.sync()['plan'])
        cfg['rule_files']['speed']='../project.json'
        w.save_json(path,cfg)
        self.call('brief','--space',self.folder,'--view','speed',expected=2)
        self.bridge.assert_not_called()

    def test_reference_requires_separate_approval(self):
        src=self.base/'original.jpg'
        Image.new('RGB',(80,40),'black').save(src)
        cmd=['sample','--space',self.folder,'--view','accuracy','--reference',src,'--note','参考']
        self.call(*cmd,'--confirmed',expected=2)
        stored=self.call(*cmd)
        self.assertEqual(stored['role'],'reference')
        self.assertEqual(src.read_bytes(),Path(stored['path']).read_bytes())
        self.assertEqual(self.call('brief','--space',self.folder,'--view','speed')['sample_count'],0)
        self.assertEqual(self.call('brief','--space',self.folder,'--section','3.3')['samples'][0]['status'],'reference')

    def test_sample_status_separate_from_task_approval(self):
        folder=self.folder/'samples'/'speed'
        folder.mkdir()
        image=folder/'example.png'
        Image.new('RGB',(80,40),'white').save(image)
        spec=space.spec(store.read(self.folder,'speed'),'speed',True)
        w.save_json(folder/'index.json',[dict(file=image.name,sha256=w.fingerprint(image),
            role='confirmed',note='white',spec=spec,white_preview=True)])
        def status():
            return self.call('brief','--space',self.folder,'--view','speed')['samples'][0]['status']
        self.assertEqual(status(),'confirmed')
        self.assertEqual(self.sync('--white-preview')['counts'],{jobs.READY:2})
        path=self.folder/'common.json'
        cfg=w.read_json(path)
        cfg['window']['before']=5
        w.save_json(path,cfg)
        self.assertEqual(status(),'outdated')
        image.write_bytes(b'changed')
        self.assertEqual(status(),'missing_or_changed')

    def test_one_read_and_missing_trace(self):
        plan=Path(self.sync('--white-preview')['plan'])
        with patch('asammdf.MDF',wraps=MDF) as mdf:
            self.call('prepare','--plan',plan,'--project',self.base)
            self.assertEqual(mdf.call_count,1)
        img=Image.new('RGB',(1352,834),'white')
        draw=ImageDraw.Draw(img)
        draw.line((597,0,597,830),fill='cyan')
        draw.line((1188,0,1188,830),fill='yellow')
        img.save(self.base/'empty.png')
        with self.assertRaisesRegex(ValueError,'缺线'):
            jobs.images.check_picture(self.base/'empty.png',None,jobs.read(plan)['rows'][0])
