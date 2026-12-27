"""Fault injection with synthetic data in new temporary projects only."""
import io
import os
import shutil
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m
import guard as g
import stress
import test_guard



# memory.database_temp() extends Windows long paths (extended prefix) and falls back to
# SQLite's win32-longpath VFS. SQLite's Unix VFS caps database paths at 512 bytes
# (#define MAX_PATHNAME), so a >512-byte TEMP cannot hold a database on POSIX.
windows_long_path = unittest.skipUnless(
    os.name == 'nt',
    'Windows extended-path TEMP coverage (SQLite Unix VFS limits paths to 512 bytes)')


def synth_workspace_rows(project,count):
    """Synthetic segmented rows that all carry details.v3_workspace."""
    chain='0'*64
    previous=None
    for i in range(1,count+1):
        rid=m.uuid.uuid4().hex
        p=stress.request('0'*64,i,'T'+str((i%3)+1))
        p.pop('inputs'); p.pop('outputs')
        p.update(change='历史批次-%06d'%i, rules=[], artifacts=[],
                 details={'awm13':dict(inputs={},outputs={},level='标准'),
                          'v3_workspace':{'v':2,'tag':'nogit','kind':'nogit'}})
        d=dict(project=project,format=3,skill='3.4.0',id=rid,n=i,prev=previous,chain=chain,
               legacy=m.sha(m.encode([])),time='2026-01-01T00:00:00+00:00',files={},data=p)
        raw=m.render(d)
        rel=m.HISTORY+'/H%06d_20260101-000000_%s_记录.md'%(i,rid)
        h=m.sha(raw)
        d.update(path=rel,hash=h)
        yield [rel,raw.decode(),m.encode(m.receipt(d)).decode()]
        chain=m.sha(m.encode([chain,rid,h]))
        previous=rid

class ResilienceTests(unittest.TestCase):
    setUp=test_guard.GuardTests.setUp
    cmd=test_guard.GuardTests.cmd
    start=test_guard.GuardTests.start
    write=test_guard.GuardTests.write
    req=test_guard.GuardTests.req

    def loose(self):
        return m.quick_save(self.root,stress.request(m.scan(self.root)['base'],1))

    def fault(self,match):
        publish=m.publish_new
        def inject(src,dst):
            if match(dst):
                self.assertFalse(dst.exists())
                self.assertTrue(src.is_file())
                src.write_bytes(src.read_bytes()[:7])
                raise OSError('power')
            publish(src,dst)
        return patch.object(m,'publish_new',inject)

    def test_new_project_retry(self):
        for supplied in (True,False):
            self.root=self.home/str(supplied)
            self.root.mkdir()
            q=stress.request(m.scan(self.root)['base'],1)
            if not supplied:
                del q['base'],q['request']
            with self.fault(lambda p:p.name.startswith('H')),self.assertRaises(OSError):
                m.quick_save(self.root,q)
            self.assertFalse(m.scan(self.root)['records'])
            with self.assertRaises(m.Stop):
                m.quick_save(self.root,dict(q,change='非原请求'))
            self.assertEqual(m.quick_save(self.root,q)['number'],1)
            self.assertEqual(len(m.scan(self.root)['records']),1)

    def test_auto_request_error(self):
        q=stress.request(m.scan(self.root)['base'],1)
        del q['request']
        with patch.object(sys,'stdin',io.TextIOWrapper(io.BytesIO(m.encode(q)))),patch.object(m,'report',side_effect=OSError),self.assertRaises(OSError) as caught:
            m.main(['quick-save','--project',str(self.root),'--req-json','-'])
        q['request']=caught.exception.request_id
        self.assertEqual(m.quick_save(self.root,q)['number'],1)

    def test_limit(self):
        (m.make(self.root,m.HISTORY)/('H'+'9'*30+'_旧档.md')).write_bytes(b'old')
        s=m.scan(self.root)
        q=dict(stress.request(s['base'],1),review=s['legacy_digest'])
        before=set(self.root.rglob('*'))
        for write in (False,True):
            self.assertRaises(m.Stop,m.quick_save,self.root,q,write=write)
        self.assertEqual(before,set(self.root.rglob('*')))
        self.assertEqual(s,m.scan(self.root))

    def test_init_finish(self):
        unlink=Path.unlink
        def stop(path,*a,**kw):
            if path==self.root/m.archive.INIT:
                raise OSError('crash')
            return unlink(path,*a,**kw)
        with patch.object(sys,'argv',['archive.py','init','--project',str(self.root)]):
            with patch.object(Path,'unlink',stop),self.assertRaises(OSError):
                m.archive.main()
            self.assertEqual(m.scan(self.root)['project'],m.archive.main()['project'])
            self.assertRaises(m.Stop,m.archive.main)

    def test_bootstrap_faults(self):
        for i,name in enumerate(('initializing.json','commit.json','protecting.json','local-auth.key',
                                 'activation.auth','snapshot.auth','day-'+g.today()+'.auth','protected.json')):
            with self.subTest(name=name):
                self.root=self.home/('p'+str(i))
                self.root.mkdir()
                self.v=self.home/('v'+str(i))
                with self.fault(lambda p:p.name==name),self.assertRaises(OSError):
                    self.cmd('protect')
                self.cmd('protect')
                self.assertTrue(self.cmd('health')['backup_verified'])

    def interrupt_cleanup(self):
        self.loose()
        unlink=Path.unlink
        def fail(path,*args,**kw):
            if path==m.native(self.root/g.START):
                raise OSError('power')
            return unlink(path,*args,**kw)
        with patch.object(Path,'unlink',fail),self.assertRaises(OSError):
            self.cmd('protect')
        self.assertTrue(m.exists(self.root/g.MARK))
        self.assertTrue(m.exists(self.root/g.START))

    def test_retry_after_protected_save(self):
        self.interrupt_cleanup()
        q=self.req()
        self.assertEqual(self.write(q)['number'],2)
        before=self.cmd('resume')
        serial=before['protection']['serial']
        self.assertGreater(serial,1)
        result=self.cmd('protect')
        self.assertEqual(result['protection']['serial'],serial)
        self.assertEqual(result['base'],before['base'])
        self.assertFalse((self.root/g.START).exists())
        self.assertEqual(self.cmd('health')['records'],2)
        self.assertRaises(m.Stop,self.cmd,'protect')

    def test_retry_checks_activation_and_preserves_pending(self):
        self.interrupt_cleanup()
        q=self.req()
        intent=self.start(q)['pending']
        path=self.root/g.START
        raw=path.read_bytes()
        for field in ('token','location','key','pin','format'):
            with self.subTest(field=field):
                path.write_bytes(m.encode(dict(m.load(raw),**{field:'invalid'})))
                self.assertRaises(m.Stop,self.cmd,'protect')
                self.assertTrue(path.exists())
        path.write_bytes(raw)
        self.assertEqual(self.cmd('protect')['protection']['pending'],intent)

    def test_protect_rejects_for_version(self):
        self.assertRaises(m.Stop,self.cmd,'protect','--for-version','v1')
        self.assertFalse(self.v.exists())

    def deep_parent(self,unit='路径🚀',min_bytes=0):
        base=self.home/'long-test'
        base.mkdir()
        self.addCleanup(shutil.rmtree,m.native(base,force=True))
        parent=base
        while len(str(parent))<330 or len(str(parent).encode())<min_bytes:
            parent=parent/(unit*14)
            m.native(parent).mkdir()
        return parent

    def test_long_protected_project(self):
        parent=self.deep_parent()
        self.root=parent/'工作'
        self.v=parent/'私有库'
        m.native(self.root).mkdir()
        self.interrupt_cleanup()
        q=self.req()
        q['inputs']=['依据.txt']
        m.native(self.root/'依据.txt').write_bytes(b'proof')
        self.start(q)
        self.assertEqual(self.write(q)['number'],2)
        self.cmd('protect')
        self.assertTrue(self.cmd('health')['backup_verified'])
        self.assertEqual(self.cmd('status')['folder'],str(self.root))
        self.assertEqual(g.Vault(self.root,self.v).doc['root'],str(self.root))
        dest=parent/'恢复'
        self.assertEqual(self.cmd('recover','--destination',str(dest))['location'],str(dest))
        self.assertEqual(m.scan(dest)['chain'],m.scan(self.root)['chain'])
        self.assertRaises(m.Stop,m.safe,self.root,'../越界')
        self.assertRaises(m.Stop,m.safe,self.root,'子目录/CON.txt')
        if os.name=='nt':
            self.assertRaises(m.Stop,m.root_for,str(m.native(self.root)))

    def test_long_segments_and_cache(self):
        parent=self.deep_parent()
        self.loose()
        packed=parent/'分段'
        m.archive.convert(self.root,packed)
        cache=parent/'缓存'
        def query(action):
            return m.main([action,'--project',str(packed),'--cache-dir',str(cache)])
        self.assertEqual(query('cache-build')['records'],1)
        self.assertTrue(m.accelerator.checkpoint(packed,cache)['_hit'])
        self.assertEqual(query('resume')['records'],1)
        m.quick_save(packed,stress.request(m.scan(packed)['base'],2))
        self.assertEqual(query('resume')['records'],2)
        dest=parent/'导出'
        m.archive.convert(packed,dest,False)
        self.assertEqual(m.scan(dest)['chain'],m.scan(packed)['chain'])
        import recovery
        recovery.copy_index(dest,parent/'备份')
        self.assertEqual(m.scan(parent/'备份')['chain'],m.scan(packed)['chain'])

    def test_long_release_restore(self):
        import release
        parent=self.deep_parent()
        dest=parent/'安装副本'
        archive=parent/'发布.zip'
        args=[sys.executable,'-B','-X','utf8',str(release.ROOT/'scripts/release.py')]
        for op,opts in [('pack',[]),('restore',None)]:
            if opts is None:
                opts=['--destination',str(dest),'--sha256',release.digest(release.regular(archive))]
            result=subprocess.run(args+[op,'--archive',str(archive)]+opts,capture_output=True,timeout=45)
            self.assertEqual(result.returncode,0,result.stdout.decode())
        row=release.inventory([str(dest/release.NAME)],m.SKILL)['installs'][0]
        self.assertTrue(row['match'])
        self.assertEqual(row['directory'],str(dest/release.NAME))

    @windows_long_path
    def test_long_database_temp(self):
        self.check_database_temp(self.deep_parent())

    @windows_long_path
    def test_database_temp_long_utf8(self):
        # A long ASCII sandbox prefix can keep the original fixture within
        # SQLite's default VFS budget. Force the byte length independently.
        self.check_database_temp(self.deep_parent(min_bytes=1100))

    @windows_long_path
    def test_database_temp_already_extended(self):
        parent=self.deep_parent(min_bytes=1100)
        self.check_database_temp(m.native(parent,force=True))

    def test_database_temp_long_ascii(self):
        self.check_database_temp(self.deep_parent('abc'))

    @windows_long_path
    def test_database_temp_long_chinese(self):
        self.check_database_temp(self.deep_parent('纯中文'))

    @windows_long_path
    def test_database_temp_chinese_utf8(self):
        self.check_database_temp(self.deep_parent('纯中文',1100))

    @windows_long_path
    def test_database_temp_ascii_utf8(self):
        self.check_database_temp(self.deep_parent('abc',1100))

    def test_database_temp_short_emoji(self):
        parent=self.home/'路径🚀'
        parent.mkdir()
        self.check_database_temp(parent)
        # A sandbox TEMP can already trigger database_temp's prefix heuristic.
        # Exercise a plain filename explicitly as well.
        self.check_readonly_database(parent/'short.db')

    def check_readonly_database(self,path):
        import contextlib
        import sqlite3
        with contextlib.closing(m.database_connection(path)) as db:
            db.execute('CREATE TABLE sample(n)')
            db.execute('INSERT INTO sample VALUES(1)')
            db.commit()
        with contextlib.closing(m.database_connection(path,readonly=True)) as db:
            self.assertEqual(db.execute('SELECT n FROM sample').fetchone(),(1,))
            with self.assertRaises(sqlite3.OperationalError):
                db.execute('DELETE FROM sample')

    def check_database_temp(self,parent):
        import tempfile
        with patch.object(tempfile,'tempdir',str(parent)):
            self.cmd('protect')
            self.write(self.req())
            self.assertEqual(self.cmd('resume')['records'],1)
            s=m.scan(self.root)
            self.assertEqual(m.archive.position(self.root,s['packed'],'A'),('A',0))
            self.assertTrue(m.archive.refresh(self.root,s))
            self.assertTrue(m.archive.peek(self.root,'A')['indexed'])
            with m.database_temp() as tmp:
                self.check_readonly_database(Path(tmp)/'read #%.db')
            self.assertEqual(m.archive.position(self.root,s['packed'],'A'),('A',0))
            self.assertEqual(self.cmd('cache-build','--cache-dir',str(self.home/'cache'))['records'],1)
            self.assertTrue(m.accelerator.checkpoint(self.root,self.home/'cache')['_hit'])
        self.assertEqual(list(m.children(m.logical(parent))),[])

    def test_protected_batch_reads(self):
        self.loose()
        self.cmd('protect')
        q=dict(read=[dict(action='resume'),dict(action='pending')])
        with patch.object(m,'scan_loose',wraps=m.scan_loose) as scan:
            result=self.cmd('batch','--file','-',p=q)
            self.assertEqual(scan.call_count,2)
        self.assertEqual(result['items'][0]['base'],self.cmd('resume')['base'])
        q['read'][0]['section']='files'
        self.assertRaises(m.Stop,self.cmd,'batch','--file','-',p=q)

    def test_unknown_bootstrap(self):
        with self.fault(lambda p:p.name=='activation.auth'),self.assertRaises(OSError):
            self.cmd('protect')
        (self.v/'other').write_bytes(b'unrelated')
        self.assertRaises(m.Stop,self.cmd,'protect')

    def test_append_faults(self):
        self.loose()
        self.cmd('protect')
        for folder in (m.HISTORY,m.PROOF,'objects','events'):
            with self.subTest(folder=folder):
                q=self.req()
                self.start(q)
                parent=(self.root if folder.startswith(m.INDEX) else self.v)/folder
                n=len(m.scan(self.root)['records'])
                with self.fault(lambda p:p.parent==parent),self.assertRaises(OSError):
                    self.write(q)
                result=self.cmd('reconcile')
                self.assertEqual(result['committed'],folder!=m.HISTORY)
                self.assertEqual(self.write(q)['number'],n+1)
                self.assertEqual(self.cmd('health')['records'],n+1)

    def test_truncated_uncommitted(self):
        self.loose()
        self.cmd('protect')
        for folder in (self.root/m.PROOF,self.v/'objects'):
            q=self.req()
            create=m.create
            def fail(root,name,data):
                if (root/name).parent==folder:
                    create(root,name,data[:7])
                    raise OSError('old partial')
                return create(root,name,data)
            with patch.object(m,'create',fail),self.assertRaises(OSError):
                self.write(q)
            self.assertTrue(self.cmd('reconcile')['rebuilt'])
            self.assertTrue(self.cmd('health')['backup_verified'])

    def test_transition(self):
        self.cmd('protect')
        for phase in ('before','after'):
            q=self.req()
            original=g.atomic
            def stop(folder,name,data):
                if name==g.CURRENT:
                    if phase=='after':
                        original(folder,name,data)
                    raise OSError('interrupt')
                original(folder,name,data)
            with patch.object(g,'atomic',stop),self.assertRaises(OSError):
                self.start(q)
            self.assertRaises(m.Stop,self.cmd,'resume')
            self.assertEqual(self.cmd('reconcile')['pending']['request'],q['request'])
            self.assertFalse(self.start(q)['execute'])
            self.write(q)

    def test_vault_rollback(self):
        self.cmd('protect')
        q=self.req()
        current=self.v/g.CURRENT
        old=current.read_bytes()
        self.start(q)
        current.write_bytes(old)
        for action in ('resume','health','reconcile'):
            self.assertRaises(m.Stop,self.cmd,action)
        self.assertRaises(m.Stop,self.write,q)

    def test_legacy_anchor(self):
        self.cmd('protect')
        v=g.Vault(self.root,self.v)
        marker=self.root/g.MARK
        v.doc.pop('anchored')
        (self.v/g.CURRENT).write_bytes(v.seal(g.CURRENT,v.doc))
        raw=m.encode(dict(format=1,token=v.doc['token']))
        marker.write_bytes(raw)
        self.assertFalse(self.cmd('resume')['protection']['anchored'])
        self.assertEqual(marker.read_bytes(),raw)
        self.start(self.req())
        self.assertTrue(self.cmd('resume')['protection']['anchored'])
        marker.write_bytes(raw)
        self.assertRaises(m.Stop,self.cmd,'resume')

    def test_begin_during_auto(self):
        self.cmd('protect')
        self.write(self.req())
        q=self.req()
        original=m.quick_save
        def interleave(*args,**kw):
            self.start(q)
            return original(*args,**kw)
        with patch.object(m,'quick_save',interleave),self.assertRaises(m.Stop):
            self.cmd('quick-save','--auto','--req-json','-',p=q)
        self.assertEqual(self.cmd('operations')['total'],0)
        self.assertEqual(self.cmd('resume')['protection']['pending']['request'],q['request'])

    def test_legacy_event(self):
        (m.make(self.root,m.HISTORY)/'H000001_old.md').write_bytes(b'archive')
        s=m.scan(self.root)
        m.quick_save(self.root,dict(stress.request(s['base'],1),review=s['legacy_digest']))
        self.cmd('protect')
        q=self.req()
        self.start(q)
        self.assertEqual(self.write(q)['number'],3)
        self.assertTrue(self.cmd('health')['backup_verified'])

    def test_directory_roles(self):
        self.cmd('protect')
        other=self.home/'other'
        other.mkdir()
        self.assertRaises(m.Stop,m.accelerator.trust,other,self.v,True)
        self.assertRaises(m.Stop,m.accelerator.trust,other,Path(m.__file__).parent/'private',True)

    def test_permission_check(self):
        folder=self.home/'wide'
        folder.mkdir()
        if os.name=='nt':
            subprocess.run(['icacls',str(folder),'/grant','*S-1-1-0:(OI)(CI)F'],check=True,capture_output=True)
        else:
            folder.chmod(0o755)
        self.assertRaises(m.Stop,m.accelerator.trust,self.root,folder,True)
        self.v=folder
        self.assertRaises(m.Stop,self.cmd,'protect')
        self.assertFalse((folder/m.accelerator.KEYFILE).exists())

    def test_private_key(self):
        self.cmd('protect')
        key=self.v/m.accelerator.KEYFILE
        m.accelerator.private_check(key)
        if os.name=='nt':
            import private_windows as win
            descriptor=win.descriptor
            unsafe=descriptor(key)+'(A;;FR;;;WD)'
            with patch.object(win,'descriptor',lambda p:unsafe if p==key else descriptor(p)):
                self.assertRaises(m.Stop,self.cmd,'resume')
            return
        else:
            key.chmod(0o644)
        self.assertRaises(m.Stop,self.cmd,'resume')

    def test_unsafe_links(self):
        src=self.root/'source'
        src.write_bytes(b'x')
        from types import SimpleNamespace
        import stat
        dst=self.root/'linked'
        target=self.home/'empty'
        target.mkdir()
        try:
            os.link(src,self.root/'hard')
        except PermissionError:
            # Restricted hosts forbid creating links. Exercise the same stat checks.
            with patch.object(Path,'lstat',return_value=SimpleNamespace(st_mode=stat.S_IFREG,st_nlink=2)):
                self.assertRaises(m.Stop,m.rawfile,src)
        else:
            self.assertRaises(m.Stop,m.rawfile,src)
        try:
            if os.name=='nt':
                import _winapi
                _winapi.CreateJunction(str(target),str(dst))
            else:
                dst.symlink_to(target,target_is_directory=True)
        except (PermissionError,AttributeError):
            for mode,attr in ((stat.S_IFDIR,1024),(stat.S_IFLNK,0)):
                with patch.object(Path,'lstat',return_value=SimpleNamespace(st_mode=mode,st_file_attributes=attr)):
                    self.assertRaises(m.Stop,m.safe,self.root,'linked')
        else:
            self.assertRaises(m.Stop,m.safe,self.root,'linked')

    def test_parallel_commands(self):
        def run(action,*args,p=None):
            cmd=[sys.executable,'-B','-X','utf8',str(m.__file__),action,'--project',str(self.root),'--vault',str(self.v),*args]
            return subprocess.run(cmd,input=m.encode(p),capture_output=True,timeout=45)
        def pair(*args,**kw):
            with ThreadPoolExecutor(2) as pool:
                futures=[pool.submit(run,*args,**kw) for _ in range(2)]
                return [x.result() for x in futures]
        self.assertEqual(sorted(x.returncode for x in pair('protect')),[0,2])
        self.assertEqual([x.returncode for x in pair('cache-build','--cache-dir',str(self.home/'private'))],[0,0])
        q=self.req()
        p=dict(task=q['task'],base=q['base'],request=q['request'],intent='核对文件')
        results=pair('begin','--file','-',p=p)
        self.assertEqual(sorted(m.load(x.stdout)['reused'] for x in results),[False,True])
        self.write(q)
        self.assertEqual(self.cmd('operations')['total'],1)

    def test_privacy(self):
        for text in ('secret_key = DEMO_ONLY','client_secret: DEMO_ONLY','private-key DEMO_ONLY',
                     '付款凭证为 DEMO_ONLY','登录凭证是 DEMO_ONLY','访问凭证 DEMO_ONLY','联系电话 138-0013-8000',
                     '账号为 abc123','客户名称是张三','账号：abc123已脱敏'):
            self.assertTrue(m.wf.sensitive(dict(change=text)),text)
            self.assertRaises(m.Stop,m.quick_save,self.root,dict(stress.request(m.scan(self.root)['base'],1),change=text))
        for text in ('本步骤花费 2 小时','花费10分钟','密码为空时请重置','密码为必填','账号：已脱敏'):
            self.assertFalse(m.wf.sensitive(dict(change=text)),text)

    def test_evidence(self):
        q=stress.request(m.scan(self.root)['base'],1)
        for key in ('change','done','remaining'):
            self.assertRaises(m.Stop,m.quick_save,self.root,dict(q,**{key:'同上'}))
        self.assertRaises(m.Stop,m.quick_save,self.root,dict(q,status='已完成',verify='通过'))
        self.assertFalse(m.wf.stages.affirmative('还没做好，不能验收'))
        m.quick_save(self.root,dict(q,status='待验收',waiting='客户',criteria='核对数量'))
        q=stress.request(m.scan(self.root)['base'],2)
        for result,text in [('通过','委托方拒绝通过，要求返工'),('用户取消验收','委托方拒绝取消验收，仍要求正式验收'),('通过','客户已确认通过')]:
            a=dict(who='客户',when='2026-01-01',scope='清单',result=result,evidence=text)
            payload=dict(q,status='已完成',acceptance=a)
            if text.startswith('客户'):
                self.assertEqual(m.quick_save(self.root,payload)['status'],'已完成')
            else:
                self.assertRaises(m.Stop,m.quick_save,self.root,payload)

    def test_summary_and_scans(self):
        m.quick_save(self.root,dict(stress.request(m.scan(self.root)['base'],1),notes='另行核实',rechecked='已核对来源'))
        self.cmd('protect')
        for action in ('resume','brief','digest'):
            with patch.object(m,'scan_loose',wraps=m.scan_loose) as scan:
                self.assertTrue(self.cmd(action)['read_more'])
                self.assertLessEqual(scan.call_count,2)

    def test_minimal_truncation_counts(self):
        self.loose()
        for i in range(4):
            (self.root/m.INDEX/('unknown%d.bin'%i)).write_bytes(b'x')
        view=m.main(['resume','--minimal','--project',str(self.root)])
        self.assertEqual(view['truncated_counts']['warnings'],4)
        self.assertTrue(view['read_more'])

    def test_version_candidate_notice(self):
        q=stress.request(m.scan(self.root)['base'],1)
        q['rules']=[dict(scope='version',key='单位',value='米',until='V1',source='客户',reason='核对')]
        m.quick_save(self.root,q)
        minimal=m.main(['resume','--minimal','--project',str(self.root)])
        self.assertEqual(minimal['version_candidates'],1)
        self.assertNotIn('next',minimal['current'])
        for action in ('brief','digest','resume'):
            x=m.main([action,'--project',str(self.root)])
            self.assertEqual(x['version_candidates'],1)
            self.assertTrue(x['read_more'])

    def test_orphan_scratch(self):
        self.loose()
        s=m.scan(self.root)
        for folder in (m.HISTORY,m.PROOF):
            (self.root/folder/('.awm-'+'a'*32+'.lock')).write_bytes(b'partial')
        self.assertEqual(s,m.scan(self.root))

    def test_committed_object_is_never_rebuilt(self):
        self.loose()
        self.cmd('protect')
        blob=next((self.v/'objects').iterdir())
        q=self.req()
        with patch.object(g.Vault,'commit',side_effect=OSError),self.assertRaises(OSError):
            self.write(q)
        blob.write_bytes(blob.read_bytes()[:5])
        self.assertRaises(m.Stop,self.cmd,'reconcile')
        self.assertEqual(blob.stat().st_size,5)

    def test_bytecode_diagnostic(self):
        import release
        clone=self.home/'clone'
        shutil.copytree(release.ROOT,clone)
        cache=clone/'scripts/__pycache__'
        cache.mkdir()
        (cache/'memory.cpython-312.pyc').write_bytes(b'cache')
        with self.assertRaisesRegex(release.BytecodeCacheError,'python -B'):
            release.exact_tree(clone,release.WHITELIST)
        row=release.inventory([str(clone)],m.SKILL)['installs'][0]
        self.assertFalse(row['match'])
        self.assertIn('移出',row['integrity'])
        (cache/'other.py').write_bytes(b'')
        with self.assertRaisesRegex(ValueError,'other.py'):
            release.exact_tree(clone,release.WHITELIST)

    def test_release_extras(self):
        import release
        clone=self.home/'clone'
        shutil.copytree(release.ROOT,clone)
        (clone/'scripts/json.py').write_text("raise RuntimeError('shadow')",encoding='utf8')
        result=subprocess.run([sys.executable,'-B','-X','utf8',str(clone/'scripts/release.py'),'verify'],capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('未登记',result.stdout.decode())
        self.assertFalse(release.inventory([str(clone)],m.SKILL)['installs'][0]['match'])

    def test_audit_nonfinite_rejected_before_write(self):
        for raw in ('1e999','-1e999','Infinity','NaN'):
            self.assertRaises(m.Stop,m.load,raw)
        self.assertEqual(m.load('1.25e2'),125)
        q=stress.request(m.scan(self.root)['base'],1)
        for value in (float('nan'),float('inf'),float('-inf')):
            self.assertRaises(m.Stop,m.quick_save,self.root,dict(q,details={'value':value}))
        self.assertEqual(list(self.root.iterdir()),[])

    def test_audit_receipt_types(self):
        self.loose()
        d=m.scan(self.root)['records'][0]
        path=self.root/m.PROOF/(d['id']+'.json')
        row=m.archive.frame(d)
        for value in (True,1.0):
            bad=m.encode(dict(m.receipt(d),n=value))
            path.write_bytes(bad)
            self.assertRaises(m.Stop,m.scan,self.root)
            self.assertRaises(m.Stop,m.archive.decode,row[:2]+[bad.decode()])
            self.assertEqual(m.wf.diagnose(self.root)['integrity'],'broken')

    def test_audit_unfinished_pin(self):
        for i in (1,2):
            q=stress.request(m.scan(self.root)['base'],i)
            with patch.object(m.archive,'pin',side_effect=OSError('interrupted')):
                self.assertRaises(OSError,m.quick_save,self.root,q)
            head=m.scan(self.root)['head']
            m.quick_save(self.root,q,write=False)
            tip=self.root/m.archive.TIP
            self.assertTrue(not tip.exists() or m.load(tip.read_bytes())['id']!=head)
            self.assertEqual(m.quick_save(self.root,q)['id'],head)
            self.assertEqual(m.load(tip.read_bytes())['id'],head)
            self.assertEqual(len(m.scan(self.root)['records']),i)
            if i==1:
                original=q
        m.quick_save(self.root,original)
        self.assertEqual(m.load(tip.read_bytes())['id'],head)
        d=m.scan(self.root)['records'][-1]
        (self.root/d['path']).unlink()
        (self.root/m.PROOF/(d['id']+'.json')).unlink()
        self.assertRaises(m.Stop,m.scan,self.root)

    def test_audit_interrupted_segment_seal(self):
        a=m.archive
        a.initialize(self.root,m.uuid.uuid4().hex,[])
        q=stress.request(m.scan(self.root)['base'],1)
        real=a.atomic
        def stop(root,path,raw):
            real(root,path,raw)
            if path==m.META:
                raise OSError('interrupt')
        with patch.object(a,'atomic',side_effect=stop):
            self.assertRaises(OSError,m.quick_save,self.root,q)
        before=m.scan(self.root)
        self.assertIn('prepared',m.load(a.get(self.root,a.SEAL)))
        self.assertEqual(m.quick_save(self.root,q)['id'],before['head'])
        self.assertEqual(m.load(a.get(self.root,a.SEAL)),dict(current=before['packed']))
        self.assertTrue(a.peek(self.root)['indexed'])
        self.assertEqual(m.scan(self.root)['base'],before['base'])

    def test_audit_business_copy(self):
        path=self.root/'book.bin'
        path.write_bytes(b'LargeFile'*260000)
        q=dict(stress.request(m.scan(self.root)['base'],1),inputs=[path.name])
        m.quick_save(self.root,q)
        a=m.archive
        raw=m.rawfile
        def bounded(p):
            if p.name==path.name:
                raise AssertionError('whole business file read')
            return raw(p)
        with patch.object(m,'rawfile',side_effect=bounded):
            a.convert(self.root,self.home/'good',with_files=True)
        self.assertEqual(m.digest_file(path),m.digest_file(self.home/'good'/path.name))
        for side in ('source','copy'):
            path.write_bytes(b'LargeFile'*260000)
            def change(dest):
                (path if side=='source' else dest/path.name).write_bytes(b'changed')
            with patch.object(m,'protocol_copy',side_effect=change):
                self.assertRaises(m.Stop,a.convert,self.root,self.home/side,True,True)
            self.assertFalse((self.home/side).exists())

    def test_audit_staged_backup_retry(self):
        import recovery
        self.loose()
        dest=self.home/'backup'
        with patch.object(m.archive,'pin',side_effect=OSError('disk full')):
            self.assertRaises(OSError,recovery.copy_index,self.root,dest)
        self.assertFalse(dest.exists())
        result=recovery.copy_index(self.root,dest)
        self.assertEqual(result['location'],str(dest))
        self.assertEqual(m.scan(dest)['receipt_hashes'],m.scan(self.root)['receipt_hashes'])

    def test_audit_backup_changed_receipt(self):
        import recovery
        self.loose()
        dest=self.home/'backup'
        real=m.archive.pin
        def change(folder,d):
            real(folder,d)
            path=self.root/m.PROOF/(d['id']+'.json')
            path.write_bytes(path.read_bytes()+b' ')
        with patch.object(m.archive,'pin',side_effect=change):
            self.assertRaises(m.Stop,recovery.copy_index,self.root,dest)
        self.assertFalse(dest.exists())

    def test_audit_unclassified_copy(self):
        import recovery
        self.loose()
        (self.root/m.INDEX/'unknown.bin').write_bytes(b'data')
        for fn in (recovery.copy_index,m.archive.convert):
            dest=self.home/'copy'
            self.assertRaises(m.Stop,fn,self.root,dest)
            self.assertFalse(dest.exists())

    def test_audit_cache_unavailable(self):
        a=m.archive
        a.initialize(self.root,m.uuid.uuid4().hex,[])
        cache=self.home/'cache'
        def cmd(action,*args):
            return m.main([action,'--project',str(self.root),'--cache-dir',str(cache),*args])
        cmd('cache-build')
        q=stress.request(m.scan(self.root)['base'],1)
        with patch.object(m,'database_temp',side_effect=OSError('unavailable')):
            self.assertRaises(OSError,cmd,'cache-build')
            with patch.object(sys,'stdin',io.TextIOWrapper(io.BytesIO(m.encode(q)))):
                self.assertEqual(cmd('quick-save','--req-json','-')['number'],1)
            self.assertEqual(cmd('resume')['records'],1)
            self.assertEqual(cmd('lookup','--request',q['request'])['verified'],True)
        with patch.object(m,'database_connection',side_effect=m.accelerator.sqlite3.OperationalError('sqlite')):
            self.assertEqual(cmd('resume')['records'],1)
        with patch.object(m.accelerator,'checkpoint',side_effect=m.Stop('integrity')):
            self.assertRaises(m.Stop,cmd,'resume')

    def test_audit_protected_recovery_without_temp_sqlite(self):
        self.cmd('protect')
        self.write(self.req())
        dest=self.home/'restore'
        with patch.object(m,'database_temp',side_effect=OSError('unavailable')):
            self.cmd('recover','--destination',str(dest))
        self.assertEqual(m.scan(dest)['chain'],m.scan(self.root)['chain'])

    def test_audit_search_page_and_fast_path(self):
        a=m.archive
        project=m.uuid.uuid4().hex
        with patch.object(a,'PART',10):
            a.initialize(self.root,project,stress.segmented_rows(project,53))
            args=['--project',str(self.root)]
            cache=['--cache-dir',str(self.home/'cache')]
            m.main(['cache-build',*args,*cache])
            with patch.object(m.accelerator,'points',side_effect=AssertionError('unused')):
                for start in (1,10,50,55):
                    query=['search',*args,'--query','历史批次','--start',str(start),'--limit','5']
                    plain=m.main(query)
                    fast=m.main(query+cache)
                    for field in ('items','next','total'):
                        self.assertEqual(plain[field],fast[field])
                    self.assertEqual(plain['total'],53)
                    self.assertEqual(len(plain['items']),min(5,max(0,54-start)))

    def test_audit_standard_retry_exact_json(self):
        self.loose()
        d=m.scan(self.root)['records'][0]
        payload=dict(d['data'],request='exact',base=m.scan(self.root)['base'],details=dict(d['data']['details'],value=1))
        m.save(self.root,payload)
        self.assertRaises(m.Stop,m.save,self.root,dict(payload,details=dict(payload['details'],value=True)))

    def test_scale_streaming_replica(self):
        import recovery
        a=m.archive
        with patch.object(a,'PART',5):
            project=m.uuid.uuid4().hex
            before=a.initialize(self.root,project,stress.segmented_rows(project,51,3))
            cache=self.home/'private'
            m.accelerator.checkpoint(self.root,cache,build=True)
            for i,location in enumerate((None,cache)):
                dest=self.home/('copy'+str(i))
                scope=m.cache_location.set(location)
                try:
                    with patch.object(a,'scan',side_effect=AssertionError('full history')),patch.object(
                            m.accelerator,'points',side_effect=AssertionError('retained rows')):
                        self.assertEqual(recovery.copy_index(self.root,dest)['records'],51)
                        self.assertEqual(a.validation_summary(dest)['count'],51)
                finally:
                    m.cache_location.reset(scope)
                self.assertEqual(m.scan(dest)['records'],before['records'])
                self.assertTrue(a.peek(dest)['indexed'])

    def test_scale_reject_changed_copy(self):
        import recovery
        a=m.archive
        with patch.object(a,'PART',2):
            project=m.uuid.uuid4().hex
            a.initialize(self.root,project,stress.segmented_rows(project,5))
            for side in ('copy','source'):
                def alter(dest):
                    p=next(((self.root if side=='source' else dest)/a.DIR).glob('*.seg'))
                    p.write_bytes(p.read_bytes()[:-1]+b'!')
                target=self.home/side
                with patch.object(m,'protocol_copy',side_effect=alter):
                    self.assertRaises(m.Stop,recovery.copy_index,self.root,target)
                self.assertFalse(target.exists())

    def test_scale_manifest_validation(self):
        import recovery
        a=m.archive
        project=m.uuid.uuid4().hex
        a.initialize(self.root,project,stress.segmented_rows(project,3))
        doc,key=a.manifest(self.root)
        doc['chain']='0'*64
        a.publish(self.root,doc,key)
        self.assertRaises(m.Stop,a.validation_summary,self.root)
        self.assertRaises(m.Stop,recovery.copy_index,self.root,self.home/'new')
        self.assertFalse((self.home/'new').exists())

    def test_scale_same_day_vault_damage(self):
        a=m.archive
        with patch.object(a,'PART',2):
            project=m.uuid.uuid4().hex
            a.initialize(self.root,project,stress.segmented_rows(project,18))
            self.cmd('protect')
            q=self.req()
            blob=next((self.v/'objects').iterdir())
            raw=blob.read_bytes()
            old=(self.v/g.CURRENT).read_bytes()
            blob.write_bytes(raw[:-1]+b'!')
            self.assertRaises(m.Stop,self.write,q)
            self.assertEqual((self.v/g.CURRENT).read_bytes(),old)
            self.assertEqual(len(m.scan(self.root)['records']),18)
            blob.write_bytes(raw)
            self.assertEqual(self.write(q)['number'],19)

    def test_scale_diagnosis(self):
        a=m.archive
        with patch.object(a,'PART',2):
            project=m.uuid.uuid4().hex
            a.initialize(self.root,project,stress.segmented_rows(project,23))
            with patch.object(a,'scan',side_effect=AssertionError('full list')):
                self.assertEqual(m.wf.diagnose(self.root)['records'],23)
                with patch.object(a,'decode',side_effect=AssertionError('second replay')):
                    self.assertEqual(m.wf.diagnose(self.root,automatic=True)['integrity'],'partial')
                    path=next((self.root/a.DIR).glob('*.seg'))
                    path.write_bytes(path.read_bytes()[:-1]+b'!')
                    self.assertEqual(m.wf.diagnose(self.root,automatic=True)['integrity'],'broken')
                self.assertEqual(m.wf.diagnose(self.root)['integrity'],'broken')

    def test_scale_cache_search(self):
        a=m.archive
        with patch.object(a,'PART',4):
            project=m.uuid.uuid4().hex
            a.initialize(self.root,project,stress.segmented_rows(project,42,3))
            opts=['--project',str(self.root)]
            cache=['--cache-dir',str(self.home/'private')]
            m.main(['cache-build',*opts,*cache])
            for term in ('历史批次','行 核实清单','核实 核实','００００１７','未出现的词'):
                for task in ([],['--task','T0']):
                    query=['search',*opts,*task,'--query',term,'--start','2','--limit','3']
                    plain=m.main(query)
                    with patch.object(a,'decode',wraps=a.decode) as decode:
                        fast=m.main(query+cache)
                        self.assertLessEqual(decode.call_count,5)
                    for k in ('items','total','next','issues','unconfirmed'):
                        self.assertEqual(plain[k],fast[k])

    def test_cache_excludes_v3_workspace_and_readonly_miss_skips_temp_db(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            home=Path(td).resolve()
            sealed=home/'sealed-src'
            sealed.mkdir()
            project=m.uuid.uuid4().hex
            rows=synth_workspace_rows(project,1000)
            m.archive.initialize(sealed, project, rows)
            cache=home/'cache'
            info=m.main(['cache-build','--project',str(sealed),'--cache-dir',str(cache)])
            self.assertEqual((info['records'],info['sealed']),(1000,1000))
            self.assertLess(info['retained'],50,info)
            # Read-only lookup with no cache file: fall back, never build a temp db.
            empty=home/'empty-cache'
            empty.mkdir()
            with patch.object(m,'database_temp',side_effect=AssertionError('temp sqlite created')):
                self.assertRaises(m.accelerator.Unsupported, m.accelerator.checkpoint, sealed, empty)
            self.assertTrue(m.accelerator.checkpoint(sealed,cache)['_hit'])
            self.assertEqual(m.main(['resume','--project',str(sealed),'--cache-dir',str(cache)])['records'],1000)

    def test_fastread_load_index_checks_private_permissions(self):
        import contextlib, io, json, tempfile, uuid
        import apm, fastread
        with tempfile.TemporaryDirectory() as td:
            home=Path(td).resolve()
            root=home/'项目 F'
            root.mkdir()
            project=uuid.uuid4().hex
            m.archive.initialize(root, project, stress.segmented_rows(project, 1))
            cache=home/'cache'
            built=fastread.build(root, cache)
            self.assertEqual(built['records'], 1)
            seen=[]
            original=fastread.ac.private_check
            def spy(path, directory=False):
                seen.append((str(path), directory))
                return original(path, directory)
            with patch.object(fastread.ac, 'private_check', side_effect=spy):
                snap=fastread.Snapshot(root, cache)
                self.assertEqual(snap.n, 1)
            self.assertTrue(any(name.endswith('.cache') for name, _ in seen), seen)
            # When private_check rejects the cache file, Snapshot fails closed and apm falls back.
            def reject_cache(path, directory=False):
                if str(path).endswith('.cache'):
                    raise m.Stop('私有缓存权限异常')
                return original(path, directory)
            with patch.object(fastread.ac, 'private_check', side_effect=reject_cache):
                with self.assertRaises(m.Stop):
                    fastread.Snapshot(root, cache)
                buf=io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc=apm.main(['resume', '--project', str(root), '--cache-dir', str(cache), '--explain'])
                out=json.loads(buf.getvalue())
                self.assertEqual((rc, out['ok'], out['performance']['route']),
                                 (0, True, 'full-fallback'), out)

    def test_fastread_incremental_after_zero_sealed_rebuilds_dense(self):
        import tempfile, uuid
        import fastread
        with tempfile.TemporaryDirectory() as td:
            home=Path(td).resolve()
            root=home/'项目 Z'
            root.mkdir()
            cache=home/'cache'
            with patch.object(m.archive, 'PART', 25):
                project=uuid.uuid4().hex
                m.archive.initialize(root, project, stress.segmented_rows(project, 1))
                first=fastread.build(root, cache)
                self.assertEqual(first['sealed'], 0)
                private, key=fastread.ac.trust(root, cache)
                doc0, _=m.archive.manifest(root)
                ns0=fastread.namespace(root, doc0, key)
                ix0=fastread._load_index(m.safe(private, ns0+'.cache'), key, ns0)
                self.assertEqual(ix0['dense'], {})
                # Append 24 more records to seal one full 25-row segment (>= GROUP).
                for k in range(2, 26):
                    m.quick_save(root, dict(stress.request(m.scan(root)['base'], k),
                                            change='第%02d轮核实清单变化'%k))
                doc1, _=m.archive.manifest(root)
                self.assertEqual(len(doc1['segments']), 1)
                second=fastread.build(root, cache)
                self.assertEqual(second['sealed'], 25)
                self.assertFalse(second.get('updated_prefix', False), second)
                ns1=fastread.namespace(root, doc1, key)
                ix1=fastread._load_index(m.safe(private, ns1+'.cache'), key, ns1)
                self.assertEqual(ix1['dense_count'], 25)
                self.assertTrue(ix1['dense'], 'rebuilt index must populate dense word table')
                snap=fastread.Snapshot(root, cache)
                self.assertEqual(snap.n, 25)

    def test_fastread_incremental_cross_segment_change_parity(self):
        import tempfile, uuid
        import continuity, fastread
        with tempfile.TemporaryDirectory() as td:
            home=Path(td).resolve()
            root=home/'项目 B7'
            root.mkdir()
            cache=home/'cache-inc'
            fresh_cache=home/'cache-full'
            with patch.object(m.archive, 'PART', 25):
                project=uuid.uuid4().hex
                # Build 25 rows across 3 tasks so Segment 0 seals at row 25:
                # T1: ends Seg 0 with "ADJ", then Seg 1 starts with adjacent "ADJ","ADJ","B","C"
                # T2: ends Seg 0 with "LOOP", then Seg 1 has "LOOP","SEP","LOOP","N1","N2"
                # T3: ends Seg 0 with "HOLD", then Seg 1 repeats "HOLD" only
                seg0_plan = ([('T1', 'init1'), ('T1', 'mid1'), ('T1', 'ADJ')] +
                             [('T2', 't2a'), ('T2', 't2b'), ('T2', 'LOOP')] +
                             [('T3', 't3a'), ('T3', 'HOLD')] +
                             [('T1', 'ADJ')] * 17)
                self.assertEqual(len(seg0_plan), 25)
                rows=[]
                prev=None; chain='0'*64; empty_old=m.sha(m.encode([]))
                for idx, (task, ch) in enumerate(seg0_plan, 1):
                    rid=uuid.uuid4().hex
                    data=dict(request='r%04d'%idx, base='0'*64, task=task, title='任务 '+task,
                              goal='核对跨段增量 '+task, status='进行中', change=ch,
                              done='第%d步'%idx, remaining='待续', checkpoint='行%d'%idx,
                              next='核对下一步', verify='已核第%d步'%idx, artifacts=[], rules=[],
                              details={'awm13':{'inputs':{},'outputs':{},'level':'标准'}})
                    doc=dict(project=project, format=3, skill=m.SKILL, id=rid, n=idx, prev=prev,
                             chain=chain, legacy=empty_old, time='2026-01-01T00:00:00+00:00',
                             files={}, data=data)
                    raw=m.render(doc)
                    rel=m.HISTORY+'/H%06d_20260101-000000_%s_记录.md'%(idx, rid)
                    h=m.sha(raw)
                    doc.update(path=rel, hash=h)
                    rows.append([rel, raw.decode(), m.encode(m.receipt(doc)).decode()])
                    prev=rid; chain=m.sha(m.encode([chain, rid, h]))
                m.archive.initialize(root, project, rows)
                first=fastread.build(root, cache)
                self.assertEqual(first['sealed'], 25)
                seg1_plan = ([('T1', 'ADJ'), ('T1', 'ADJ'), ('T1', 'B1'), ('T1', 'C1')] +
                             [('T2', 'LOOP'), ('T2', 'SEP'), ('T2', 'LOOP'), ('T2', 'N1'), ('T2', 'N2')] +
                             [('T3', 'HOLD')] * 5 +
                             [('T1', 'C1')] * 11)
                self.assertEqual(len(seg1_plan), 25)
                for offset, (task, ch) in enumerate(seg1_plan, 26):
                    s=m.scan(root)
                    req=dict(request='r%04d'%offset, base=s['base'], task=task, title='任务 '+task,
                             goal='核对跨段增量 '+task, status='进行中', change=ch,
                             done='第%d步'%offset, remaining='待续', checkpoint='行%d'%offset,
                             next='核对下一步', verify='已核第%d步'%offset)
                    m.quick_save(root, req)
                second=fastread.build(root, cache)
                self.assertEqual(second['sealed'], 50)
                self.assertTrue(second.get('updated_prefix'), second)
                fastread.build(root, fresh_cache)
                full_state=m.scan(root)
                inc_state=fastread.Snapshot(root, cache).projected()
                fresh_state=fastread.Snapshot(root, fresh_cache).projected()
                for task in ('T1', 'T2', 'T3'):
                    ref_r=continuity.resume(m.wf.overview(root, full_state, task))
                    inc_r=continuity.resume(m.wf.overview(root, inc_state, task))
                    fr_r=continuity.resume(m.wf.overview(root, fresh_state, task))
                    self.assertEqual(inc_r['recent_changes'], ref_r['recent_changes'], task)
                    self.assertEqual(fr_r['recent_changes'], ref_r['recent_changes'], task)

    def test_accelerator_publish_missing_source_leaves_no_temp_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            home=Path(td).resolve()
            root=home/'proj'
            root.mkdir()
            cache=home/'cache'
            private, key=m.accelerator.trust(root, cache, create=True)
            with self.assertRaises(FileNotFoundError):
                m.accelerator.publish(private, key, 'a'*64, home/'nonexistent.db')
            leftover=[p.name for p in private.iterdir() if p.name.startswith('write-')]
            self.assertEqual(leftover, [])

    def test_scale_restore_without_retained_rows(self):
        a=m.archive
        with patch.object(a,'PART',3):
            project=m.uuid.uuid4().hex
            a.initialize(self.root,project,stress.segmented_rows(project,16))
            self.cmd('protect')
            dest=self.home/'restore'
            with patch.object(m.accelerator,'points',side_effect=AssertionError('retained rows')):
                self.cmd('recover','--destination',str(dest))
            self.assertEqual(m.scan(dest)['records'],m.scan(self.root)['records'])
