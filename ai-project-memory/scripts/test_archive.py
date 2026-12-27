"""Storage and behavioral regressions. All work happens inside fresh projects."""
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import os
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m
import archive as a
import recovery
import stress

class ArchiveTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.parent=Path(tmp.name).resolve()
        self.r=self.parent/'current'
        self.r.mkdir()
        self.serial=0
    def start(self,n=0):
        project=m.uuid.uuid4().hex
        return a.initialize(self.r,project,stress.segmented_rows(project,n))
    def payload(self,**kw):
        self.serial+=1
        p=stress.request(m.scan(self.r)['base'],10000+self.serial)
        p.update(kw)
        return p
    def save(self,**kw):
        return m.quick_save(self.r,self.payload(**kw))
    def read(self,*args):
        return m.main([*args,'--project',str(self.r)])
    def test_empty_initialized_project(self):
        self.start()
        view=self.read('resume')
        self.assertEqual(view['records'],0)
        self.assertEqual(view['issues'],[])

    def test_decline_unverified_copy(self):
        path=self.r/'input.txt'
        path.write_bytes(b'original')
        self.save(inputs=['input.txt'])
        path.write_bytes(b'changed')
        new=self.parent/'new'
        self.assertRaises(m.Stop,a.convert,self.r,new,True,True)
        self.assertFalse((new/'input.txt').exists())

    def test_same_request_during_first_commit(self):
        p=self.payload()
        first=m.quick_save(self.r,p)
        complete=m.scan(self.r)
        partial=dict(complete,records=[],items=[],head=None,base='0'*64)
        original=m.scan
        snapshots=[partial]
        def observe(*args,**kw):
            if snapshots:
                return snapshots.pop()
            return original(*args,**kw)
        with patch.object(m,'scan',side_effect=observe):
            retry=m.quick_save(self.r,p)
        self.assertEqual(first['id'],retry['id'])
        self.assertEqual(len(original(self.r)['records']),1)

    def test_loose_tail_loss(self):
        self.save()
        x=self.save()
        (self.r/x['path']).unlink()
        (self.r/m.PROOF/(x['id']+'.json')).unlink()
        self.assertRaises(m.Stop,m.scan,self.r)
    def test_commit_rollback(self):
        self.start()
        before=a.get(self.r,m.META)
        self.save()
        (self.r/m.META).write_bytes(before)
        self.assertRaises(m.Stop,self.read,'resume')
        self.assertRaises(m.Stop,self.read,'peek')
    def test_pack_export(self):
        (self.r/'a.txt').write_bytes(b'data')
        self.save(inputs=['a.txt'],version='v2')
        self.save(inputs=['a.txt'],version='v3')
        before=m.scan(self.r)
        out=self.parent/'packed'
        copy=self.parent/'export'
        a.convert(self.r,out,True,True)
        a.convert(out,copy,False,True)
        self.assertEqual(m.scan(copy)['records'],before['records'])
        self.assertEqual(m.scan(self.r)['base'],before['base'])
        for d in before['records']:
            for path in [d['path'],m.PROOF+'/'+d['id']+'.json']:
                self.assertEqual(a.get(copy,path),a.get(self.r,path))
        self.assertEqual((copy/'a.txt').read_bytes(),b'data')
        self.assertRaises((m.Stop,OSError),a.convert,self.r,out)
    def test_seal_boundary_and_tamper(self):
        self.start(499)
        first=self.save()
        doc,_=a.manifest(self.r)
        self.assertEqual((len(doc['segments']),len(doc['tail'])),(1,0))
        self.save()
        d=self.read('read','--file',first['path'],'--sha256',first['sha256'])
        self.assertTrue(d['lines'])
        f=self.r/a.part_path(doc['segments'][0])
        orig=f.read_bytes()
        f.write_bytes(orig[:-1]+b'!')
        for action in ['peek','resume','status']:
            self.assertRaises(m.Stop,self.read,action)
        self.assertRaises(m.Stop,self.save)
    def test_db_fallback(self):
        self.start(3)
        self.assertTrue(self.read('peek')['indexed'])
        db=self.r/a.DB
        db.write_bytes(b'wrong')
        out=self.read('peek')
        self.assertFalse(out['indexed'])
        self.assertNotIn('base',out)
        self.assertEqual(db.read_bytes(),b'wrong')
        self.save()
        self.assertTrue(self.read('peek')['indexed'])
        db.unlink()
        self.assertFalse(self.read('peek')['indexed'])
        self.assertEqual(self.read('status')['records'],4)
    def test_idempotent_crash(self):
        self.start(1)
        for when in ('before','after'):
            p=self.payload()
            old=m.scan(self.r)
            real=a.atomic
            def crash(root,name,data):
                if name==m.META and when=='before':
                    raise OSError('before publish')
                real(root,name,data)
                if name==m.META and when=='after':
                    raise OSError('after publish')
            with patch.object(a,'atomic',side_effect=crash):
                self.assertRaises(OSError,m.quick_save,self.r,p)
            self.assertEqual(len(m.scan(self.r)['records']),len(old['records'])+int(when=='after'))
            one=m.quick_save(self.r,p)
            self.assertEqual(one['id'],m.quick_save(self.r,p)['id'])
            self.assertEqual(len(m.scan(self.r)['records']),len(old['records'])+1)
    def test_backup_fork(self):
        self.start(5)
        b=self.parent/'copy'
        recovery.copy_index(self.r,b)
        self.assertEqual(recovery.compare(self.r,b)['history'],'相同')
        self.save()
        m.quick_save(b,stress.request(m.scan(b)['base'],91))
        result=recovery.compare(self.r,b)
        self.assertEqual((result['history'],result['common']),('分叉',5))
    def test_scope_replay(self):
        self.start()
        proof=dict(who='客户',when='2026-01-01',result='通过',scope='第一批',evidence='客户确认第一批数量一致')
        self.save(status='待验收',criteria='数量',waiting='客户')
        self.save(status='已完成',acceptance=proof)
        self.assertRaises(m.Stop,self.save,status='已完成',done='新增第二批',acceptance=proof)
        self.save(status='已完成',done='新增第二批',acceptance=dict(proof,scope='两批',evidence='客户确认两批数量一致'))
    def test_time_travel(self):
        self.start()
        self.save(version='V2')
        self.save(version='V3',status='待验收',waiting='客户',criteria='数量')
        self.save(task='B')
        flags=['--task','A','--for-version','V2']
        v=self.read('status',*flags)
        self.assertEqual((v['focus'],v['head']),('A',v['selected_record']['id']))
        p=self.read('pending',*flags)['items']
        self.assertEqual(p[0]['record'],'H000001')
        self.assertNotIn('next',p[0])
        self.assertEqual(self.read('pending','--task','A','--for-version','V0')['total'],0)
        self.assertRaises(m.Stop,self.save,base=v['base'])
    def test_resolve_rule(self):
        rules=[dict(scope=s,key='单位',value=u,source='确认',reason='核定') for s,u in [('project','厘米'),('task','毫米')]]
        self.save(rules=rules)
        p=dict(task='A',base=m.scan(self.r)['base'],request='fix',rules_only=True,change='撤销冲突',rules=[dict(rules[1],value=None)])
        self.assertRaises(m.Stop,m.quick_save,self.r,dict(p,rules=rules))
        m.quick_save(self.r,p)
        self.assertEqual(self.read('status')['conflicts'],[])
    def test_parallel(self):
        self.start(5)
        packets=[self.payload() for _ in range(6)]
        def run(p):
            try:
                return m.quick_save(self.r,p)['id']
            except m.Stop:
                return None
        with ThreadPoolExecutor(6) as pool:
            self.assertEqual(sum(bool(x) for x in pool.map(run,packets)),1)
        self.assertEqual(self.read('status')['records'],6)
    def test_keep_legacy(self):
        path=self.r/'001_内容.md'
        path.write_bytes(b'legacy')
        self.save(review=m.scan(self.r)['legacy_digest'])
        dest=self.parent/'new'
        a.convert(self.r,dest)
        self.assertEqual((dest/path.name).read_bytes(),path.read_bytes())
        self.assertTrue(m.reviewed(m.scan(dest)))
        (dest/path.name).write_bytes(b'changed')
        self.assertFalse(m.reviewed(m.scan(dest)))

if __name__=='__main__':
    unittest.main()
