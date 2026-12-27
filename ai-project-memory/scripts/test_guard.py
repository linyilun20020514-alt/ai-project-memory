"""Lifecycle and fault tests. Never operate on the user's project or vault."""
import io
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import os
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m
import guard as g
import stress

class GuardTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name).resolve()
        self.root=self.home/'项目'
        self.root.mkdir()
        self.v=self.home/'保护库'
        self.n=0

    def cmd(self,action,*args,p=None):
        with patch.object(sys,'stdin',io.TextIOWrapper(io.BytesIO(m.encode(p)))):
            return m.main([action,'--project',str(self.root),'--vault',str(self.v),*args])

    def req(self):
        self.n+=1
        return stress.request(self.cmd('resume')['base'],1000+self.n)
    def start(self,q):
        return self.cmd('begin','--file','-',p=dict(base=q['base'],request=q['request'],task=q['task'],intent='核对文件'))
    def write(self,q):
        return self.cmd('quick-save','--req-json','-','--brief',p=q)
    def test_forbidden_dry_run_never_writes(self):
        for action in ('protect','recover','begin','reconcile'):
            self.assertRaises(m.Stop,self.cmd,action,'--dry-run')
        self.assertFalse(self.v.exists())
        self.assertFalse(list(self.root.iterdir()))

    def test_older_event_tamper(self):
        self.cmd('protect')
        for _ in range(3):
            q=self.req()
            self.start(q)
            self.assertRaises(m.Stop,self.cmd,'context','--section','checkpoint')
            self.write(q)
        oldest=self.cmd('operations')['items'][-1]
        (self.v/'events'/(oldest['record']+'.auth')).write_bytes(b'broken')
        self.assertRaises(m.Stop,self.cmd,'health')

    def test_host_private_home(self):
        self.v.mkdir()
        with patch.dict(os.environ,dict(AWM_PROTECTION_HOME=str(self.v),AWM_VAULT_DIR='')):
            def call(action):
                return m.main([action,'--project',str(self.root)])
            call('protect')
            self.assertIn('protection',call('resume'))
            (self.root/g.MARK).unlink()
            self.assertRaises((OSError,m.Stop),call,'resume')
    def test_wrong_or_missing_vault(self):
        self.cmd('protect')
        self.assertRaises(m.Stop,m.main,['resume','--project',str(self.root)])
        self.assertRaises(m.Stop,m.quick_save,self.root,stress.request(m.scan(self.root)['base'],3))
        self.assertRaises(m.Stop,self.cmd,'protect')
        self.v=self.root/'sub'
        self.assertRaises(m.Stop,self.cmd,'resume')
    def test_no_cross_project(self):
        self.cmd('protect')
        self.root=self.home/'other'
        self.root.mkdir()
        self.assertRaises(m.Stop,self.cmd,'resume')
    def test_read_only_and_pending(self):
        self.cmd('protect')
        self.write(self.req())
        q=self.req()
        self.start(q)
        self.assertTrue(self.start(q)['reused'])
        before=(self.v/g.CURRENT).read_bytes()
        r=self.cmd('resume','--minimal')
        self.assertEqual(r['protection']['pending']['request'],q['request'])
        self.assertNotIn('next',r['current'])
        self.assertNotIn('next',self.cmd('pending')['items'][0])
        self.assertRaises(m.Stop,self.write,dict(q,request='other'))
        self.assertRaises(m.Stop,self.write,dict(q,verify='待定'))
        self.assertEqual(before,(self.v/g.CURRENT).read_bytes())
        r=self.write(q)
        self.assertEqual(self.write(q)['id'],r['id'])
        self.assertEqual(self.cmd('operations')['items'][0]['record'],r['id'])
    def test_secret_intent(self):
        self.cmd('protect')
        self.assertRaises(m.Stop,self.cmd,'begin','--file','-',p=dict(base=self.req()['base'],task='A',request='a',intent='密码是测试秘密'))
        self.assertIsNone(self.cmd('resume')['protection']['pending'])
    def test_rollback_even_consistent_project(self):
        self.cmd('protect')
        files=[self.root/m.META,self.root/m.archive.SEAL]
        saved=[p.read_bytes() for p in files]
        self.write(self.req())
        for p,data in zip(files,saved):
            p.write_bytes(data)
        self.assertRaises(m.Stop,self.cmd,'resume')
        self.assertRaises(m.Stop,self.cmd,'reconcile')
        copy=self.home/'恢复'
        self.cmd('recover','--destination',str(copy))
        self.assertEqual(len(m.scan(copy)['records']),1)
        self.assertRaises(FileExistsError,self.cmd,'recover','--destination',str(copy))
    def test_before_publish(self):
        self.cmd('protect')
        q=self.req()
        self.start(q)
        with patch.object(m.archive,'append',side_effect=OSError('busy')):
            self.assertRaises(OSError,self.write,q)
        self.assertRaises(m.Stop,self.cmd,'resume')
        self.assertFalse(self.cmd('reconcile')['committed'])
        self.assertEqual(self.write(q)['number'],1)
    def test_after_publish(self):
        self.cmd('protect')
        q=self.req()
        self.start(q)
        with patch.object(g.Vault,'commit',side_effect=OSError('full')):
            self.assertRaises(OSError,self.write,q)
        self.assertRaises(m.Stop,self.write,q)
        result=self.cmd('reconcile')
        self.assertEqual(result['id'],self.write(q)['id'])
        self.assertEqual(self.cmd('resume')['records'],1)
    def test_loose_and_missing_proof(self):
        m.quick_save(self.root,stress.request(m.scan(self.root)['base'],1))
        self.cmd('protect')
        q=self.req()
        with patch.object(m,'confirm',side_effect=OSError()):
            self.assertRaises(OSError,self.write,q)
        self.assertTrue(self.cmd('reconcile')['committed'])
        target=self.home/'restored'
        self.cmd('recover','--destination',str(target))
        self.assertEqual(m.scan(self.root)['records'],m.scan(target)['records'])
    def test_tamper_current_still_restore_month(self):
        self.cmd('protect')
        self.write(self.req())
        (self.v/g.CURRENT).write_bytes(b'X')
        self.assertRaises(m.Stop,self.cmd,'resume')
        self.cmd('recover','--destination',str(self.home/'monthly'),'--day',g.today()[:7])
    def test_sealed_corruption_and_independent_month(self):
        project=m.uuid.uuid4().hex
        m.archive.initialize(self.root,project,stress.segmented_rows(project,500))
        self.cmd('protect')
        blob=next((self.v/'objects').iterdir())
        blob.write_bytes(blob.read_bytes()[:-1]+b'x')
        self.assertRaises(m.Stop,self.cmd,'health')
        restored=self.home/'monthly'
        self.cmd('recover','--destination',str(restored),'--day',g.today()[:7])
        self.assertEqual(m.scan(restored)['chain'],m.scan(self.root)['chain'])
    def test_revisions(self):
        self.cmd('protect')
        for i,val in enumerate(('第一版','第二版',None)):
            q=self.req()
            if not i:
                q['details']={'原始需求':'最初意图'}
            q['rules']=[dict(scope='task',key='范围',value=val,source='用户',reason='核实')]
            self.write(q)
        rows=self.cmd('requirements','--task','A')
        self.assertEqual(rows['total'],4)
        self.assertEqual([r['state'] for r in rows['items'][:3]],['已撤销','已撤销','已被替代'])
        self.assertEqual(self.cmd('requirements','--limit','1')['next'],2)
        self.assertFalse(self.cmd('status')['current_rules'])
    def test_backup_day_and_clock_rollback(self):
        with patch.object(g,'today',return_value='2025-01-31'):
            self.cmd('protect')
        with patch.object(g,'today',return_value='2025-02-01'):
            self.assertTrue(self.cmd('resume')['protection']['check_due'])
            self.write(self.req())
        with patch.object(g,'today',return_value='2025-01-31'):
            self.assertRaises(m.Stop,self.write,self.req())
        self.assertEqual(self.cmd('resume')['records'],1)
        (self.v/'day-2025-02-01.auth').write_bytes((self.v/'day-2025-01-31.auth').read_bytes())
        self.assertRaises(m.Stop,self.cmd,'health')
    def test_sharing_retry(self):
        path=self.home/'src'
        path.write_bytes(b'x')
        real=os.replace
        calls=[]
        def busy(x,y):
            calls.append(x)
            if len(calls)==1:
                ex=PermissionError()
                ex.winerror=5
                raise ex
            return real(x,y)
        with patch.object(os,'replace',busy):
            m.replace_checked(self.home,'src','dest')
        self.assertEqual(len(calls),2)
        self.assertEqual((self.home/'dest').read_bytes(),b'x')


class RevisionTests(unittest.TestCase):
    start=GuardTests.start
    req=GuardTests.req
    write=GuardTests.write

    def save(self,**kw):
        q=self.req()
        q.update(kw)
        return self.write(q)

    def draft(self,level='轻量',task='A'):
        return self.cmd('prepare','--task',task,'--level',level)

    def setUp(self):
        GuardTests.setUp(self)
        self.real_v=self.v
        self.v=None

    def cmd(self,action,*args,p=None):
        with patch.object(sys,'stdin',io.TextIOWrapper(io.BytesIO(m.encode(p)))):
            vault=['--vault',str(self.v)] if self.v else []
            return m.main([action,'--project',str(self.root),*vault,*args])

    def protect(self):
        self.v=self.real_v
        return self.cmd('protect')

    def test_branch_draft(self):
        self.save()
        (self.root/'file').write_bytes(b'x')
        self.save(task='B',focus=False,outputs=['file'])
        for level in ('标准','完整','紧急','轻量'):
            d=self.draft(level,'B')
            self.assertFalse(d['focus'])
            self.assertEqual(d['artifacts'],['file'])
            self.assertEqual(d['details']['awm13']['outputs'],{'file':m.sha(b'x')})
        d.update({k:self.req()[k] for k in m.HANDOFF})
        self.cmd('save',p=d)
        self.assertEqual(self.cmd('resume')['focus'],'A')

    def test_old_main_stays_in_background(self):
        self.save()
        self.save(task='B',focus=True)
        self.cmd('save',p=self.draft())
        self.assertEqual(self.cmd('resume')['focus'],'B')
        self.save()
        self.assertEqual(self.cmd('resume')['focus'],'B')

    def test_open_questions(self):
        self.save(details={'未决问题':['是否含税']})
        self.cmd('save',p=self.draft())
        self.save()
        self.assertIn('未决问题',self.cmd('health')['items'][0]['review'])
        self.save(details={'未决问题':[]})
        self.assertNotIn('未决问题',self.cmd('health')['items'][0]['review'])

    def test_unknown_roles(self):
        (self.root/'file').write_bytes(b'x')
        self.save(inputs=['file'])
        s=m.scan(self.root)
        del s['records'][0]['data']['details']['awm13']
        from argparse import Namespace
        args=Namespace(task='A',level='轻量',for_version=None,depends=None,input=None)
        self.assertRaises(m.Stop,m.wf.prepare,self.root,s,args)
        self.assertRaises(m.Stop,m.bindings,self.root,{},s['records'][0],{},None)

    def test_role_and_missing(self):
        f=self.root/'f'
        f.write_bytes(b'x')
        self.save(inputs=['f'])
        with self.assertRaisesRegex(m.Stop,'rechecked'):
            self.save(outputs=['f'])
        f.unlink()
        for k in ('missing','retired'):
            with self.assertRaisesRegex(m.Stop,'rechecked'):
                self.save(status='受阻',**{k:{'f':'移走'}})
        self.save(status='受阻',missing={'f':'移走'},rechecked='已核实文件缺失')
        f.write_bytes(b'x')
        self.save(missing={},inputs=['f'])

    def test_summary_limits(self):
        self.save()
        for field,n in [('issues',7),('warnings',3),('conflicts',6),('review_required',11)]:
            v=self.cmd('status')
            v[field]=['风险']*n
            self.assertTrue(m.wf.concise(v).get('read_more'),field)
        v=self.cmd('status')
        v['issues']=['长'*150]
        self.assertTrue(m.wf.concise(v).get('read_more'))

    def test_long_changes(self):
        for char in '甲甲甲甲乙':
            self.save(change=char*180)
        self.assertEqual([x['record'] for x in self.cmd('status')['recent_changes']],['H000005','H000001'])
        self.assertTrue(self.cmd('resume')['read_more'])

    def test_version_dependency(self):
        ref=self.save(rules=[dict(scope='version',key='单位',value='箱',until='V1',source='客户',reason='要求')])
        self.save(task='B')
        rows={x['id']:x for x in self.cmd('pending')['items']}
        self.assertNotIn('next',rows['A'])
        self.assertTrue(rows['A']['review'])
        self.assertIn('next',rows['B'])
        self.assertRaises(m.Stop,self.save,task='C',depends={'A':ref['id']})
        self.assertIn('版本',str(self.cmd('health')['items']))

    def test_read_once(self):
        (self.root/'f').write_bytes(b'x')
        for t in 'ABC':
            self.save(task=t,inputs=['f'])
        for action in ('pending','health'):
            with patch.object(m,'digest_file',wraps=m.digest_file) as fn:
                self.cmd(action)
                self.assertEqual(fn.call_count,1)
        (self.root/'f').write_bytes(b'y')
        self.assertTrue(all(x['review'] for x in self.cmd('pending')['items']))

    def test_pending_status_and_migration(self):
        self.save()
        self.protect()
        self.start(self.req())
        status=self.cmd('status')
        self.assertFalse(status['can_continue'])
        self.assertIn('next',status['selected_record']['data'])
        for mode in (False,True):
            self.assertRaises(m.Stop,m.archive.convert,self.root,self.home/'copy',mode)
        copy=self.home/'recovered'
        self.cmd('recover','--destination',str(copy))
        view=m.main(['resume','--project',str(copy)])
        self.assertTrue(view['issues'])
        self.assertNotIn('next',view['current'])

    def test_reject_unreviewed(self):
        self.save()
        (self.root/'001_旧档.md').write_bytes(b'old')
        self.assertRaises(m.Stop,self.protect)
        self.assertFalse(self.real_v.exists())

    def test_counts_and_full(self):
        self.save()
        (self.root/'001_旧档.md').write_bytes(b'old')
        out=self.save(review=m.scan(self.root)['legacy_digest'])
        self.assertEqual((out['records'],out['legacy_count'],out['item_count']),(2,1,3))
        self.assertIn('selected_record',self.cmd('resume','--full'))

    def test_loose_path_change(self):
        import re
        self.save()
        self.protect()
        d=m.scan(self.root)['records'][0]
        old=self.root/d['path']
        d['path']=re.sub(r'_\d{8}-\d{6}_','_20000101-000000_',d['path'])
        old.rename(self.root/d['path'])
        (self.root/m.PROOF/(d['id']+'.json')).write_bytes(m.encode(m.receipt(d)))
        for action in ('resume','health'):
            self.assertRaises(m.Stop,self.cmd,action)

    def test_first_init_retry(self):
        a=m.archive
        def init():
            with patch.object(sys,'argv',['archive.py','init','--project',str(self.root)]):
                return a.main()
        with patch.object(a,'atomic',side_effect=OSError('power')):
            self.assertRaises(OSError,init)
        self.assertTrue((self.root/a.SEAL).exists())
        self.assertEqual(init()['records'],0)
        self.assertRaises(m.Stop,init)

    def test_protect_retry(self):
        self.save()
        create=m.create
        def fail(root,name,data):
            if name==g.MARK:
                raise OSError('power')
            return create(root,name,data)
        with patch.object(m,'create',fail):
            self.assertRaises(OSError,self.protect)
        self.assertRaises(m.Stop,m.quick_save,self.root,stress.request(m.scan(self.root)['base'],22))
        self.protect()
        self.assertTrue(self.cmd('health')['backup_verified'])

    def test_lost_backup(self):
        self.save()
        self.protect()
        next((self.v/'objects').iterdir()).unlink()
        self.assertRaises(m.Stop,self.save)
        self.assertEqual(len(m.scan(self.root)['records']),1)

    def test_safe_init_rejection(self):
        a=m.archive
        with m.lock(self.root):
            m.make(self.root,a.DIR)
            part=self.root/a.DIR/'real'
            part.write_bytes(b'preserve')
            self.assertRaises(m.Stop,a.init_empty,self.root,'init')
            self.assertEqual(part.read_bytes(),b'preserve')

    def test_pack_retry(self):
        self.save()
        destination=self.home/'packed'
        with patch.object(m.archive,'atomic',side_effect=OSError('interrupt')):
            self.assertRaises(OSError,m.archive.convert,self.root,destination)
        self.assertFalse(destination.exists())
        m.archive.convert(self.root,destination)
        self.assertEqual(m.scan(destination)['chain'],m.scan(self.root)['chain'])

    def test_empty_protect_retry(self):
        with patch.object(m.archive,'atomic',side_effect=OSError('interrupt')):
            self.assertRaises(OSError,self.protect)
        self.protect()
        self.assertTrue(self.cmd('health')['backup_verified'])

    def test_protected_copy(self):
        self.save()
        self.protect()
        target=self.home/'new'
        self.assertRaises(m.Stop,m.archive.convert,self.root,target)
        m.archive.convert(self.root,target,vault=self.v)
        self.assertEqual(m.scan(target)['chain'],m.scan(self.root)['chain'])
        self.start(self.req())
        self.assertRaises(m.Stop,m.archive.convert,self.root,self.home/'held',vault=self.v)

    def test_restore_then_review(self):
        self.save()
        self.protect()
        self.start(self.req())
        dest=self.home/'held'
        self.cmd('recover','--destination',str(dest))
        self.root=dest
        self.v=None
        self.assertRaises(m.Stop,self.save)
        self.save(review=self.cmd('resume')['legacy_digest'])
        self.assertFalse(self.cmd('resume')['issues'])

    def test_receipt_bytes_and_reconcile(self):
        self.save()
        self.protect()
        first=m.scan(self.root)['records'][0]
        proof=self.root/m.PROOF/(first['id']+'.json')
        q=self.req()
        with patch.object(g.Vault,'commit',side_effect=OSError('full')):
            self.assertRaises(OSError,self.write,q)
        original=proof.read_bytes()
        proof.write_bytes(original+b' ')
        self.assertRaises(m.Stop,self.cmd,'reconcile')
        proof.write_bytes(original)
        self.assertTrue(self.cmd('reconcile')['committed'])

    def test_light_prepare_reads_once(self):
        (self.root/'f').write_bytes(b'input')
        self.save(inputs=['f'])
        with patch.object(m,'digest_file',wraps=m.digest_file) as fn:
            self.draft()
            self.assertEqual(fn.call_count,1)
        (self.root/'f').write_bytes(b'changed')
        self.assertRaises(m.Stop,self.draft)

    def test_windows_case(self):
        if os.name=='nt':
            self.root=self.home/'MixedCase'
            self.root.mkdir()
            self.root=Path(str(self.root).lower())
        self.protect()
        self.cmd('recover','--destination',str(self.home/'copy'))
        self.assertTrue((self.home/'copy'/m.META).exists())


if __name__=='__main__':
    unittest.main()
