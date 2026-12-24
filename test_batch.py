import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from docx import Document
from PIL import Image, ImageDraw
import numpy as np
import batch_jobs as jobs
import batch_images as images
import opening_plan as op
import workflow as w


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def test_window(self):
        seg=op.window(10,14,1,50)
        self.assertAlmostEqual(seg['end']-seg['start'],8.5)
        self.assertEqual(op.window(1,5,1,5)['end'],5)
        with self.assertRaises(ValueError):
            w.segment_values(dict(start=0,end=3,cursor=2,difference=1))

    def test_cursors(self):
        job=dict(title='Test',layout='Layout',cna='a.cna',mf4='b.mf4',
                 profile=dict(axis_mode='fit_above'),segment=op.window(1,2,0,5))
        text=w.make_script(job,self.root,True,'token')
        for word in ('SetGlobalCursorMode(2)','SetDifferenceCursor(2.0,1)','CM_FIT_ABOVE','GetDifferenceCursor(actual)'):
            self.assertIn(word,text)
        self.assertLess(text.index('GetDifferenceCursor'),text.index('ExportWindow('))
        self.assertNotIn('CM_MEASURE_DIFF',text)

    def test_axes(self):
        target=self.root/'cfg.cna'
        p=dict(signals=['a','b'],axis_mode='fixed',ranges={'a':[-4,11],'b':[0,90]},hide_title=True)
        w.validate_profile(p)
        w.native_config('example.mf4',p['signals'],'win','layout',op.window(1,2,0,5),p,[0,90],target)
        c=target.read_text(encoding='gbk')
        self.assertNotIn('[Y_COMMON_AXIS_1]',c)
        self.assertEqual(c.count('YAxis_ID=0'),2)
        self.assertIn('YMin=-4',c)
        self.assertIn('MARKER_TIME_2=2000000000',c)
        self.assertIn('ShowWindowTitle=0',c)
        with self.assertRaises(ValueError):w.validate_profile(dict(p,ranges={}))

    def test_no_cross_mapping(self):
        self.assertEqual(op.condition('PPOD/Roomtemperature/RightTilt_5Degrees10Percent.mf4'),'25℃右倾10%')
        with self.assertRaises(ValueError):op.condition('DPOD/Lowtemperature/FlatGroud/OpenDoor.mf4')
        folder=self.root/'PPOD';folder.mkdir()
        plan=self.root/'import.json'
        w.save_json(plan,[dict(file='DPOD/Roomtemperature/FlatGroud/OpenDoor.mf4',
                             rel='Roomtemperature/FlatGroud/OpenDoor.mf4',cond='25℃平地',angle=10)])
        self.assertIn('冲突',op.create(folder,'timing',plan)[0]['issue'])

    def test_independent_motion(self):
        def sig(y):
            return SimpleNamespace(timestamps=np.arange(201)/100,samples=y,invalidation_bits=None)
        s=sig(np.repeat([9,2,3,5],[10,70,20,101]))
        a=sig(np.interp(s.timestamps,[.1,1],[0,60]))
        data={op.STATE:('s',s),op.ANGLE:('a',a)}
        result=list(op.events(data,'timing'))
        self.assertEqual([r['angle'] for r in result],[60])
        self.assertEqual(result[0]['t1'],.1)
        self.assertEqual(next(op.events(data,'accuracy'))['t1'],.09)
        s.samples[80:100]=6
        self.assertFalse(list(op.events(data,'timing')))

    def test_review_crop_and_word(self):
        original=self.root/'native.png'
        img=Image.new('RGB',(1200,600),'black')
        draw=ImageDraw.Draw(img)
        draw.rectangle((0,0,1199,31),fill=(170,191,214))
        draw.line((600,32,600,580),fill='cyan')
        draw.line((900,32,900,580),fill='yellow')
        img.save(original)
        target=self.root/'picture.png'
        row=dict(ratio=2,cond='25℃右倾10%',angle=10,view='timing')
        row.update(images.check_picture(original,target,row))
        self.assertEqual(row['crop'],31)
        img=Image.new('RGB',(1200,600),'black');img.save(original)
        with self.assertRaises(ValueError):images.check_picture(original,self.root/'bad.png',row)
        doc=Document()
        doc.add_paragraph('PPOD车门10°电动开门运行速度（时间）测试数据：(25℃右倾10%)')
        doc.add_paragraph('')
        doc.add_paragraph('PPOD车门电动40°开门运行速度（时间）测试数据：(25℃右倾10%)')
        doc.add_picture(str(target))
        source=self.root/'source.docx';doc.save(source)
        before=w.fingerprint(source)
        output=self.root/'draft.docx'
        added,skipped=images.fill(source,output,[(0,row,target),(1,dict(row,angle=40),target)])
        self.assertEqual(added,[0]);self.assertIn(1,skipped)
        self.assertEqual(len(Document(output).inline_shapes),2)
        self.assertEqual(w.fingerprint(source),before)
        with self.assertRaises(ValueError):images.fill(source,source,[])
        self.assertEqual(images.heading('PPOD车门小角度电动开门精度测试数据：（25℃平地）'),('accuracy','25℃平地',10))

    def test_offline_pipeline_with_mock_bridge(self):
        from asammdf import MDF, Signal
        base=self.root/'PPOD'
        folder=base/'Roomtemperature'/'FlatGroud'
        folder.mkdir(parents=True)
        t=np.arange(501)/100
        with MDF() as m:
            m.append([Signal(samples=np.repeat([9,2,3,5],[150,70,30,251]),timestamps=t,name=op.STATE),
                      Signal(samples=np.interp(t,[1.5,2.5],[0,10]),timestamps=t,name=op.ANGLE)])
            m.save(folder/'OpenDoor.mf4')
        plan=jobs.new_batch(self.root,base,'accuracy',dict(axis_mode='fit_above',paper_mm=[297,148.5]))
        def simulate(manifest,log,script=None,*,session):
            if not script:return
            state=w.read_json(log.parent.parent/'state.json')
            text=script.read_text(encoding='gbk')
            self.assertIn('SetGlobalCursorMode(2)',text)
            self.assertIn('GetDifferenceCursor',text)
            img=Image.new('RGB',(1200,600),'black')
            draw=ImageDraw.Draw(img)
            draw.line((600,10,600,580),fill='cyan')
            draw.line((900,10,900,580),fill='yellow')
            img.save(log.parent/'image.png')
            (log.parent/'canape.csv').write_text('INITIALIZED '+state['token']+'\nEXPORTED '+state['token'])
        with patch.object(w,'probe',side_effect=simulate) as fake:
            data=jobs.export(plan,self.root,[])
            self.assertEqual([r['status'] for r in data['rows']],[jobs.REVIEW,jobs.BLOCKED,jobs.BLOCKED])
            jobs.export(plan,self.root,[])
            self.assertEqual(fake.call_count,2)
        doc=Document()
        doc.add_paragraph('PPOD车门小角度电动开门精度测试数据：(25℃平地)')
        doc.add_paragraph('')
        src=self.root/'report.docx'
        dst=self.root/'result.docx'
        doc.save(src)
        with self.assertRaises(ValueError):jobs.insert(plan,src,dst)
        jobs.approve(plan,[0])
        data,msg=jobs.insert(plan,src,dst)
        self.assertEqual(data['rows'][0]['status'],jobs.FILLED)
        self.assertEqual(len(Document(dst).inline_shapes),1)

    def test_pause_resume(self):
        path=self.root/'plan.json'
        w.save_json(path,dict(version=1,rows=[dict(status=jobs.DONE),dict(status=jobs.READY)]))
        with patch.object(jobs,'valid',return_value=True),patch.object(jobs,'prepare',side_effect=RuntimeError('offline')) as prepare:
            jobs.export(path,self.root,[],cancel=lambda:True)
            prepare.assert_not_called()
            with self.assertRaisesRegex(RuntimeError,'offline'):
                jobs.export(path,self.root,[])
            self.assertEqual(prepare.call_count,1)
            self.assertEqual(jobs.read(path)['rows'][1]['status'],jobs.FAILED)
