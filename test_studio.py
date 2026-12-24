"""Interface tests: real MDF and Word containers; only the live CANape bridge is simulated."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from asammdf import MDF,Signal
from docx import Document
from PIL import Image,ImageDraw

import studio
import workflow as w
import batch_jobs as jobs
import project_rules


class StudioTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.root=self.base/'Bench'
        self.root.mkdir()
        self.file=self.root/'台架 A.mf4'
        time=np.arange(501)/100
        with MDF() as mdf:
            mdf.append([Signal(samples=np.repeat([8,12,16],[100,200,201]),timestamps=time,name='Mode'),
                        Signal(samples=np.interp(time,[1,3],[0,25]),timestamps=time,name='Position')])
            mdf.save(self.file)
        self.cfg=w.ROOT/'projects/example.json'
        self.input=self.base/'intervals.json'
        w.save_json(self.input,[dict(file=self.file.name,cond='台架A',label='上升段',t1=1.,t2=3.)])
        self.bridge=patch.object(w,'probe',side_effect=AssertionError('unexpected bridge'))
        self.mock=self.bridge.start()
        self.addCleanup(self.bridge.stop)

    def call(self,*args,expected=0):
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            rc=studio.main(list(map(str,args)))
        self.assertEqual(output.getvalue().count('\n'),1)
        data=json.loads(output.getvalue())
        self.assertEqual(rc,expected,data)
        return data

    def plan(self):
        return Path(self.call('plan','--root',self.root,'--config',self.cfg,'--view','detail',
                              '--input',self.input,'--out',self.base)['plan'])

    def test_queries(self):
        self.assertEqual(self.call('signals','--file',self.file,'--filter','mode')['total'],1)
        result=self.call('events','--file',self.file,'--signal','Mode','--from',8,'--to',12)
        self.assertEqual(result['items'][0]['time'],1.)
        result=self.call('analyze','--file',self.file,'--signal','Position','--start',1,'--end',4)
        self.assertEqual(result['items'][0]['max_at'],3.)
        self.call('events','--file',self.file,'--signal','bad',expected=2)
        self.mock.assert_not_called()

    def test_safe_default(self):
        plan=self.plan()
        self.call('export','--plan',plan,'--project',self.base,'--execute',expected=2)
        self.call('export','--plan',plan,'--project',self.base,'--ids',0,'--execute',expected=2)
        result=self.call('export','--plan',plan,'--project',self.base,'--ids',1)
        self.assertFalse(result['executed'])
        self.assertEqual(result['prepared']['total'],1)
        self.call('verify','--plan',plan,expected=1)
        self.call('approve','--plan',plan,'--ids',1,'--reviewed',expected=2)
        self.mock.assert_not_called()

    def test_source_boundary(self):
        w.save_json(self.input,[dict(file='../other.mf4',cond='台架A',label='上升段',t1=1.,t2=3.)])
        plan=self.plan()
        result=self.call('status','--plan',plan,'--issues')
        self.assertEqual(result['total'],1)
        self.call('export','--plan',plan,'--project',self.base,'--all','--execute',expected=1)
        self.mock.assert_not_called()

    def test_configurable_motion(self):
        cfg=json.loads(json.dumps(project_rules.DEFAULT))
        cfg.update(id='Rig',root='Bench',filters=['台架'])
        del cfg['temperatures']
        rule=cfg['views']['accuracy']
        rule.update(signals=['Position','Mode'],state='Mode',position='Position',targets=[25],
                    prior=[8],start=12,via=[],end=[16],headings=['{cond} / {label}'])
        recipe=self.base/'config.json'
        w.save_json(recipe,cfg)
        plan=self.call('plan','--config',recipe,'--view','accuracy','--root',self.root,'--out',self.base)['plan']
        row=jobs.read(plan)['rows'][0]
        self.assertEqual((row['t1'],row['t2'],row['stable_deg']),(.99,3.,25.))
        self.assertEqual(row['headings'],['台架 A / 25°'])
        self.assertEqual(row['status'],jobs.READY)

    def test_replay_isolated_on_retry_and_unknown_submission(self):
        plan = self.plan()
        digest = w.fingerprint(self.file)
        manifest = jobs.prepare(plan, jobs.read(plan), 0, self.base.resolve())
        job = w.read_json(manifest)['jobs'][0]
        template = Path(job['cna'])
        # Simulate an old batch prepared with a direct source path.
        text = template.read_text(encoding='gbk')
        self.assertNotIn(str(self.file),text)
        template.write_text(text.replace('OrginalFileName=replay.mf4','OrginalFileName='+str(self.file)),encoding='gbk')
        data = w.read_json(manifest)
        data['jobs'][0]['cna_sha256'] = w.fingerprint(template)
        w.save_json(manifest,data)
        copies = []
        def simulate(manifest,log,script=None,*,session):
            if not script:
                return
            state = w.read_json(log.parent.parent/'state.json')
            copy = Path(state['replay'])
            copies.append(copy)
            self.assertNotEqual(copy.resolve(), self.file.resolve())
            self.assertEqual(w.fingerprint(copy), digest)
            script_text = script.read_text(encoding='gbk')
            cna = (log.parent/'display.cna').read_text(encoding='gbk')
            self.assertIn(w.quoted(copy),script_text)
            self.assertNotIn(w.quoted(self.file),script_text)
            self.assertNotIn(str(self.file),cna)
            self.assertEqual(cna.count('OrginalFileName='+str(copy)),2)
            with copy.open('ab') as stream:
                stream.write(bytes(8))  # Change bytes, leave actual signal data intact.
            if len(copies)>1:
                self.assertNotIn('CM_MEASURE_POINT',script_text)
                raise RuntimeError('unconfirmed submission')
            Image.new('RGB',(720,360),'black').save(log.parent/'image.png')
            (log.parent/'canape.csv').write_text('INITIALIZED '+state['token']+'\nEXPORTED '+state['token'])
        self.mock.side_effect = simulate
        w.run_case(manifest)
        self.assertFalse(copies[0].exists())
        self.assertTrue(w.read_json(manifest.parent/'summary.json')[0]['verification']['source_unchanged'])
        self.assertEqual(w.read_json(manifest.parent/'summary.json')[0]['verification']['replay_check'], 'signals_identical')
        with self.assertRaisesRegex(RuntimeError,'unconfirmed'):
            w.run_case(manifest, repeat=True)
        self.assertNotEqual(*copies)
        self.assertTrue(copies[1].exists())
        with self.assertRaisesRegex(RuntimeError,'uncertain'):
            w.run_case(manifest, repeat=True)
        self.assertEqual(len(copies),2)
        self.assertEqual(digest,w.fingerprint(self.file))

    def test_different_replay_samples_not_accepted(self):
        job=dict(mf4=str(self.file),source_sha256=w.fingerprint(self.file),profile={'signals':['Mode']})
        other=self.base/'other.mf4'
        with MDF() as mdf:
            mdf.append([Signal(samples=np.zeros(501),timestamps=np.arange(501)/100,name='Mode')])
            mdf.save(other)
        self.assertEqual(w.replay_status(job,other),'signal_mismatch')

    def test_source_changed_before_replay_never_submitted(self):
        plan = self.plan()
        manifest = jobs.prepare(plan, jobs.read(plan), 0, self.base.resolve())
        def change(manifest,log,script=None,*,session):
            self.assertIsNone(script)
            self.file.write_bytes(b'changed externally')
        self.mock.side_effect = change
        with self.assertRaisesRegex(RuntimeError, '副本'):
            w.run_case(manifest)
        self.mock.assert_called_once()

    def test_other_project_to_word(self):
        def bridge(manifest,log,script=None,*,session):
            if not script:return
            state=w.read_json(log.parent.parent/'state.json')
            txt=script.read_text(encoding='gbk')
            self.assertIn('SetDifferenceCursor(3.0,1)',txt)
            self.assertNotIn('CM_FIT_ABOVE',txt)
            pic=Image.new('RGB',(1280,720),'black')
            draw=ImageDraw.Draw(pic)
            for x,color in ((530,'cyan'),(940,'yellow')):
                draw.line((x,0,x,719),fill=color)
            pic.save(log.parent/'image.png')
            (log.parent/'canape.csv').write_text('INITIALIZED '+state['token']+'\nEXPORTED '+state['token'])
        self.mock.side_effect=bridge
        plan=self.plan()
        args=['export','--project',self.base,'--plan',plan,'--ids',1,'--execute']
        self.call(*args)
        self.call(*args)
        self.assertEqual(self.mock.call_count,2)
        self.assertEqual(self.call('verify','--plan',plan)['passed'],1)
        self.call('approve','--plan',plan,'--ids',1,'--reviewed')
        doc=Document()
        doc.add_paragraph('台架A - 上升段')
        doc.add_paragraph('')
        src=self.base/'template.docx'
        out=self.base/'out.docx'
        doc.save(src)
        self.call('insert','--plan',plan,'--report',src,'--out',out)
        self.assertEqual(len(Document(out).inline_shapes),1)
        self.assertEqual(len(Document(src).inline_shapes),0)
        self.call('insert','--plan',plan,'--report',src,'--out',out,expected=2)
        jobs.picture(plan,jobs.read(plan)['rows'][0]).write_bytes(b'changed')
        self.call('verify','--plan',plan,expected=1)
