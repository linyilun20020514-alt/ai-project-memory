"""Isolated behavior tests. No access to a real project's records."""
import sys
sys.dont_write_bytecode = True
import tempfile
import unittest
import subprocess
from pathlib import Path
import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import os
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m


def sample(root,req='q01',**kw):
    p=dict(request=req,base=m.scan(root)['base'],task='T001',title='板材图',goal='核对样品',
           status='进行中',change='确认尺寸',done='测量',remaining='核对批次',checkpoint='第1行',
           next='按批次核对第2行',verify='已查一行')
    p.update(kw)
    return p

def rule(scope='task', value='四板三缝',**kw):
    r=dict(scope=scope,key='结构',value=value,source='实物',reason='用户核准')
    r.update(kw)
    return r

def cli(root,action,p=None):
    a=[sys.executable,'-B','-X','utf8',str(Path(m.__file__).resolve()),action,'--project',str(root)]
    cp=subprocess.run(a,input=m.encode(p) if p else None,capture_output=True,timeout=25)
    return cp.returncode,json.loads(cp.stdout)


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.r=Path(temp.name).resolve()/'项目 A'
        self.r.mkdir()
        self.p=sample(self.r)
    def state(self,t=None):
        return m.summary(self.r,m.scan(self.r),t)
    def test_01_readonly(self):
        self.assertEqual(cli(self.r,'status')[1]['records'],0)
        self.assertFalse(list(self.r.iterdir()))
    def test_02_reopen(self):
        rc,result=cli(self.r,'save',self.p)
        self.assertEqual(rc,0,result)
        result2=cli(self.r,'status')[1]
        self.assertEqual(result2['selected_record']['data'],self.p)
        self.assertEqual(result['id'],result2['head'])
        self.assertTrue((self.r/result['path']).read_text(encoding='utf8').rstrip().endswith('END_OF_INDEX_'+result['id']))
    def test_03_retry(self):
        a=m.save(self.r,self.p)
        b=m.save(self.r,self.p)
        self.assertEqual(a['id'],b['id'])
        self.assertEqual(self.state()['records'],1)
        with self.assertRaises(m.Stop):
            m.save(self.r,dict(self.p,change='不一致'))
    def test_04_manual(self):
        a=m.save(self.r,self.p)
        old=(self.r/a['path']).read_bytes()
        b=m.save(self.r,sample(self.r,'q02',change='无变化'))
        self.assertEqual(b['number'],2)
        self.assertEqual((self.r/a['path']).read_bytes(),old)
        self.assertEqual(self.state()['selected_record']['prev'],a['id'])
    def test_05_concurrent(self):
        m.save(self.r,self.p)
        ps=[sample(self.r,'samebase'+str(i),change=str(i)) for i in range(3)]
        with ThreadPoolExecutor(max_workers=3) as pool:
            res=list(pool.map(lambda p:cli(self.r,'save',p),ps))
        self.assertEqual(sorted(i for i,_ in res),[0,2,2],res)
        self.assertEqual(self.state()['records'],2)
    def test_06_project_boundary(self):
        b=self.r.parent/'项目 B'
        b.mkdir()
        with self.assertRaises(m.Stop):
            m.save(b,self.p)
        self.assertFalse(list(b.iterdir()))
    def test_07_scope(self):
        m.save(self.r,dict(self.p,details={'awm13':{'version':'V2'}},rules=[rule('project'),rule('once','本次红色'),rule('task','临时任务要求'),rule('version','V2',until='V2')]))
        self.assertEqual(len(self.state()['current_rules']),3)
        m.save(self.r,sample(self.r,'q02',task='T002'))
        self.assertEqual([r['value'] for r in self.state()['current_rules']],['四板三缝'])
        self.assertEqual(len(self.state('T001')['current_rules']),3)
    def test_08_revocation(self):
        m.save(self.r,dict(self.p,rules=[rule()]))
        m.save(self.r,sample(self.r,'q02',rules=[rule(value='更正')]))
        self.assertEqual(self.state()['current_rules'][0]['value'],'更正')
        m.save(self.r,sample(self.r,'q03',rules=[rule(value=None)]))
        self.assertFalse(self.state()['current_rules'])
    def test_09_artifact(self):
        artifact=self.r/'稿件.txt'
        artifact.write_bytes(b'a')
        m.save(self.r,dict(self.p,artifacts=[artifact.name],details={'awm13':{'inputs':m.evidence(self.r,[artifact.name])}}))
        self.assertFalse(self.state()['artifact_changes'])
        artifact.write_bytes(b'B')
        self.assertIn(artifact.name,self.state()['artifact_changes'])
        artifact.unlink()
        self.assertIn(artifact.name,self.state()['artifact_changes'])
    def test_10_bad_path(self):
        for name in ['../out','/global','c:/test','sub\\test','work:file','x/../y','A./x']:
            with self.subTest(name=name),self.assertRaises(m.Stop):
                m.safe(self.r,name)
    def test_11_secrets(self):
        for s in ['Cookie: '+('X'*7),'password=sample','验证码：123456','Bearer '+'X'*20]:
            with self.assertRaises(m.Stop):
                m.save(self.r,dict(self.p,change=s))
        self.assertEqual(list(self.r.iterdir()),[])
    def test_12_legacy(self):
        h=self.r/'历史存档'
        h.mkdir()
        a=h/'H002_主题.md'
        a.write_text('旧版用户要求',encoding='utf8')
        (self.r/'001_总索引.md').write_bytes(b'v1')
        s=self.state()
        self.assertEqual(s['legacy_count'],2)
        self.assertEqual(s['gaps'],[[1,1]])
        p=sample(self.r)
        with self.assertRaises(m.Stop):
            m.save(self.r,p)
        result=m.save(self.r,dict(p,review=s['legacy_digest']))
        self.assertEqual(result['number'],3)
        self.assertEqual(a.read_text(encoding='utf8'),'旧版用户要求')
        a.write_bytes(b'changed')
        self.assertFalse(m.reviewed(m.scan(self.r)))
    def test_13_v2(self):
        h=m.make(self.r,m.HISTORY)
        a=h/'H000001_20260202-090009_old01_基线.md'
        a.write_bytes(b'archive\nEND_OF_INDEX_old01\n')
        s=m.scan(self.r)
        self.assertEqual(m.save(self.r,sample(self.r,review=s['legacy_digest']))['number'],2)
        a.unlink()
        self.assertFalse(m.reviewed(m.scan(self.r)))
    def test_14_tamper(self):
        a=m.save(self.r,self.p)
        p=self.r/a['path']
        p.write_bytes(p.read_bytes().replace('核对样品'.encode(),b'other'))
        with self.assertRaises(m.Stop):
            m.scan(self.r)
    def test_15_truncated(self):
        a=m.save(self.r,self.p)
        p=self.r/a['path']
        p.write_bytes(p.read_bytes()[:-12])
        with self.assertRaises((ValueError,m.Stop)):
            m.scan(self.r)
    def test_16_missing(self):
        a=m.save(self.r,self.p)
        (self.r/a['path']).unlink()
        with self.assertRaises(m.Stop):
            m.scan(self.r)
    def test_17_interrupted(self):
        with patch.object(m,'confirm',side_effect=OSError('simulate interruption')):
            with self.assertRaises(OSError):
                m.save(self.r,self.p)
        self.assertTrue(self.state()['unconfirmed'])
        with self.assertRaises(m.Stop):
            m.save(self.r,sample(self.r,'q02'))
        m.save(self.r,self.p)
        self.assertFalse(self.state()['unconfirmed'])
        self.assertEqual(self.state()['records'],1)
    def test_18_pending_and_duplicates(self):
        h=m.make(self.r,m.HISTORY)
        for f in ('H003_a.md','H003_b.md','待核号_old.md'):
            (h/f).write_bytes(b'legacy')
        s=m.scan(self.r)
        self.assertEqual(len(s['issues']),2)
        with self.assertRaises(m.Stop):
            m.save(self.r,sample(self.r,review=s['legacy_digest']))
    def test_19_audit_paging(self):
        m.save(self.r,self.p)
        m.save(self.r,sample(self.r,'q02'))
        args=['--project',str(self.r),'--limit','1']
        page=m.main(['audit']+args)
        self.assertEqual(page['next'],2)
        rel,digest=page['files'][0]
        self.assertIsNone(m.main(['audit']+args+['--start','2'])['next'])
        res=m.main(['read']+args+['--file',rel,'--sha256',digest])
        self.assertEqual(res['next'],2)
        with self.assertRaises(m.Stop):
            m.main(['read']+args+['--file',rel,'--sha256','bad'])
    def test_20_no_focus_change(self):
        m.save(self.r,self.p)
        m.save(self.r,sample(self.r,'q02',task='FB001',focus=False))
        self.assertEqual(self.state()['focus'],'T001')
        self.assertEqual(self.state('FB001')['selected'],'FB001')
    def test_21_future_format(self):
        m.save(self.r,self.p)
        path=self.r/m.META
        info=m.load(path.read_bytes())
        path.write_bytes(m.encode(dict(info,format=999)))
        with self.assertRaises(m.Stop):
            m.scan(self.r)
    def test_22_no_overwrite(self):
        m.create(self.r,'sample',b'old')
        with self.assertRaises(FileExistsError):
            m.create(self.r,'sample',b'new')
        self.assertEqual((self.r/'sample').read_bytes(),b'old')
    def test_23_malformed(self):
        with self.assertRaises(m.Stop):
            m.load('{"req":1,"req":2}')
        with self.assertRaises(m.Stop):
            m.save(self.r,dict(self.p,status='假设完成'))
    def test_24_new_request_same_time(self):
        p=dict(self.p)
        with ThreadPoolExecutor(max_workers=2) as pool:
            rs=list(pool.map(lambda x:cli(self.r,'save',x),[p,p]))
        self.assertIn(0,[r for r,_ in rs])
        self.assertEqual(self.state()['records'],1)
        self.assertEqual(m.save(self.r,p)['number'],1)

    def test_25_legacy_refs(self):
        (self.r/'001_总索引.md').write_bytes(b'H023_xxx')
        self.assertEqual(self.state()['next_number'],24)
        self.assertTrue(self.state()['issues'])
        with self.assertRaises(m.Stop):
            m.save(self.r,sample(self.r,review=self.state()['legacy_digest']))
    def test_26_rule_copy(self):
        a=m.save(self.r,self.p)
        path=self.r/a['protocol']
        self.assertTrue(path.is_file())
        path.write_bytes(b'custom prior instructions')
        b=m.save(self.r,sample(self.r,'q02'))
        self.assertEqual(path.read_bytes(),b'custom prior instructions')
        self.assertIn('已保留',b['protocol'])
        self.assertEqual(self.state()['legacy_count'],0)
    def test_27_wrong_project_file(self):
        artifact=self.r.parent/'other.txt'
        artifact.write_bytes(b'private')
        with self.assertRaises(m.Stop):
            m.save(self.r,dict(self.p,artifacts=['../other.txt']))
        self.assertEqual(self.state()['records'],0)
    def test_28_early_rule(self):
        m.save(self.r,dict(self.p,rules=[rule('project')]))
        for i in range(5):
            m.save(self.r,sample(self.r,'change'+str(i)))
        self.assertEqual(self.state()['current_rules'][0]['value'],'四板三缝')
        self.assertEqual(len(self.state()['tasks']),1)
    def test_29_crash_not_model_success(self):
        self.assertIn('未见结构异常',self.state()['check'])
        a=m.save(self.r,self.p)
        self.assertEqual(a['verified_record'],self.p)
        self.assertIn('请核对需求语义',a['scope'])


    def cmd(self,*args):
        return m.main(list(args)+['--project',str(self.r)])

    def bound(self):
        f=self.r/'data.csv'
        f.write_bytes(b'quantity\n100\n')
        packet=self.cmd('prepare','--task','T001','--input',f.name)
        return f,dict(self.p,details=packet['details'],artifacts=packet['artifacts'],done='quantity=100')

    def test_30_stale_evidence(self):
        f,p=self.bound()
        f.write_bytes(b'quantity\n200\n')
        with self.assertRaisesRegex(m.Stop,'发生变化'):
            m.save(self.r,p)
        self.assertEqual(self.state()['records'],0)
        with self.assertRaises(m.Stop):
            m.save(self.r,dict(p,details={}))
        self.assertFalse((self.r/m.META).exists())

    def test_31_output_and_retry(self):
        f,p=self.bound()
        out=self.r/'report.md'
        out.write_bytes(b'ok')
        p['details']['awm13']['outputs']=self.cmd('capture','--input',out.name)
        p['artifacts'].append(out.name)
        d=m.save(self.r,p)
        out.unlink()
        again=m.save(self.r,p)
        self.assertEqual(again['id'],d['id'])
        self.assertIn(out.name,again['changed_since'])
        self.assertTrue(self.cmd('lookup','--request',p['request'])['verified'])
        self.assertFalse(self.cmd('lookup','--request','absent')['found'])

    def test_32_quarantine(self):
        d=m.save(self.r,dict(self.p,rules=[rule('project','原要求')]))
        p=sample(self.r,'q2',task='T002',rules=[rule('project','未确认')])
        with patch.object(m,'confirm',side_effect=OSError('interrupt')):
            self.assertRaises(OSError,m.save,self.r,p)
        s=self.state()
        self.assertEqual((s['head'],s['focus'],s['records'],s['on_disk']),(d['id'],'T001',1,2))
        self.assertEqual(s['current_rules'][0]['value'],'原要求')
        self.assertFalse(self.cmd('lookup','--request','q2')['verified'])
        self.assertEqual(self.cmd('pending')['total'],1)
        m.save(self.r,p)
        self.assertEqual(self.state()['focus'],'T002')

    def test_33_version(self):
        m.save(self.r,dict(self.p,rules=[rule('version','初稿',until='V1'),rule('version','新稿',until='V2')]))
        self.assertEqual(self.state()['current_rules'],[])
        self.assertEqual(len(self.state()['version_candidates']),2)
        s=self.cmd('status','--for-version','V2')
        self.assertEqual([r['value'] for r in s['current_rules']],['新稿'])

    def test_34_rules(self):
        m.save(self.r,dict(self.p,rules=[rule('project','要求A'),rule('task','要求B')]))
        self.assertTrue(self.state()['conflicts'])
        m.save(self.r,sample(self.r,'rev',rules=[rule('task','第三种',kind='idea')]))
        s=self.state()
        self.assertFalse(s['conflicts'])
        self.assertEqual(s['reference_only'][0]['kind'],'idea')
        self.assertIn('已被替代',[r['state'] for r in self.cmd('decisions')['items']])
        m.save(self.r,sample(self.r,'withdraw',rules=[rule('task',None)]))
        self.assertEqual(self.cmd('decisions')['items'][-1]['state'],'已撤销')

    def test_35_downstream(self):
        f,p=self.bound()
        d=m.save(self.r,p)
        for i in (2,3):
            box={'depends':{'T00'+str(i-1):d['id']}}
            d=m.save(self.r,sample(self.r,'seq'+str(i),task='T00'+str(i),details={'awm13':box},status='已完成'))
        self.assertFalse(self.state()['review_required'])
        f.write_bytes(b'changed')
        self.assertEqual(len(self.state()['review_required']),3)
        self.assertEqual(len(self.cmd('check')['findings']),3)
        self.assertEqual(self.cmd('pending')['total'],3)
        self.assertRaises(m.Stop,m.save,self.r,sample(self.r,'q4',task='T004',details={'awm13':{'depends':{'T003':d['id']}}}))

    def test_36_revisions_cycle(self):
        a=m.save(self.r,self.p)
        b=m.save(self.r,sample(self.r,'q2',task='T002',details={'awm13':{'depends':{'T001':a['id']}}}))
        with self.assertRaisesRegex(m.Stop,'循环'):
            m.save(self.r,sample(self.r,'q3',details={'awm13':{'depends':{'T002':b['id']},'rechecked':'已核对'}}))
        m.save(self.r,sample(self.r,'q4'))
        self.assertIn('T002',self.state('T002')['review_required'])

    def test_37_acceptance(self):
        with self.assertRaises(m.Stop):
            m.save(self.r,dict(self.p,status='待验收'))
        box={'waiting':'店主','criteria':'两份输入口径相同'}
        m.save(self.r,dict(self.p,status='待验收',details={'awm13':box}))
        self.assertEqual(self.cmd('pending')['items'][0]['waiting'],'店主')
        with self.assertRaises(m.Stop):
            m.save(self.r,sample(self.r,'q2',status='已完成'))
        a=dict(who='店主',when='2026-12-16',result='通过',scope='汇总口径',evidence='本轮明确同意')
        m.save(self.r,sample(self.r,'q3',status='已完成',details={'awm13':{'acceptance':a}}))
        self.assertEqual(self.cmd('pending')['total'],0)
        self.assertEqual(self.cmd('timeline')['items'][-1]['acceptance'],a)

    def test_38_missing(self):
        f,p=self.bound()
        m.save(self.r,p)
        f.unlink()
        self.assertRaises(m.Stop,m.save,self.r,sample(self.r,'lost'))
        box={'missing':{f.name:'文件移动，需核实位置'}}
        self.assertRaises(m.Stop,m.save,self.r,sample(self.r,'wrong',status='已完成',details={'awm13':box}))
        with self.assertRaisesRegex(m.Stop,'rechecked'):
            m.save(self.r,sample(self.r,'missingcheck',status='受阻',details={'awm13':box}))
        box['rechecked']='已核对原路径，文件不存在'
        m.save(self.r,sample(self.r,'q2',status='受阻',details={'awm13':box}))
        self.assertIn('T001',self.state()['review_required'])

    def test_39_snapshot(self):
        m.save(self.r,self.p)
        before=self.state()
        self.cmd('snapshot')
        self.assertFalse((self.r/m.INDEX/'读取进度').exists())
        x=self.cmd('snapshot','--write')
        snap=self.r/x['snapshot']
        self.assertTrue(snap.is_file())
        snap.write_bytes(b'{}')
        self.assertRaises(m.Stop,self.cmd,'snapshot','--write')
        self.assertEqual(before,self.state())
        self.assertEqual(m.save(self.r,sample(self.r,'q2'))['number'],2)

    def test_40_diagnose(self):
        m.save(self.r,self.p)
        x=m.save(self.r,sample(self.r,'q2'))
        m.save(self.r,sample(self.r,'q3'))
        (self.r/x['path']).unlink()
        before=list(self.r.rglob('*'))
        partial=self.cmd('diagnose')
        self.assertEqual(partial['missing'],['H000002'])
        self.assertEqual(len(partial['partial']),2)
        self.assertEqual(partial['integrity'],'broken')
        rc,out=cli(self.r,'status')
        self.assertEqual(rc,2)
        self.assertIn('diagnosis',out)
        self.assertRaises(m.Stop,m.save,self.r,self.p)
        self.assertEqual(before,list(self.r.rglob('*')))

    def test_41_misc(self):
        x=m.make(self.r,m.INDEX)/'image.png'
        x.write_bytes(b'test')
        self.assertTrue(self.state()['warnings'])
        m.save(self.r,self.p)
        (x.parent/'H000009_fake.bin').write_bytes(b'x')
        self.assertRaises(m.Stop,m.scan,self.r)

    def test_42_privacy(self):
        for msg in ['账号ID：987654321','店铺ID=123456789','GMV：125.5','手机号：13800000000']:
            self.assertRaises(m.Stop,m.save,self.r,dict(self.p,done=msg))
        m.save(self.r,dict(self.p,done='经营结果见来源工作表 B3',title='私有任务名'))
        text=json.dumps(self.cmd('handoff'),ensure_ascii=False)
        self.assertNotIn('私有任务名',text)
        self.assertNotIn('B3',text)
        self.assertNotIn('T001',text)

    def test_43_light(self):
        f,p=self.bound()
        m.save(self.r,p)
        q=self.cmd('prepare','--level','轻量','--task','T001')
        self.assertNotEqual(p['request'],q['request'])
        self.assertEqual(q['done'],p['done'])
        self.assertEqual(m.save(self.r,q)['number'],2)
        f.write_bytes(b'changed')
        self.assertRaises(m.Stop,self.cmd,'prepare','--level','轻量','--task','T001')

    def test_44_bound(self):
        rows=[dict(rule('project','要点'*100),key='key'+str(i)) for i in range(18)]
        m.save(self.r,dict(self.p,rules=rows,details={'证据':'测试'*10000}))
        for action,limit in [('brief',3000),('digest',5000)]:
            out=self.cmd(action)
            self.assertLessEqual(len(m.encode(out).decode()),limit)
            self.assertEqual(out['rule_count'],18)
            self.assertTrue(out['read_more'])
        self.assertEqual(len(self.state()['current_rules']),18)

    def test_45_expiry(self):
        m.save(self.r,dict(self.p,details={'awm13':{'expiry':'2000-01-01'}}))
        self.assertIn('T001',self.state()['review_required'])
        self.assertRaises(m.Stop,m.save,self.r,sample(self.r,'q2',next='继续优化'))

    def test_46_file(self):
        packet=self.r/'packet.json'
        packet.write_bytes(m.encode(self.p))
        result=self.cmd('save','--file',packet.name,'--brief')
        self.assertNotIn('verified_record',result)
        self.assertLessEqual(len(m.encode(result).decode()),1000)
        self.assertEqual(result['number'],1)
        self.assertRaises(m.Stop,self.cmd,'save','--file','../bad.json')

    def test_47_lock(self):
        from time import monotonic
        code="""import sys
sys.path.insert(0,sys.argv[1])
import os
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m
m.LOCK_SECONDS=0.22
try:
    with m.lock(m.root_for(sys.argv[2])):
        print('unexpected')
except m.Stop as e:
    print(e)
"""
        with m.lock(self.r):
            t=monotonic()
            cp=subprocess.run([sys.executable,'-B','-X','utf8','-c',code,str(Path(m.__file__).parent),str(self.r)],capture_output=True,timeout=10)
            self.assertIn('写锁超时',cp.stdout.decode('utf8'),cp.stderr)
            self.assertGreaterEqual(monotonic()-t,.2)
        m.save(self.r,self.p)

    def test_48_stale_recheck(self):
        f,p=self.bound()
        m.save(self.r,p)
        f.write_bytes(b'updated')
        q=sample(self.r,'q2',artifacts=[f.name],details={'awm13':{'inputs':m.evidence(self.r,[f.name])}})
        self.assertRaises(m.Stop,m.save,self.r,q)
        q['details']['awm13']['rechecked']='重新读取首行，已更新统计口径'
        m.save(self.r,q)
        self.assertFalse(self.state()['review_required'])

    def test_49_bad_component(self):
        self.assertRaises(m.Stop,m.safe,self.r,'CON.txt')
        self.assertRaises(m.Stop,m.safe,self.r,'data/NUL')
        self.assertRaises(m.Stop,m.safe,self.r,'data/file.')
        self.assertEqual(m.safe(self.r,'数据/源文件.csv').name,'源文件.csv')

    def test_50_preparation(self):
        p=self.cmd('save','--template','--task','T001')
        self.assertRaises(m.Stop,m.save,self.r,p)
        self.assertFalse(list(self.r.iterdir()))

    def test_51_hash_not_phone(self):
        h='aa13800000000bb'.ljust(64,'a')
        self.assertFalse(m.wf.sensitive({'base':h}))
        self.assertTrue(m.wf.sensitive({'note':'联系 13800000000'}))


    def test_53_resume_from_checkpoint(self):
        m.save(self.r,self.p)
        before={f:f.read_bytes() for f in self.r.rglob('*') if f.is_file()}
        view=self.cmd('brief')
        self.assertIn('直接推进',view['resume_hint'])
        self.assertEqual(view['current']['next'],self.p['next'])
        self.assertEqual(before,{f:f.read_bytes() for f in self.r.rglob('*') if f.is_file()})

    def test_54_protect_terminal_and_blocked(self):
        for i,state in enumerate(['待验收','暂停','待确认','受阻','已完成','已取消']):
            box={'waiting':'委托人','criteria':'确认内容口径'}
            m.save(self.r,sample(self.r,'test'+str(i),task='K'+str(i),status=state,details={'awm13':box}))
            view=self.cmd('brief')
            self.assertNotIn('直接推进',view['resume_hint'])
            self.assertEqual(view['current']['status'],state)
            if state=='待验收':
                # 待验收时必须明确禁止推进与执行 next 的后续动作
                self.assertIn('不推进',view['resume_hint'])
                self.assertIn('不执行 next',view['resume_hint'])

    def test_54b_pending_accept_next_is_not_authority(self):
        # 反例保护：next 里写了“下次继续就做增量”，待验收时也只提示汇报，不视为授权
        box={'waiting':'委托人','criteria':'确认内容口径'}
        m.save(self.r,dict(sample(self.r,'pendnx',status='待验收'),next='下次说继续就按增量重拉并生成新表',details={'awm13':box}))
        view=self.cmd('brief')
        self.assertNotIn('直接推进',view['resume_hint'])
        self.assertIn('不推进',view['resume_hint'])
    def test_55_review_before_continuing(self):
        self.assertNotIn('直接推进',self.cmd('brief')['resume_hint'])
        f,p=self.bound()
        m.save(self.r,p)
        f.write_bytes(b'changed')
        self.assertIn('先核对',self.cmd('digest')['resume_hint'])

    def test_56_unconfirmed_resume(self):
        m.save(self.r,self.p)
        with patch.object(m,'confirm',side_effect=OSError('interrupted')):
            self.assertRaises(OSError,m.save,self.r,sample(self.r,'unconfirmed'))
        view=self.cmd('brief')
        self.assertEqual(view['unconfirmed'],1)
        self.assertNotIn('直接推进',view['resume_hint'])


    def test_57_quick_save(self):
        # quick-save：一条命令建档；第二次省略 task/artifacts 继承旧记录；dry-run 不写入；缺字段报错不落盘
        tf=self.r/'data.csv'; tf.write_bytes(b'x\n1\n')
        rq=dict(task='T001',title='快存任务',goal='验证 quick-save',status='进行中',change='首次',
                done='A',remaining='B',checkpoint='data.csv 第1行',next='用户发起后才做 B',verify='已验 A',
                artifacts=['data.csv'],rules=[rule('task','k1')])
        out=m.quick_save(self.r,rq,write=True,brief=True)
        self.assertEqual(out['result'],'已写入并核验')
        self.assertEqual(out['number'],1)
        self.assertEqual(out['task'],'T001')
        self.assertEqual(out['check']['findings'],[])
        # dry-run should not write
        rq2=dict(request='second',base=self.state()['base'],change='二轮',done='AB',remaining='无',checkpoint='c',next='用户发起后才做 C',verify='已验')
        dr=m.quick_save(self.r,rq2,write=False)
        self.assertTrue(dr['dry_run'])
        self.assertEqual(self.state()['records'],1)
        # second save: inherit task/title/goal/status/artifacts
        out2=m.quick_save(self.r,rq2,write=True,brief=True)
        self.assertEqual(out2['number'],2)
        self.assertEqual(out2['task'],'T001')
        self.assertEqual(out2['status'],'进行中')
        # missing required field raises and does not write
        with self.assertRaises(m.Stop):
            m.quick_save(self.r,dict(change='缺'),write=True)
        self.assertEqual(self.state()['records'],2)


# Exercising real CLI parsing, exit status and files in a second process.
    def invoke(self,action,p,*flags,ok=True):
        argv=[sys.executable,'-B','-X','utf8',str(Path(m.__file__).resolve()),action,'--project',str(self.r)]
        if action=='quick-save':
            argv+=['--req-json','-']
        cp=subprocess.run(argv+list(flags),input=m.encode(p),capture_output=True,timeout=25)
        self.assertEqual(cp.returncode,0 if ok else 2,(cp.stdout.decode(),cp.stderr.decode()))
        return json.loads(cp.stdout)

    def payload(self,**extra):
        extra.setdefault('request',m.uuid.uuid4().hex)
        extra.setdefault('base',m.scan(self.r)['base'])
        return dict({k:self.p[k] for k in ('title','goal',*m.HANDOFF)},**extra)

    def test_58_dry_run_no_writes(self):
        for action in ('save','quick-save'):
            out=self.invoke(action,self.p,'--dry-run','--brief')
            self.assertTrue(out['dry_run'])
            for flags in (('--dry-run',),()):
                self.invoke(action,dict(self.p,status='非法状态'),*flags,ok=False)
                self.invoke(action,dict(self.p,base='f'*64),*flags,ok=False)
        self.invoke('snapshot',{},'--write','--dry-run',ok=False)
        self.assertEqual(list(self.r.iterdir()),[])

    def test_59_quick_cli(self):
        q={k:self.p[k] for k in m.HANDOFF}
        opts=['--task','T002','--level','轻量','--title','批次','--goal','核对','--status','暂停','--request','rq']
        a=self.invoke('quick-save',q,*opts)
        self.assertEqual((a['task'],a['status'],a['request']),('T002','暂停','rq'))
        self.assertEqual(m.wf.opt(self.state()['selected_record'])['level'],'轻量')
        self.invoke('quick-save',dict(q,task='T003'),*opts,ok=False)
        self.invoke('quick-save',dict(q,details={'awm13':{'level':'完整'}}),*opts,ok=False)
        self.assertEqual(self.state()['records'],1)

    def test_60_union(self):
        for k in ('i.csv','o.csv'):
            (self.r/k).write_bytes(b'a')
        q=self.payload(inputs=['i.csv'],outputs=['o.csv'])
        self.invoke('quick-save',dict(q,artifacts=['i.csv']),ok=False)
        self.invoke('quick-save',dict(q,outputs=['i.csv']),ok=False)
        self.invoke('quick-save',dict(q,inputs=['missing.csv']),ok=False)
        v=self.invoke('quick-save',q)
        data=v['verified_record']
        self.assertEqual(data['artifacts'],['i.csv','o.csv'])
        for role,file in [('inputs','i.csv'),('outputs','o.csv')]:
            self.assertEqual(data['details']['awm13'][role],{file:m.sha(b'a')})
            (self.r/file).write_bytes(b'b')
        self.assertEqual(set(self.state()['artifact_changes']),{'i.csv','o.csv'})

    def test_61_verbose(self):
        v=self.invoke('quick-save',self.payload(),'--verbose','--brief')
        self.assertTrue(v['record_fields']['focus'])
        self.assertEqual(v['id'],self.state()['head'])
        self.assertEqual(self.state()['records'],1)
        with patch.object(m.wf,'quality',side_effect=ValueError('optional')):
            v=m.quick_save(self.r,self.payload(focus=False),verbose=True)
        self.assertFalse(v['record_fields']['focus'])
        self.assertIn('error',v['check'])
        self.assertEqual(v['id'],self.state()['head'])

    def test_62_retry_after_focus_change(self):
        q=self.payload(request='again')
        a=self.invoke('quick-save',q)
        self.invoke('quick-save',self.payload(task='T002'))
        b=self.invoke('quick-save',q)
        self.assertEqual(a['id'],b['id'])
        self.assertEqual(self.state()['focus'],'T002')
        self.invoke('quick-save',dict(q,done='不同内容'),ok=False)
        self.assertEqual(self.state()['records'],2)

    def test_63_retry_interrupted(self):
        q=self.payload(request='broken')
        with patch.object(m,'confirm',side_effect=OSError('interrupt')):
            self.assertRaises(OSError,m.quick_save,self.r,q)
        before=m.scan(self.r)['pending'][0]
        self.assertEqual(self.invoke('quick-save',q,'--dry-run')['plan'],'补回执')
        self.assertTrue(self.state()['unconfirmed'])
        self.invoke('quick-save',dict(q,goal='改动'),ok=False)
        self.assertEqual(self.invoke('quick-save',q)['id'],before['id'])
        self.assertFalse(self.state()['unconfirmed'])
        self.assertEqual(self.state()['records'],1)

    def test_64_acceptance_both_forms(self):
        wait={'waiting':'客户','criteria':'数量相同'}
        proof=dict(who='客户',when='2026-12-03',result='通过',scope='全表',evidence='当日明确确认')
        for task,nested in [('A',True),('B',False)]:
            def packet(values):
                return {'details':{'awm13':values}} if nested else values
            self.invoke('quick-save',self.payload(task=task,status='待验收',**packet(wait)))
            q=self.payload(task=task,status='已完成')
            self.invoke('quick-save',q,ok=False)
            self.invoke('quick-save',dict(q,acceptance=dict(proof,result='退回')),ok=False)
            self.invoke('quick-save',dict(q,**packet({'acceptance':proof})))
            self.assertEqual(m.wf.opt(self.state(task)['selected_record'])['acceptance'],proof)
        self.assertEqual(self.cmd('pending')['total'],0)

    def test_65_early_pin_and_missing(self):
        f=self.r/'source'
        f.write_bytes(b'1')
        q=self.payload(details={'awm13':{'inputs':{'source':m.sha(b'1')}}})
        m.quick_save(self.r,q)
        f.write_bytes(b'2')
        with self.assertRaisesRegex(m.Stop,'同一请求 ID'):
            m.quick_save(self.r,dict(q,rechecked='已核'))
        revised=dict(q,request='newpin',base=m.scan(self.r)['base'],rechecked='已核')
        with self.assertRaisesRegex(m.Stop,'文件自核对后发生变化'):
            m.quick_save(self.r,revised)
        f.write_bytes(b'1')
        m.quick_save(self.r,revised,write=False)
        f.unlink()
        m.quick_save(self.r,self.payload(status='受阻',missing={'source':'待找回'},rechecked='已确认文件缺失'))
        f.write_bytes(b'1')
        m.quick_save(self.r,self.payload(inputs=['source'],missing={},rechecked='已找回',status='进行中'))
        self.assertFalse(self.state()['review_required'])

    def test_66_replay_after_rename(self):
        f=self.r/'source'
        f.write_bytes(b'a')
        q=self.payload(request='test',inputs=['source'])
        a=m.quick_save(self.r,q)
        f.rename(self.r/'renamed')
        b=m.quick_save(self.r,q)
        self.assertEqual(a['id'],b['id'])
        self.assertEqual(b['artifact_changes'],1)
        self.assertEqual(self.state()['records'],1)

    def test_67_quick_request_file(self):
        root=Path(m.__file__).resolve().parents[1]
        q=m.load((root/'assets/quick-request.json').read_bytes())
        self.assertRaises(m.Stop,m.quick_save,self.r,q)
        q.update(base=self.state()['base'],request='example')
        path=self.r/'example.json'
        path.write_bytes(m.encode(q))
        args=['quick-save','--req-json',str(path)]
        a=self.cmd(*args)
        b=self.cmd(*args)
        self.assertEqual(a['id'],b['id'])
        self.assertEqual(self.state()['records'],1)

    def test_68_prior_legacy(self):
        (self.r/'001_旧档.md').write_bytes(b'old')
        q=self.payload()
        self.assertRaises(m.Stop,m.quick_save,self.r,q,False)
        s=m.scan(self.r)
        a=m.quick_save(self.r,dict(q,base=s['base'],review=s['legacy_digest']))
        self.assertEqual(a['number'],1)
        self.assertTrue(m.reviewed(m.scan(self.r)))

    def test_69_recheck_pending_files(self):
        f=self.r/'f'
        f.write_bytes(b'first')
        q=self.payload(inputs=['f'],request='recover')
        with patch.object(m,'confirm',side_effect=OSError('simulate')):
            self.assertRaises(OSError,m.quick_save,self.r,q)
        f.write_bytes(b'changed')
        self.assertRaises(m.Stop,m.quick_save,self.r,q)
        self.assertTrue(self.state()['unconfirmed'])

    def test_70_file_scope_and_branch(self):
        m.quick_save(self.r,self.payload(task='A'))
        m.quick_save(self.r,self.payload(task='B',focus=False))
        m.quick_save(self.r,self.payload(task='B'))
        self.assertEqual(self.state()['focus'],'A')
        m.quick_save(self.r,self.payload(task='B',focus=True))
        self.assertEqual(self.state()['focus'],'B')


    def test_71_no_implicit_task_for_branch_only(self):
        m.quick_save(self.r,self.payload(task='X',focus=False))
        self.assertRaises(m.Stop,m.quick_save,self.r,self.payload())
        self.assertEqual(self.state()['records'],1)

    def test_72_receipt_summary(self):
        brief=self.invoke('save',self.p,'--brief')
        self.assertEqual((brief['task'],brief['status']),('T001','进行中'))

    def test_73_duplicate_concurrent_request(self):
        q=self.payload(request='same')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.invoke('quick-save',q),range(2)))
        self.assertEqual(results[0]['id'],results[1]['id'])
        self.assertEqual(self.state()['records'],1)


    def test_74_original_requirement_not_dropped(self):
        m.quick_save(self.r,self.payload(details={'原始需求':'排除退款订单','下次交接':'仅本次检查'},
                                         rules=[rule(key='时间',value='付款日')]))
        m.quick_save(self.r,self.payload(next='核对第3行'))
        for mode in ('brief','digest','resume'):
            v=self.cmd(mode)
            self.assertEqual(v['sources_to_check'][0]['value'],'排除退款订单')
            self.assertEqual(v['rules'][0][2],'付款日')
            self.assertNotIn('仅本次检查',str(v))
        self.assertEqual(self.state()['requirement_sources'][0]['record'],'H000001')

    def test_75_separate_task(self):
        m.quick_save(self.r,self.payload(details={'原始需求':'第一组要求'}))
        m.quick_save(self.r,self.payload(task='B',focus=False,details={'原始需求':'第二组要求'}))
        self.assertNotIn('第二组要求',str(self.cmd('resume')))
        self.assertNotIn('第一组要求',str(self.cmd('resume','--task','B')))
        self.assertEqual(self.cmd('search','--query','第一组','--task','B')['total'],0)

    def test_76_non_destructive_consolidation(self):
        m.quick_save(self.r,self.payload(details={'原始需求':'退款排除'},rules=[rule(key='退款',value='排除')]))
        note={'已整理原始要求':{'截至':'H000001','依据':'用户改为包含退款'}}
        m.quick_save(self.r,self.payload(details=note,rules=[rule(key='退款',value='包含')]))
        v=self.cmd('resume')
        self.assertNotIn('sources_to_check',v)
        self.assertEqual(v['last_consolidation']['record'],'H000002')
        self.assertEqual(v['rules'][0][2],'包含')
        self.assertEqual(self.cmd('search','--query','退款排除')['total'],1)
        self.assertRaises(m.Stop,m.quick_save,self.r,self.payload(details=note,rules=[rule()]))
        self.assertEqual(self.state()['records'],2)

    def test_77_revocation(self):
        m.quick_save(self.r,self.payload(rules=[rule()]))
        m.quick_save(self.r,self.payload(rules=[rule(value=None)]))
        self.assertFalse(self.cmd('resume')['rules'])
        self.assertEqual(self.cmd('decisions')['items'][0]['state'],'已撤销')

    def test_78_search(self):
        for j in range(3):
            m.quick_save(self.r,self.payload(change='ＡＢＣ 订单'+str(j)))
        v=self.cmd('search','--query','abc 订单','--limit','2')
        self.assertEqual((v['total'],v['next']),(3,3))
        self.assertEqual(v['items'][0]['record'],'H000003')
        hit=self.cmd('search','--query','abc','--start','3')['items'][0]
        self.assertEqual(hit['record'],'H000001')
        self.assertIn('订单0',str(self.cmd('read','--file',hit['path'],'--sha256',hit['sha256'])))
        self.assertRaises(m.Stop,self.cmd,'search','--query','  ')

    def test_79_no_silent_truncation(self):
        p=self.payload(details={'原始需求':'不要改原件'*800})
        m.quick_save(self.r,p)
        self.assertTrue(self.cmd('resume')['read_more'])
        self.assertEqual(self.state()['requirement_sources'][0]['value'],p['details']['原始需求'])
        self.assertLess(len(m.encode(self.cmd('brief')).decode()),3000)

    def test_80_pending_not_searchable(self):
        r=m.quick_save(self.r,self.payload(details={'原始需求':'未回执原文'}))
        (self.r/m.PROOF/(r['id']+'.json')).unlink()
        self.assertEqual(self.cmd('search','--query','未回执原文')['total'],0)
        self.assertNotIn('未回执原文',str(self.cmd('resume')))

    def test_81_no_action_if_inactive(self):
        for status in ('受阻','暂停','待确认','待验收','已完成','已取消'):
            m.quick_save(self.r,self.payload(status=status,waiting='客户',criteria='核对明细',
                          next='不要执行此操作',task='K'+str(self.state()['records'])))
            self.assertNotIn('不要执行此操作',str(self.cmd('resume')))
        self.assertNotIn('next',self.cmd('resume')['current'])

    def test_82_source_dedup_version(self):
        for ver in ('v1','v1','v2'):
            m.quick_save(self.r,self.payload(version=ver,details={'用户要求':'数量按组统计'}))
        v=self.cmd('resume')
        self.assertEqual(v['source_count'],2)
        self.assertTrue(v['sources_to_check'][1]['other_version'])

    def test_83_new_readonly(self):
        self.cmd('resume')
        self.cmd('search','--query','项目')
        self.assertFalse(list(self.r.iterdir()))

    def test_84_changed_input_no_next(self):
        f=self.r/'订单.csv'
        f.write_bytes(b'old')
        m.quick_save(self.r,self.payload(inputs=['订单.csv']))
        f.write_bytes(b'new')
        self.assertNotIn('next',self.cmd('resume')['current'])
        self.assertTrue(self.cmd('resume')['issues'])

    def amendment(self,**kw):
        q=dict(rules_only=True,task='T001',request='amendment',base=m.scan(self.r)['base'],
               change='按用户要求修订结构',rules=[rule(value='六板五缝',kind='correction')])
        q.update(kw)
        return q

    def test_85_find_named_file_without_focus_change(self):
        (self.r/'退款Ａ.csv').write_bytes(b'1')
        m.quick_save(self.r,self.payload(title='五月汇总',outputs=['退款Ａ.csv']))
        m.quick_save(self.r,self.payload(task='B',title='报价表'))
        before=m.scan(self.r)['base']
        for query in ['五月','退款a.csv','退款 CSV']:
            view=self.cmd('resume','--query',query)
            self.assertEqual((view['focus'],view['selected'],view['match']['record']),('B','T001','H000001'))
        self.assertEqual(m.scan(self.r)['base'],before)
        self.assertRaises(m.Stop,self.cmd,'resume','--query','五月','--task','B')

    def test_86_ambiguous_or_absent(self):
        for t in ('五月','六月'):
            m.quick_save(self.r,self.payload(task='A'+str(self.state()['records']),title=t+'汇总'))
        for q,total in [('汇总',2),('七月',0)]:
            v=self.cmd('resume','--query',q,'--limit','1')
            self.assertIsNone(v['selected'])
            self.assertIsNone(v['current'])
            self.assertEqual(v['total'],total)
            self.assertNotIn(self.p['next'],str(v))
        self.assertEqual(self.cmd('resume','--query','汇总','--limit','1')['next'],2)

    def test_87_inactive_and_unconfirmed_matches(self):
        m.quick_save(self.r,self.payload(status='已完成',title='结算表'))
        r=m.quick_save(self.r,self.payload(task='B',title='报价表'))
        (self.r/m.PROOF/(r['id']+'.json')).unlink()
        self.assertNotIn('next',self.cmd('resume','--query','结算表')['current'])
        self.assertEqual(self.cmd('resume','--query','报价表')['total'],0)

    def test_88_decision_lineage(self):
        m.quick_save(self.r,self.payload(rules=[rule(),rule('project','另一项目约定')]))
        m.quick_save(self.r,self.payload(rules=[rule(value='修订版')]))
        m.quick_save(self.r,self.payload(rules=[rule(value=None)]))
        m.quick_save(self.r,self.payload(task='B',rules=[rule(value='同名其他任务')]))
        items=self.cmd('decisions','--task','T001','--query','四板三缝')['items']
        self.assertEqual([r['value'] for r in items],['四板三缝','修订版',None])
        self.assertEqual(items[0]['by'],'H000002')
        self.assertEqual(items[1]['state'],'已撤销')

    def test_89_rules_only_replay_and_focus(self):
        m.quick_save(self.r,self.payload(rules=[rule()],details={'采用版本':'第一版','原始需求':'原始说明'}))
        m.quick_save(self.r,self.payload(task='B'))
        req=self.amendment()
        self.assertTrue(self.invoke('quick-save',req,'--dry-run')['dry_run'])
        self.assertEqual(self.state()['records'],2)
        first=self.invoke('quick-save',req,'--brief')
        self.assertEqual(first['id'],self.invoke('quick-save',req,'--brief')['id'])
        view=self.state('T001')
        self.assertEqual((view['focus'],view['records']),('B',3))
        self.assertEqual(view['requirement_sources'][0]['record'],'H000001')
        self.assertEqual(view['current_rules'][0]['value'],'六板五缝')
        p=view['selected_record']['data']
        self.assertEqual(p['details']['采用版本'],'第一版')
        for field in ('goal','title','status','checkpoint','next','done','remaining','verify'):
            self.assertEqual(p[field],self.p[field])

    def test_90_fail_closed_amendment(self):
        self.assertRaises(m.Stop,m.quick_save,self.r,self.amendment())
        m.save(self.r,self.p)
        for args in [dict(rules=[]),dict(done='修改'),dict(status='已完成'),dict(base='0'*64),
                     dict(change='手机号：13800000000'),dict(rules_only='true')]:
            self.assertRaises(m.Stop,m.quick_save,self.r,self.amendment(**args))
        self.assertEqual(self.state()['records'],1)

    def test_91_changed_evidence_for_amendment(self):
        f,p=self.bound()
        m.save(self.r,p)
        req=self.amendment()
        f.write_bytes(b'changed')
        self.assertRaises(m.Stop,m.quick_save,self.r,req)
        self.assertEqual(self.state()['records'],1)

    def test_92_interrupted_amendment(self):
        m.save(self.r,self.p)
        q=self.amendment()
        with patch.object(m,'confirm',side_effect=OSError('simulate')):
            self.assertRaises(OSError,m.quick_save,self.r,q)
        self.assertTrue(self.state()['unconfirmed'])
        m.quick_save(self.r,q)
        self.assertEqual(self.state()['records'],2)
        self.assertFalse(self.state()['unconfirmed'])

    def test_93_consolidation_across_upgrade(self):
        with patch.object(m,'SKILL','1.6.0'):
            m.quick_save(self.r,self.payload(details={'原始需求':'原始说明'}))
            note={'已整理原始要求':{'截至':'H000001','依据':'核对第一轮'}}
            m.quick_save(self.r,self.payload(rules=[rule()],details=note))
        m.quick_save(self.r,self.amendment())
        view=self.cmd('resume')
        self.assertEqual(view['last_consolidation']['record'],'H000002')
        self.assertNotIn('sources_to_check',view)
        self.assertEqual(self.cmd('search','--query','原始说明')['total'],1)

    def test_94_amendment_upstream_and_waiting(self):
        r=m.quick_save(self.r,self.payload(task='A'))
        m.quick_save(self.r,self.payload(task='T001',status='待验收',waiting='委托人',
                     criteria='核对结构',depends={'A':r['id']}))
        m.quick_save(self.r,self.amendment())
        view=self.cmd('resume')
        self.assertEqual((view['waiting'],view['criteria']),('委托人','核对结构'))
        self.assertNotIn('next',view['current'])
        m.quick_save(self.r,self.payload(task='A'))
        self.assertRaises(m.Stop,m.quick_save,self.r,self.amendment(request='new'))

if __name__=='__main__':
    from test_resilience import ResilienceTests
    from test_stages import StageTests
    from test_archive import ArchiveTests
    from test_cache import CacheTests
    from test_guard import GuardTests,RevisionTests
    from test_v3 import V3Tests
    from test_optimized import SecretFilterTests,FastReadV2Tests,GitFastPathTests,FastParserTests
    from test_repair321 import Repair321Tests,Repair340Tests
    from test_session330 import SessionTests,DisableAndSession340Tests
    unittest.main(verbosity=2)
