"""Portable handoff and stage regression tests. No live project is opened."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import os
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m

def phase(k,**changes):
    return dict(id=k,title='阶段 '+k,check='核对该批编号和数量',**changes)

class StageTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name).resolve()/'资料 A'
        self.root.mkdir()
        self.seq=0

    def req(self,delta=None,**kw):
        self.seq+=1
        q=dict(request='r'+str(self.seq),task='T1',base=m.scan(self.root)['base'],
               title='样品',goal='比对差异',change='整理清单',done='第一批已核',remaining='第二批',
               checkpoint='第10件',next='核对第二批',verify='第一批 10 件无遗漏')
        if delta is not None:
            q['details']={'stages_v1':delta}
        q.update(kw)
        return q

    def save(self,*args,**kw):
        return m.quick_save(self.root,self.req(*args,**kw))

    def run_cmd(self,*args):
        return m.main([*args,'--project',str(self.root)])

    def test_restore_changed_input(self):
        file=self.root/'input'
        file.write_bytes(b'a')
        self.save(inputs=['input'])
        file.unlink()
        self.save(status='受阻',missing={'input':'未同步'},rechecked='核实文件未同步')
        self.save(status='受阻')
        file.write_bytes(b'b')
        with self.assertRaises(m.Stop):
            self.save(inputs=['input'],missing={},status='进行中')
        self.save(inputs=['input'],missing={},status='进行中',rechecked='重新比对新批次清单')

    def test_restore_identical(self):
        (self.root/'input').write_bytes(b'a')
        self.save(inputs=['input'])
        self.save(status='受阻',missing={'input':'未同步'},rechecked='核实文件未同步')
        self.save(inputs=['input'],missing={},status='进行中')

    def test_unknown_original(self):
        self.save(status='受阻',missing={'input':'原件待找回'})
        (self.root/'input').write_bytes(b'a')
        with self.assertRaises(m.Stop):
            self.save(inputs=['input'],missing={},status='进行中')

    def test_extend_expiry(self):
        self.save(expiry='2000-01-01')
        with self.assertRaises(m.Stop):
            self.save(expiry='2099-01-01')
        self.save(expiry='2099-01-01',rechecked='已重查新标准')
        self.assertFalse(self.run_cmd('resume')['issues'])

    def test_blocked_parent(self):
        for status in ['受阻','暂停','待确认','已取消']:
            a=self.save(status=status)
            with self.assertRaises(m.Stop):
                self.save(task='T2',depends={'T1':a['id']})
        self.save(task='T2',depends={'T1':a['id']},status='受阻')

    def test_closed_hint(self):
        self.save(details={'原始需求':'两批','stages_v1':[phase('A',state='已核验',evidence='核对十项')]})
        for flags in [(),('--minimal',)]:
            self.assertIn('整体',self.run_cmd('resume',*flags)['resume_hint'])

    def test_alias_and_tag(self):
        self.save(aliases=['销售报表'],tags=['Sales'])
        self.save()
        for term in ['销售报表','sales']:
            self.assertEqual(self.run_cmd('resume','--minimal','--query',term)['selected'],'T1')
        self.save(task='T2',aliases=['销售报表'])
        self.assertIsNone(self.run_cmd('resume','--minimal','--query','销售报表')['selected'])
        self.save(task='T1',aliases=[],tags=[])
        self.assertEqual(self.run_cmd('resume','--query','销售报表')['selected'],'T2')
        with self.assertRaises(m.Stop):
            self.save(tags=['A','ａ'])

    def delta(self,**kw):
        q=dict(base=m.scan(self.root)['base'],request='delta1',task='T1',
               change='完成抽检',verify='抽查三件无误',checkpoint='第13件')
        q.update(kw)
        return q

    def test_delta_retry(self):
        self.save(details={'用户原话':'核实尺寸'},rechecked='复核样品')
        q=self.delta()
        path=self.root/'q.json'
        path.write_bytes(m.encode(q))
        flags=['delta-save','--req-json',str(path)]
        self.assertTrue(self.run_cmd(*flags,'--dry-run')['dry_run'])
        first=self.run_cmd(*flags)
        d=self.run_cmd('status')['selected_record']
        self.assertEqual(d['data']['next'],'核对第二批')
        self.assertNotIn('用户原话',d['data']['details'])
        self.assertNotIn('rechecked',m.wf.opt(d))
        self.save()
        self.assertEqual(first['id'],self.run_cmd(*flags)['id'])
        with self.assertRaises(m.Stop):
            m.quick_save(self.root,dict(q,request='late'),delta=True)

    def test_delta_file_guard(self):
        f=self.root/'a'
        f.write_bytes(b'a')
        self.save(inputs=['a'])
        f.write_bytes(b'b')
        with self.assertRaises(m.Stop):
            m.quick_save(self.root,self.delta(),delta=True)

    def test_delta_terminal(self):
        self.save(status='已完成')
        with self.assertRaises(m.Stop):
            m.quick_save(self.root,self.delta(),delta=True)

    def test_auto_skip(self):
        self.save()
        q=self.req()
        self.assertTrue(m.quick_save(self.root,q,auto=True)['skipped'])
        self.assertEqual(len(m.scan(self.root)['records']),1)
        self.assertEqual(m.quick_save(self.root,q)['number'],2)
        self.assertEqual(m.quick_save(self.root,self.req(checkpoint='第12件'),auto=True)['number'],3)

    def test_lessons(self):
        self.save(details={'失败尝试':'旧模板丢失前导零'})
        self.save()
        self.assertEqual(self.run_cmd('lessons','--query','前导零')['total'],1)
        self.assertEqual(self.run_cmd('lessons','--query','其他')['total'],0)

    def test_minimal_keeps_warning(self):
        self.save(expiry='2000-01-01')
        v=self.run_cmd('resume','--minimal')
        self.assertTrue(v['issues'])
        self.assertNotIn('next',v['current'])

    def test_branch_and_delta(self):
        self.save([phase('B',after=['A']),phase('A'),phase('C',state='受阻',note='缺样品')])
        self.assertEqual(self.run_cmd('resume')['stages']['first'],['A'])
        self.save([dict(id='A',state='已核验',evidence='清单 10 项已逐条复查')])
        self.save()
        self.assertEqual([r['id'] for r in self.run_cmd('context','--section','ready')['items']],['B'])
        self.assertEqual(self.run_cmd('context')['items'][1]['record'],'H000002')

    def test_invalid_plan(self):
        for delta in [[],[phase('X'),phase('X')],[phase('X',after=['Y'])],
                      [phase('X',after=['Y']),phase('Y',after=['X'])],
                      [phase('X',state='已核验')],[phase('X',state='受阻')],
                      [phase('X',state='已核验',evidence='通过')],
                      [phase('X'),phase('Y',state='进行中',after=['X'])]]:
            self.assertRaises(m.Stop,self.save,delta)
        self.assertFalse(list(self.root.iterdir()))

    def test_closure(self):
        self.save([phase('A')])
        for state in ['已完成','待验收']:
            self.assertRaises(m.Stop,self.save,status=state,waiting='对方',criteria='逐行复核')
        self.save([dict(id='A',state='已核验',evidence='共 10 项，主键无重号')],status='已完成')
        self.assertTrue(self.run_cmd('resume')['stages']['closed'])
        self.assertNotIn('first',self.run_cmd('resume')['stages'])

    def test_cascade(self):
        self.save([phase(k,after=list(dep),state='已核验',evidence='该批已核十项')
                   for k,dep in [('A',''),('B','A'),('C','B'),('D','')]])
        self.save([dict(id='A',state='待做',note='用户改了范围')])
        rows=self.run_cmd('context')['items']
        self.assertEqual([r['state'] for r in rows],['待做']*3+['已核验'])
        self.assertNotIn('evidence',rows[2])
        self.assertEqual(self.run_cmd('resume')['stages']['first'],['A'])

    def test_isolation(self):
        self.save([phase('A')])
        self.save([phase('B')],task='T2')
        self.assertEqual(self.run_cmd('resume')['stages']['first'],['B'])
        self.assertNotIn('阶段 B',self.run_cmd('card','--task','T1')['markdown'])

    def test_interruption(self):
        self.save([phase('A')])
        q=self.req([dict(id='A',state='进行中',note='批次 2')])
        with patch.object(m,'confirm',side_effect=OSError):
            self.assertRaises(OSError,m.quick_save,self.root,q)
        self.assertEqual(self.run_cmd('context')['items'][0]['state'],'待做')
        self.assertRaises(m.Stop,self.run_cmd,'card','--write')
        self.assertEqual(m.quick_save(self.root,q)['id'],m.quick_save(self.root,q)['id'])
        self.assertEqual(self.run_cmd('context')['items'][0]['state'],'进行中')

    def test_move_and_card(self):
        (self.root/'原件.csv').write_bytes(b'1')
        self.save([phase('A')],inputs=['原件.csv'])
        before=self.run_cmd('resume')
        view=self.run_cmd('card')
        self.assertFalse((self.root/m.INDEX/'读取进度').exists())
        self.assertNotIn(str(self.root),view['markdown'])
        card=self.run_cmd('card','--write')
        self.assertEqual((self.root/card['path']).read_bytes(),view['markdown'].encode())
        self.assertEqual(before,self.run_cmd('resume'))
        self.root=shutil.copytree(self.root,self.root.parent/'新设备')
        self.assertNotEqual(before['base'],self.run_cmd('resume')['base'])
        self.assertEqual(before['current'],self.run_cmd('resume')['current'])
        self.assertEqual(card,self.run_cmd('card','--write'))
        (self.root/'原件.csv').write_bytes(b'2')
        self.assertRaises(m.Stop,self.run_cmd,'card','--write')
        self.assertNotIn('first',self.run_cmd('resume')['stages'])

    def test_portable_note_review(self):
        self.save([phase('A')])
        folder=m.make(self.root,m.INDEX+'/便携续记')
        (folder/'交接-01.md').write_bytes('用户改动待核验'.encode())
        self.assertTrue(self.run_cmd('resume')['issues'])
        self.assertRaises(m.Stop,self.save)
        self.save(review=self.run_cmd('audit')['legacy_digest'])
        self.assertFalse(self.run_cmd('resume')['issues'])

    def test_large_board(self):
        self.save([phase('P'+str(i),after=['P'+str(i-1)] if i else []) for i in range(1500)])
        self.assertEqual(self.run_cmd('resume')['stages']['first'],['P0'])
        page=self.run_cmd('context','--start','1499','--limit','1')
        self.assertEqual((page['total'],page['next'],page['items'][0]['id']),(1500,1500,'P1498'))
        self.assertLessEqual(len(m.encode(self.run_cmd('resume')).decode()),5000)

    def test_sections(self):
        self.save([phase('A')],rules=[dict(scope='task',key='时间'+str(i),value='发货日',source='用户',reason='确认') for i in range(30)])
        v=self.run_cmd('context','--section','rules','--start','25','--limit','3')
        self.assertEqual((len(v['items']),v['next'],v['total']),(3,28,30))
        self.assertEqual(self.run_cmd('context','--section','files')['total'],0)
        self.assertIn('发货日',self.run_cmd('card')['markdown'])

    def test_stale_request(self):
        self.save([phase('A')])
        q=self.req([dict(id='A',state='进行中')])
        self.save()
        self.assertRaises(m.Stop,m.quick_save,self.root,q)
        q.pop('base')
        self.assertRaises(m.Stop,m.quick_save,self.root,q)

    def test_stalled(self):
        self.save([phase('A',state='受阻',note='未提供样品'),phase('B',after=['A'])])
        self.assertNotIn('next',self.run_cmd('resume')['current'])
        self.assertNotIn('待核实的下一步',self.run_cmd('card')['markdown'])
        self.assertRaises(m.Stop,self.save,[dict(id='B',state='进行中')])
        self.assertRaises(m.Stop,self.save,[dict(id='A',state='已取消',note='不再需要')])
        self.save([dict(id='A',state='待做')])
        self.assertEqual(self.run_cmd('resume')['stages']['first'],['A'])

    def test_replay_many_deltas(self):
        import stages
        def record(n,delta):
            return dict(n=n,skill='1.8.0',data=dict(task='T1',details={'stages_v1':delta}))
        rows=[phase(str(i),after=[str(i-1)] if i else []) for i in range(1500)]
        events=[record(1,rows)]
        events.extend(record(i+2,[dict(id=str(i),state='已核验',evidence='该批数量一致')]) for i in range(1000))
        self.assertEqual(next(stages.candidates(stages.replay(events,'T1')))['id'],'1000')

    def test_nonadvancing(self):
        self.save([phase('A')],status='暂停',next='未授权操作')
        self.assertNotIn('未授权操作',self.run_cmd('card')['markdown'])
        self.assertRaises(m.Stop,self.run_cmd,'context','--section','ready')

    def test_old_consolidation(self):
        with patch.object(m,'SKILL','1.7.0'):
            self.save(details={'原始需求':'旧条件'})
            self.save(details={'已整理原始要求':{'截至':'H000001','依据':'原条件改动'}},
                      rules=[dict(scope='task',key='条件',value='新条件',source='用户',reason='确认')])
        self.save([phase('A')])
        self.assertNotIn('sources_to_check',self.run_cmd('resume'))
        self.assertEqual(self.run_cmd('resume')['last_consolidation']['record'],'H000002')

    def test_existing_requires_snapshot(self):
        stale=self.req()
        self.save(checkpoint='第八件')
        for remove in ('request','base',None):
            p=dict(stale)
            if remove:
                p.pop(remove)
            self.assertRaises(m.Stop,m.quick_save,self.root,p)
        self.assertEqual(self.run_cmd('status')['records'],1)

    def test_approval_survives_rework(self):
        self.save(status='待验收',waiting='客户',criteria='合计')
        for state in ('暂停','受阻','待确认','进行中','已取消','待开始'):
            self.save(status=state)
            self.assertRaises(m.Stop,self.save,status='已完成')
        proof=dict(who='客户',when='2026-01-01',scope='全表',result='通过',evidence='客户已签字')
        for value in ('无','暂无','未验收','未验证','待定','-','n/a'):
            self.assertRaises(m.Stop,self.save,status='已完成',acceptance=dict(proof,evidence=value))
        for value in ('退回','部分通过'):
            self.save(status='进行中',acceptance=dict(proof,result=value))
            self.assertRaises(m.Stop,self.save,status='已完成')
        self.save(status='已完成',acceptance=proof)
        self.save(status='进行中')
        self.assertRaises(m.Stop,self.save,status='已完成')
        self.save(status='已完成',acceptance=dict(proof,result='用户取消验收',evidence='客户明确要求本次免验'))

    def test_proof_after_rule_revision(self):
        self.save(status='待验收',waiting='客户',criteria='全部条目')
        proof=dict(who='客户',when='2026-01-01',scope='全表',result='通过',evidence='客户确认三批无误')
        self.save(status='已完成',acceptance=proof)
        rule=dict(scope='project',key='语言',value='中文',source='用户',reason='方便阅读')
        m.quick_save(self.root,dict(task='T1',base=m.scan(self.root)['base'],request='mod',
                                   change='更新语言',rules_only=True,rules=[rule]))
        card=self.run_cmd('card')['markdown']
        self.assertIn('客户确认三批无误',card)
        self.assertIn('H000002',card)
        self.assertNotIn('acceptance',m.wf.opt(self.run_cmd('status')['selected_record']))
        self.assertRaises(m.Stop,self.save,status='已完成',version='new')
        self.save(status='进行中')
        self.assertNotIn('客户确认三批无误',self.run_cmd('card')['markdown'])

    def test_190_stage_and_resolution(self):
        with patch.object(m,'SKILL','1.9.0'):
            self.save(details={'原始需求':'样品','stages_v1':[phase('A')]})
            self.save(details={'已整理原始要求':{'截至':'H000001','依据':'已核原文'}},
                      rules=[dict(scope='task',key='样品',value='五件',source='用户',reason='核对')])
        with patch.object(m,'SKILL','1.10.0'):
            v=self.run_cmd('status')
            self.assertEqual(v['last_consolidation']['record'],'H000002')
            self.assertEqual(v['stages']['A']['state'],'待做')
            self.assertRaises(m.Stop,self.save,status='已完成')
        self.assertRaises(m.Stop,self.save,details={'stages_v2':[phase('B')]})

    def test_old_unproven_completion_cannot_justify_new_work(self):
        self.save(status='待验收',waiting='客户',criteria='全部条目')
        self.save(status='进行中')
        # Reproduce an old archive written before the cross-record check existed.
        with patch.object(m.wf,'acceptance_history',return_value=None):
            old=self.save(status='已完成')
        self.assertTrue(self.run_cmd('status')['issues'])
        self.assertRaises(m.Stop,self.save,task='B',depends={'T1':old['id']})
        self.assertRaises(m.Stop,self.run_cmd,'card')
        self.save(status='已完成',acceptance=dict(who='客户',when='2026-01-01',scope='全表',
                                                 result='通过',evidence='用户核对原件并确认'))
        self.assertFalse(self.run_cmd('status')['issues'])

    def test_legacy_stage_field_not_reinterpreted(self):
        import stages
        row=dict(n=1,skill='1.7.0',data=dict(task='T1',details={'stages_v1':'旧版备注'}))
        self.assertEqual(stages.replay([row],'T1'),{})

    def test_same_identity(self):
        a=self.root/'Data.csv'
        b=self.root/'data.csv'
        a.write_bytes(b'a')
        if b.exists() and a.samefile(b):
            self.assertRaises(m.Stop,self.save,inputs=[a.name],outputs=[b.name])
        else:
            b.write_bytes(b'b')
            self.save(inputs=[a.name],outputs=[b.name])

    def test_no_action_across_surfaces(self):
        for status in ('待验收','暂停','受阻','待确认','已取消','已完成'):
            self.save(task='T'+str(self.seq),status=status,waiting='客户',criteria='全部条目',next='勿执行')
            for action in ('resume','brief','digest','snapshot'):
                self.assertNotIn('next',self.run_cmd(action)['current'])
        self.save(task='Active',status='进行中')
        self.assertIn('next',self.run_cmd('brief')['current'])

    def test_delta_auto_after_quote(self):
        self.save(details={'原始需求':'核对数量'})
        q=self.delta(change='整理清单',verify='第一批 10 件无遗漏',checkpoint='第10件')
        self.assertTrue(m.quick_save(self.root,q,delta=True,auto=True)['skipped'])
        self.assertEqual(self.run_cmd('status')['records'],1)
        self.assertEqual(m.quick_save(self.root,dict(q,checkpoint='第11件'),delta=True,auto=True)['number'],2)

    def test_sensitive_prose(self):
        for value in ('密码是 DEMO_ONLY','令牌改为“DEMO_ONLY”','password is DEMO_ONLY','密钥为 "DEMO_ONLY"'):
            self.assertRaises(m.Stop,self.save,notes=value)
        self.assertFalse(list(self.root.iterdir()))
        self.save(notes='密码已脱敏，核对密码是否有效')

    def test_new_scope_needs_proof(self):
        proof=dict(who='客户',when='2026-01-01',scope='前两批',result='通过',evidence='两批均已签字')
        self.save(status='待验收',waiting='客户',criteria='前两批')
        for evidence in ('未通过','用户未通过验收','未确认','部分通过','没有通过'):
            self.assertRaises(m.Stop,self.save,status='已完成',acceptance=dict(proof,evidence=evidence))
        self.save(status='已完成',acceptance=proof)
        self.assertRaises(m.Stop,self.save,status='已完成',done='新增第三批')
        self.assertRaises(m.Stop,self.save,status='已完成',checkpoint='新批次第六件')
        more=[phase('C',state='已核验',evidence='已核十件')]
        self.assertRaises(m.Stop,self.save,more,status='已完成')
        self.save(more,status='已完成',acceptance=dict(proof,scope='全部三批',evidence='客户确认新增十件'))

    def test_conflicting_upstream(self):
        rules=[dict(scope=s,key='单位',value=v,source='用户',reason='要求')
               for s,v in [('project','毫米'),('task','厘米')]]
        a=self.save(rules=rules)
        self.assertRaises(m.Stop,self.save,task='B',depends={'T1':a['id']},status='已完成')
        b=self.save(task='B',depends={'T1':a['id']},status='受阻')
        self.assertTrue(self.run_cmd('resume')['issues'])
        self.assertRaises(m.Stop,self.save,task='C',depends={'B':b['id']})
        d=self.save(task='D',status='待验收',waiting='客户',criteria='数量')
        self.assertRaises(m.Stop,self.save,task='E',depends={'D':d['id']})

    def test_rule_conflict_propagates_multiple_hops(self):
        a=self.save(rules=[dict(scope='task',key='单位',value='厘米',source='用户',reason='要求')])
        b=self.save(task='B',depends={'T1':a['id']})
        self.save(task='C',depends={'B':b['id']})
        self.save(task='D',rules=[dict(scope='project',key='单位',value='毫米',source='用户',reason='要求')])
        self.assertIn('C',self.run_cmd('status','--task','C')['review_required'])
        self.assertRaises(m.Stop,self.save,task='C',status='已完成')

    def test_explicit_focus_is_an_event(self):
        self.save()
        self.save(task='B')
        out=m.quick_save(self.root,self.req(focus=True),auto=True)
        self.assertFalse(out.get('skipped'))
        self.assertEqual(self.run_cmd('status')['focus'],'T1')
        self.assertTrue(m.quick_save(self.root,self.req(focus=True),auto=True)['skipped'])

    def test_empty_selector_no_side_effects(self):
        self.save()
        for task in ('',' ','	'):
            for args in [('resume',),('card','--write'),('timeline',),('snapshot','--write')]:
                self.assertRaises(m.Stop,self.run_cmd,*args,'--task',task)
        self.assertFalse((self.root/m.INDEX/'读取进度').exists())

    def test_version_snapshot(self):
        for v,u in [('V2','毛重'),('V3','净重')]:
            self.save(version=v,title='清单'+v,checkpoint=v+'断点',
                      rules=[dict(scope='version',until=v,key='单位',value=u,source='用户',reason='要求')])
        for flags in [(),('--minimal',),('--query','清单V2')]:
            out=self.run_cmd('resume','--for-version','V2',*flags)
            self.assertEqual((out['version'],out['current']['checkpoint'],out['rules'][0][2]),('V2','V2断点','毛重'))
            self.assertNotIn('next',out['current'])
            self.assertEqual(out['as_of'],'H000001')
            self.assertRaises(m.Stop,self.save,base=out['base'])
        self.assertIsNone(self.run_cmd('resume','--for-version','V1')['current'])
        self.assertRaises(m.Stop,self.run_cmd,'snapshot','--for-version','V2','--write')

    def test_unknown_old_field_readonly(self):
        with patch.object(m.wf.stages,'check_schema',return_value=None),patch.object(m,'SKILL','1.9.0'):
            self.save(details={'stages_v2':'旧版用户说明'})
        for action in ('resume','status','timeline','check'):
            self.assertTrue(self.run_cmd(action)['issues'])
        self.assertNotIn('next',self.run_cmd('resume')['current'])
        self.assertRaises(m.Stop,self.save)
        self.assertRaises(m.Stop,self.run_cmd,'card','--write')
        self.assertEqual(self.run_cmd('search','--query','旧版用户说明')['total'],1)

    def test_backup_restore_and_fork(self):
        import recovery
        self.save()
        backup=self.root.parent/'备份'
        target=self.root.parent/'副本'
        recovery.copy_index(self.root,backup)
        recovery.copy_index(backup,target)
        self.assertRaises(m.Stop,recovery.copy_index,self.root,backup)
        self.assertRaises(m.Stop,recovery.copy_index,self.root,self.root/'内嵌')
        self.assertEqual(recovery.compare(self.root,target)['history'],'相同')
        self.save(checkpoint='左侧')
        self.assertEqual(recovery.compare(self.root,target)['history'],'左侧较新')
        m.quick_save(target,self.req(base=m.scan(target)['base'],checkpoint='右侧'))
        diff=recovery.compare(self.root,target)
        self.assertEqual((diff['history'],diff['common']),('分叉',1))
        next((target/m.PROOF).glob('*.json')).write_bytes(b'{}')
        with self.assertRaises((m.Stop,KeyError)):
            recovery.copy_index(target,self.root.parent/'不完整')
        self.assertEqual(len(m.scan(backup)['records']),1)

    def test_consistent_accept_allows_zero_failure_phrases_and_concrete_blocks_placeholders(self):
        import stages
        for evidence in ('pytest: 42 passed, 0 failed', '0 条失败，全部通过', '0个失败', '零失败',
                         '无失败，全部通过', '未发现不合格项', '0 failed'):
            a=dict(result='通过', evidence=evidence)
            self.assertTrue(m.wf.consistent_accept(a), evidence)
        # real failures / contradictions still rejected (including multi-digit counts ending in 0)
        for evidence in ('pytest: 1 failed', 'pytest: 42 passed, 10 failed', '100 failed',
                         '20 条失败', '两条失败', '有失败项', '未通过，存在失败', '部分通过'):
            a=dict(result='通过', evidence=evidence)
            self.assertFalse(m.wf.consistent_accept(a), evidence)
        # concrete() rejects empty proof_key, MISSING variants, and punctuation-only placeholders
        for bad in ('...', '---', '???', '继续优化.', '同上.', '待补充.',
                    '通过.', '待定.', '已完成。', '未核验！', '已核验。', '待确认!', '无。'):
            self.assertFalse(stages.concrete(bad), bad)
        for good in ('抽查 20 行与物流回执一致', '已核对十项', '已确认', '已核对', '已处理', '已解决', '无问题'):
            self.assertTrue(stages.concrete(good), good)

    def test_awaiting_user_extended_phrases(self):
        for text in ('等待用户确认', '- 等下一步指示：选方向', '1. 待下一步指示', '2) 请用户决定方案',
                     '请用户选择 A 或 B', 'waiting for user input', 'Awaiting User decision',
                     '• 等用户审批'):
            self.assertTrue(m.wf.awaiting_user(text), text)
        for text in ('核对第2批样本', '继续推进', '等待第 2 批回执'):
            self.assertFalse(m.wf.awaiting_user(text), text)

    def test_write_time_nul_in_details_rejected(self):
        with self.assertRaises(m.Stop):
            self.save(details={'自定义':'含\x00空字符'})
        self.assertEqual(m.scan(self.root)['records'],[])

    def test_more_sensitive_examples(self):
        for text in ('访问凭据为 DEMO_ONLY','密码如下：DEMO_ONLY','https://demo:fake@example.invalid'):
            self.assertRaises(m.Stop,self.save,notes=text)

if __name__=='__main__':
    unittest.main()
