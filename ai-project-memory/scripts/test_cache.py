"""Cross-command equivalence, trust boundaries and version transitions."""
from pathlib import Path
import os
import tempfile
import unittest
import uuid
from unittest.mock import patch
import os
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m
import archive as ar
import accelerator as ac
import stress

def phase(name='S',proof='本批已核实数量'):
    return dict(id=name,title='清点',check='数量一致',state='已核验',evidence=proof)

class CacheTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name).resolve()
        self.root=self.home/'项目 A'
        self.root.mkdir()
        self.cache=self.home/'private'
        self.seq=9000

    def create(self,n=0,tasks=1):
        project=uuid.uuid4().hex
        ar.initialize(self.root,project,stress.segmented_rows(project,n,tasks))

    def cmd(self,action,*args,fast=True):
        return m.main([action,'--project',str(self.root),*args]+(['--cache-dir',str(self.cache)] if fast else []))

    def payload(self,**kw):
        self.seq+=1
        return dict(stress.request(self.cmd('resume')['base'],self.seq),**kw)

    def commit(self,req):
        f=self.root/'req.json'
        f.write_bytes(m.encode(req))
        return self.cmd('quick-save','--req-json',str(f),'--brief')

    def same(self):
        for action in ('resume','status','digest','pending','brief'):
            self.assertEqual(self.cmd(action),self.cmd(action,fast=False),action)

    def test_focus_is_a_task_not_an_ordinal(self):
        with patch.object(ar,'PART',2):
            self.create()
            self.cmd('cache-build')
            self.commit(self.payload(focus=True))
            self.commit(self.payload(focus=False))
            self.cmd('cache-build')
            self.same()
            self.commit(self.payload(focus=False))
            self.same()

    def test_points_tail_sealed_and_absent(self):
        self.create(503,4)
        self.cmd('cache-build')
        for req in ('req1','req230','req500','req502','absent'):
            info=self.cmd('lookup','--request',req,fast=False)
            with patch.object(ar,'scan',side_effect=AssertionError('full scan')):
                self.assertEqual(self.cmd('lookup','--request',req),info)
            if info['found']:
                args=['read','--file',info['path'],'--sha256',info['hash']]
                self.assertEqual(self.cmd(*args),self.cmd(*args,fast=False))
                self.assertRaises(m.Stop,self.cmd,'read','--file','other/'+info['path'])

    def test_multisegment_and_incremental_id_checks(self):
        with patch.object(ar,'PART',2):
            self.create(32,3)
            self.cmd('cache-build')
            self.same()
            doc,_=ar.manifest(self.root)
            with ac.contextlib.closing(ac.sqlite3.connect(':memory:')) as db:
                ac.new_db(db)
                state=ac.empty()
                ac.fill(self.root,dict(doc,segments=doc['segments'][:1]),db,b'k',state,0)
                db.execute('INSERT INTO identities VALUES(?,?,?)',(ac.tag(b'k',b'q','req3'),b'other',99))
                with self.assertRaises(ac.sqlite3.IntegrityError):
                    ac.fill(self.root,dict(doc,segments=doc['segments'][:2]),db,b'k',state,1)

    def test_long_changes_across_segments(self):
        with patch.object(ar,'PART',2):
            self.create()
            self.cmd('cache-build')
            for char in '甲甲甲甲乙乙':
                self.commit(self.payload(change=char*180))
            self.cmd('cache-build')
            self.same()
            self.assertEqual([r['record'] for r in self.cmd('status')['recent_changes']],['H000005','H000001'])

    def test_nonadjacent_equal_changes(self):
        with patch.object(ar,'PART',6):
            self.create()
            for change in ('A','B','B','A','C','D'):
                self.commit(self.payload(change=change))
            self.cmd('cache-build')
            self.same()
            self.assertEqual(self.cmd('status')['recent_changes'][-1]['record'],'H000004')

    def test_real_cache_hit(self):
        self.create(1000,4)
        info=self.cmd('cache-build')
        self.assertLess(info['retained'],50)
        self.same()
        with patch.object(m,'scan',side_effect=AssertionError('full fallback')), \
                patch.object(ac,'fill',side_effect=AssertionError('unexpected rebuild')):
            self.assertTrue(self.cmd('health')['cache_hit'])
            self.assertEqual(self.cmd('resume')['records'],1000)

    def test_invalid_index_is_not_trusted(self):
        self.create(500)
        self.cmd('cache-build')
        db=next(self.cache.glob('*.cache'))
        raw=db.read_bytes()
        db.write_bytes(raw[:64]+b'?'*30+raw[94:])
        stat=db.read_bytes()
        self.assertEqual(self.cmd('resume'),self.cmd('resume',fast=False))
        self.assertEqual(db.read_bytes(),stat)
        self.commit(self.payload())
        self.assertNotEqual(db.read_bytes(),stat)
        self.same()

    def test_signed_semantic_cache_errors(self):
        self.create(500)
        for sql in ("UPDATE parts SET pos=5","UPDATE parts SET digest='bad'","DELETE FROM identities WHERE n=1"):
            self.cmd('cache-build')
            path=next(self.cache.glob('*.cache'))
            db=self.home/'edit.sqlite'
            db.write_bytes(path.read_bytes()[32:])
            with ac.contextlib.closing(ac.sqlite3.connect(str(db))) as con:
                con.execute(sql)
                con.commit()
            ac.publish(self.cache,(self.cache/ac.KEYFILE).read_bytes(),path.stem,db)
            self.assertFalse(ac.checkpoint(self.root,self.cache)['_hit'])
            self.same()

    def test_changed_segment_same_length_same_mtime(self):
        self.create(500)
        self.cmd('cache-build')
        p=next((self.root/ar.DIR).glob('*.seg'))
        req=self.payload()
        stamp=p.stat()
        p.write_bytes(p.read_bytes()[:-1]+b'?')
        os.utime(p,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
        self.assertRaises(m.Stop,self.cmd,'resume')
        self.assertRaises(m.Stop,self.cmd,'search','--query','没有命中')
        self.assertRaises(m.Stop,self.commit,req)

    def test_source_change_invalidates_cache(self):
        self.create(500)
        self.cmd('cache-build')
        import shutil
        clone=self.home/'source'/'scripts'
        clone.mkdir(parents=True)
        for source in Path(ac.__file__).parent.glob('*.py'):
            shutil.copyfile(source,clone/source.name)
        with patch.object(ac,'__file__',str(clone/'accelerator.py')):
            self.assertTrue(ac.checkpoint(self.root,self.cache)['_hit'])
            with (clone/'workflow.py').open('ab') as f:
                f.write(b'# modified')
            # A namespace change means there is no cache file for the new
            # namespace: read-only lookups fall back to the ordinary scan.
            self.assertRaises(ac.Unsupported,ac.checkpoint,self.root,self.cache)
        with patch.object(ac,'SCHEMA','alternative'):
            self.assertRaises(ac.Unsupported,ac.checkpoint,self.root,self.cache)

    def test_no_project_local_cache(self):
        self.create()
        self.cache=self.root/'local'
        self.assertRaises(m.Stop,self.cmd,'cache-build')
        self.assertFalse(self.cache.exists())

    def test_tail_and_rollover(self):
        self.create(999)
        self.cmd('cache-build')
        q=self.payload()
        one=self.commit(q)
        self.assertEqual(self.commit(q)['id'],one['id'])
        self.assertEqual(self.cmd('resume')['records'],1000)
        two=self.commit(self.payload())
        self.assertEqual(two['total'],1001)
        self.assertTrue(ac.checkpoint(self.root,self.cache)['_hit'])
        self.same()

    def test_search_equivalence_and_paging(self):
        self.create(1002,5)
        self.cmd('cache-build')
        for term in ('０００４９９','历史批次-000500','历史','核实清单 行','不存在的内容'):
            for start in ('1','4','3000'):
                args=['search','--query',term,'--start',start,'--limit','3']
                plain=self.cmd(*args,fast=False)
                fast=self.cmd(*args)
                for k in ('items','total','next','issues','unconfirmed'):
                    self.assertEqual(plain[k],fast[k],(term,start,k))

    def test_history_and_legacy_handoff(self):
        self.create(500)
        self.cmd('cache-build')
        f=self.root/m.INDEX/'便携续记'/'新增.md'
        f.parent.mkdir()
        f.write_text('待核验',encoding='utf8')
        self.assertTrue(self.cmd('peek')['legacy_review'])
        self.assertTrue(self.cmd('resume')['issues'])
        self.assertRaises(m.Stop,self.commit,self.payload())

    def test_batch_matches_single(self):
        self.create(500,3)
        self.cmd('cache-build')
        f=self.root/'batch.json'
        rows=[dict(action='resume'),dict(action='status',task='T1'),dict(action='pending')]
        f.write_bytes(m.encode(dict(read=rows)))
        items=self.cmd('batch','--file',f.name)['items']
        self.assertEqual(items,[self.cmd('resume'),self.cmd('status','--task','T1'),self.cmd('pending')])
        f.write_bytes(m.encode(dict(read=rows,save=self.payload())))
        self.assertRaises(m.Stop,self.cmd,'batch','--file',f.name)
        self.assertEqual(self.cmd('batch','--file',f.name,'--write')['receipt']['number'],501)

    def test_params_and_adopted_version(self):
        self.create()
        self.cmd('cache-build')
        proof=dict(who='客户',when='2026-01-01',result='通过',scope='第一批',evidence='第一批签字确认')
        kw=dict(status='已完成',checkpoint='原断点',details={'参数':{'单位':'毫米'},'采用版本':'A'})
        self.commit(self.payload(acceptance=proof,**kw))
        for delta in ({'参数':{'单位':'厘米'}},{'采用版本':'B'}):
            self.assertRaises(m.Stop,self.commit,self.payload(**dict(kw,details=delta)))
        q=self.payload(status='已完成',checkpoint='原断点')
        self.commit(q)
        self.assertEqual(self.cmd('status')['selected_record']['data']['details']['采用版本'],'A')
        for text in ('第一批签字确认。','第 一批签字确认！','第一批签字确认...'):
            self.assertRaises(m.Stop,self.commit,self.payload(status='已完成',done='新增',acceptance=dict(proof,evidence=text)))

    def test_stage_evidence(self):
        self.create()
        self.cmd('cache-build')
        for reason in ('未通过','未验收','失败','未完成','部分通过','未确认','不合格'):
            self.assertRaises(m.Stop,self.commit,self.payload(details={'stages_v1':[phase(proof=reason)]}))

    def test_scope_and_reuse(self):
        self.create()
        self.cmd('cache-build')
        self.commit(self.payload(version='V1',details={'stages_v1':[phase()]}))
        self.assertRaises(m.Stop,self.commit,self.payload(status='已完成',version='V2'))
        self.commit(self.payload(version='V2',details={'阶段复用':{'S':'复核原件，数量及范围均未改变'}}))
        self.assertEqual(self.cmd('status')['stages']['S']['reuse']['record'],'H000002')
        self.commit(self.payload(version='V3',details={'stages_v1':[dict(id='S',state='待做',note='清单变化')]}))
        row=self.cmd('status')['stages']['S']
        self.assertNotIn('reuse',row)
        self.assertNotIn('evidence',row)

    def test_old_stage_ambiguity(self):
        self.create()
        self.cmd('cache-build')
        self.commit(self.payload(version='v1',details={'stages_v1':[phase()]}))
        with patch.object(m.wf.stages,'replay',return_value={}):
            self.commit(self.payload(version='v2'))
        self.assertTrue(self.cmd('resume')['issues'])
        self.assertNotIn('next',self.cmd('resume')['current'])

    def test_sealed_events_equivalence(self):
        # Seal a realistic mixture via a small segment boundary in a disposable project.
        with patch.object(ar,'PART',8):
            self.create()
            self.cmd('cache-build')
            for i in range(24):
                changes={}
                if i==1:
                    changes['details']={'原始需求':'两批样品'}
                if i in (2,10):
                    changes['rules']=[dict(scope='task',key='单位',value='个' if i==2 else None,source='用户',reason='修订')]
                if i==7:
                    changes['details']={'stages_v1':[phase()]}
                if i==11:
                    changes['status']='暂停'
                if i in (15,19):
                    changes['task']='B'
                self.commit(self.payload(**changes))
            self.same()
            self.assertEqual(self.cmd('resume','--task','A'),self.cmd('resume','--task','A',fast=False))

if __name__=='__main__':
    unittest.main()
