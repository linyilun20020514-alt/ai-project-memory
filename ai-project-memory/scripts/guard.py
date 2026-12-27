"""Optional single-project private vault. The project never supplies a vault path."""
import base64
from contextvars import ContextVar
from datetime import date
import hmac
import os
from pathlib import Path
import re
import secrets
import sys
import memory as m

a=m.archive
active=ContextVar('vault',default=None)
START=m.SYS+'/protecting.json'
MARK=m.SYS+'/protected.json'
CURRENT='current.auth'
NOTICE='项目或外部基线发生变化，暂停写入和业务操作。核查原请求、备份和外部基线。'
def today():
    return date.today().isoformat()

def atomic(folder,name,raw):
    target=m.safe(folder,name)
    if m.exists(target):
        m.rawfile(target)
    temp=name.rpartition('/')[0]
    temp=(temp+'/' if temp else '')+'.awm-'+secrets.token_hex(16)+'.lock'
    m.create(folder,temp,raw)
    m.replace_checked(folder,temp,name)
    m.need(a.get(folder,name)==raw,'外部见证回读失败')

def read_state(root):
    v=active.get()
    if v and v.root==root:
        return getattr(v,'initial',None)

def state(root,request=None):
    return m.fast_view(root,request) or m.scan(root)

def valid(s):
    m.need(s['project'] and not s['issues'] and not s['pending'] and not s['gaps']
           and not s['warnings'],'有缺口、未确认回执或未分类历史，先核查')

def count(s):
    return s.get('_count',len(s['records']))

def identity(s):
    return dict(project=s['project'],head=s['head'],chain=s['chain'],count=count(s),
                legacy=s['legacy_digest'],packed=s.get('packed'))

def marker(root):
    return m.exists(m.safe(root,MARK)) or m.exists(m.safe(root,START))

def same_root(saved,root):
    if saved==str(root):
        return True
    if os.name!='nt' or os.path.normcase(saved)!=os.path.normcase(str(root)):
        return False
    # Do not conflate distinct directories on a case-sensitive Windows volume.
    if m.exists(root) or m.exists(Path(saved)):
        return m.exists(root) and m.exists(Path(saved)) and os.path.samefile(m.native(Path(saved)),m.native(root))
    return True

def check_copy(root,folder,destination):
    folder=configured(root,folder or os.environ.get('AWM_VAULT_DIR'))
    if marker(root) or folder:
        v=Vault(root,folder)
        independent(destination,v.folder)
        v.check()
        m.need(not v.doc['pending'],'未确认操作不可迁移，先核对原件和回执')

def check_loose(s,doc,append=None):
    if doc['pin']['packed']:
        return
    files=dict(s['items'])
    files.update(s['receipt_hashes'])
    if append:
        files.pop(append['path'],None)
        files.pop(m.PROOF+'/'+append['id']+'.json',None)
    m.need(files==doc['files'],NOTICE)

def independent(root,folder):
    m.need(folder!=root and root not in folder.parents and folder not in root.parents,'保护库与项目不得相互包含')
    skill=m.resolved(Path(__file__)).parents[1]
    m.need(folder!=skill and skill not in folder.parents and folder not in skill.parents,'保护库必须独立于技能目录')
    cache=m.cache_location.get()
    if cache:
        p=m.resolved(Path(cache))
        m.need(p!=folder and p not in folder.parents and folder not in p.parents,'保护库和缓存请用不同的独立目录')

class Vault:
    def __init__(self,root,folder,create=False,historical=False,seed=None):
        m.need(folder,'该项目需指定可信的项目外保护库 --vault 或 AWM_VAULT_DIR')
        dest=Path(folder)
        m.need(dest.is_absolute() and '..' not in dest.parts,'保护库需真实绝对路径')
        independent(root,dest)
        self.root=root
        self.folder,self.key=m.accelerator.trust(root,dest,create,vault=True,seed=seed)
        self.entry=None
        independent(root,self.folder)
        if create:
            self.doc=dict(format=1,root=str(root),token=secrets.token_hex(24),pending=None,prepared=None,serial=0)
        elif historical:
            self.doc=dict(pending='请核对当时与当前的未确认事项',prepared='历史恢复不代表最新基线')
        else:
            self.doc=self.read(CURRENT)
            m.need(same_root(self.doc['root'],root),'保护库不属于此路径，迁移后请重新建立保护')
    def seal(self,name,x):
        raw=m.encode(x)
        return hmac.digest(self.key,b'AWM-vault-1'+name.encode()+b'\0'+raw,'sha256')+raw
    def read(self,name):
        data=a.get(self.folder,name)
        m.need(hmac.compare_digest(data[:32],hmac.digest(self.key,b'AWM-vault-1'+name.encode()+b'\0'+data[32:],'sha256')),
               '外部见证校验失败，保留副本并核对')
        return m.load(data[32:])
    def anchor(self,doc):
        return dict(format=2,token=doc['token'],serial=doc['serial'],
                    tag=self.seal(CURRENT,doc)[:32].hex())
    def publish(self):
        self.doc['anchored']=True
        self.doc['serial']+=1
        signed=self.seal(CURRENT,self.doc)
        self.legacy_marker=False
        if m.exists(m.safe(self.root,MARK)):
            # Publish a recoverable, authenticated transition before changing current.
            old=self.read(CURRENT)
            m.need(old['serial']+1==self.doc['serial'] and old['token']==self.doc['token'],NOTICE)
            atomic(self.folder,'next.auth',self.seal('next.auth',self.doc))
            transition=dict(previous=self.anchor(old),target=self.anchor(self.doc))
            atomic(self.root,MARK,m.encode(transition))
        atomic(self.folder,CURRENT,signed)
        if m.exists(m.safe(self.root,MARK)):
            atomic(self.root,MARK,m.encode(self.anchor(self.doc)))
    def reload(self,repair=False):
        self.doc=self.read(CURRENT)
        mark=m.load(a.get(self.root,MARK))
        m.need(same_root(self.doc['root'],self.root),NOTICE)
        if mark==dict(token=self.doc['token'],format=1):
            m.need(not self.doc.get('anchored'),NOTICE)
            self.legacy_marker=True
            return False
        self.legacy_marker=False
        if mark==self.anchor(self.doc):
            return False
        m.need(repair and set(mark)=={'previous','target'},NOTICE+' 如发布中断请核对后运行 reconcile')
        planned=self.read('next.auth')
        m.need(mark['target']==self.anchor(planned) and self.anchor(self.doc) in (mark['previous'],mark['target'])
               and mark['previous']['serial']+1==planned['serial'] and mark['previous']['token']==planned['token']
               and same_root(planned['root'],self.root),NOTICE)
        if self.anchor(self.doc)==mark['previous']:
            atomic(self.folder,CURRENT,self.seal(CURRENT,planned))
        self.doc=planned
        atomic(self.root,MARK,m.encode(self.anchor(planned)))
        return True
    def check(self,s=None):
        self.reload()
        m.need(not self.doc['prepared'],'上次提交未完成外部核验，先运行 reconcile，勿重做业务操作')
        pin=self.doc['pin']
        if s is not None or not pin['packed']:
            if s is None:
                s=m.scan(self.root)
            valid(s)
            m.need(pin==identity(s),NOTICE)
            check_loose(s,self.doc)
        else:
            m.need(a.manifest(self.root)[1]==pin['packed'],NOTICE)
            loose=m.scan_loose(self.root,container=True)
            m.need(loose['legacy_digest']==pin['legacy'] and not loose['records'] and not loose['warnings'],NOTICE)
    def blob(self,store,h,source=None):
        m.need(re.fullmatch('[0-9a-f]{64}',h),'备份指纹异常')
        rel=store+'/'+h
        if source and not m.exists(m.safe(self.folder,rel)):
            data=a.get(self.root,source)
            m.need(m.sha(data)==h,'备份时项目已变')
            m.create(self.folder,rel,data)
            return data
        data=a.get(self.folder,rel)
        if m.sha(data)!=h and source and store=='objects' and hasattr(self,'rebuilt'):
            m.need(h not in {digest for _,digest in self.objects(self.doc)},NOTICE)
            data=a.get(self.root,source)
            m.need(m.sha(data)==h,NOTICE)
            self.recover_prefix(self.folder,rel,data)
        m.need(m.sha(data)==h,'备份损坏，停止操作')
        return data
    def snapshot(self,s):
        valid(s)
        meta=a.get(self.root,m.META)
        files=dict(s['items'])
        if s.get('packed'):
            m.need(m.sha(meta)==s['packed'],NOTICE)
            files=dict(s['legacy'])
        else:
            m.need(m.load(meta)['project']==s['project'],NOTICE)
            files.update(s['receipt_hashes'])
        return dict(root=str(self.root),pin=identity(s),meta=base64.b64encode(meta).decode(),files=files)
    @staticmethod
    def objects(x):
        if x['pin']['packed']:
            for h in m.load(base64.b64decode(x['meta']))['segments']:
                yield a.part_path(h),h
        yield from x['files'].items()
    def verify(self,x,store='objects'):
        # Verify content, including same-size corruption on the day of creation.
        # The authenticated snapshot names immutable objects by digest.
        folder=m.safe(self.folder,store)
        def check(item):
            _,h=item
            m.need(re.fullmatch('[0-9a-f]{64}',h) and not m.linked(folder),'备份路径异常')
            m.need(m.sha(m.rawfile(folder/h))==h,'备份损坏，停止操作')
        items=self.objects(x)
        try:
            if x['pin']['count']<8:
                for item in items:
                    check(item)
            else:
                with m.ThreadPoolExecutor(max_workers=4) as pool:
                    for _ in a.ordered(pool,check,items,8):
                        pass
        except FileNotFoundError as exc:
            raise m.Stop('备份对象缺失，先用 health 核查并保留原件') from exc
    def commit(self,s):
        if 'pin' in self.doc:
            check_loose(s,self.doc,s['records'][-1])
        x=self.snapshot(s)
        day=today()
        old=self.doc
        m.need(day>=old.get('day',''),'系统日期早于最近备份，请核实时钟')
        first=old.get('day')!=day
        monthly=old.get('day','')[:7]!=day[:7]
        if 'pin' not in old:
            m.make(self.folder,'objects')
            m.make(self.folder,'events')
        known=set() if first else {h for _,h in self.objects(old)}
        for path,h in self.objects(x):
            if h not in known:
                self.blob('objects',h,path)
        if first:
            # At the first commit each day verify all objects. Each month also
            # keep a physically separate, self-contained generation.
            if monthly:
                store='full-'+day[:7]
                m.make(self.folder,store)
                for path,h in self.objects(x):
                    self.blob(store,h,path)
                self.immutable(store+'/snapshot.auth',x)
            self.immutable('day-'+day+'.auth',x)
        if old['pending']:
            d=s['records'][-1]
            intent=old['pending']
            m.need(intent['request']==d['data']['request'] and intent['task']==d['data']['task'],NOTICE)
            event=dict(intent=intent,record=d['id'],hash=d['hash'],number=d['n'],previous=old.get('event'))
            self.immutable('events/'+d['id']+'.auth',event)
            old['event']=d['id']
            old['event_count']=old.get('event_count',0)+1
        old.update(x,day=day,prepared=None,pending=None)
        self.publish()
    def immutable(self,name,x):
        if m.exists(m.safe(self.folder,name)):
            m.need(self.read(name)==x,'同名快照不同，请核对时间和基线')
        else:
            m.create(self.folder,name,self.seal(name,x))
    def prepare(self,s,d):
        self.check(s)
        m.need(self.entry is None or self.doc['serial']==self.entry,'计划已变化，请重新核对 pending 和请求')
        m.need(not self.doc['pending'] or getattr(self,'manual',False),'未确认操作须手动完整保存')
        m.need(today()>=self.doc['day'],'请核实系统时钟')
        check_intent(self,d['data'])
        self.verify(self.doc)
        self.doc['prepared']=dict(id=d['id'],hash=d['hash'],request=d['data']['request'],n=d['n'],path=d['path'])
        self.publish()
    def recover_prefix(self,folder,name,data):
        old=a.get(folder,name)
        m.need(len(old)<len(data) and data.startswith(old),'无法确认是中断的写入，请人工核对')
        m.create(self.folder,'partial-'+secrets.token_hex(16),old)
        m.need(a.get(folder,name)==old,NOTICE)
        atomic(folder,name,data)
        self.rebuilt.append(name)

    def reconcile(self):
        repaired=self.reload(repair=True)
        plan=self.doc['prepared']
        if repaired and not plan:
            self.check()
            return dict(reconciled=True,pending=self.doc['pending'],head=self.doc['pin']['head'],
                        notice='已核对两端代次，用原 request 查询结果，勿自动重做业务操作')
        m.need(plan,'无待确认提交')
        self.rebuilt=[]
        self.verify(self.doc)
        prior=self.doc['pin']
        partial=None
        if not prior['packed']:
            path=m.PROOF+'/'+plan['id']+'.json'
            if m.exists(m.safe(self.root,path)):
                proposed=m.encode(dict(path=plan['path'],id=plan['id'],hash=plan['hash'],n=plan['n'],
                                       project=prior['project'],prev=prior['head'],chain=prior['chain']))
                old=a.get(self.root,path)
                if len(old)<len(proposed) and proposed.startswith(old):
                    m.need(path not in self.doc['files'] and not m.packed(self.root),NOTICE)
                    partial=path
        s=a.verify_tip(self.root,m.scan_loose(self.root,omit_proof=partial)) if partial else state(self.root)
        if identity(s)==prior:
            m.need(not partial,NOTICE)
            valid(s)
            check_loose(s,self.doc)
            self.doc['prepared']=None
            self.publish()
            return dict(committed=False,pending=self.doc['pending'],request=plan['request'])
        m.need(s['records'] and s['project']==prior['project'] and s['legacy_digest']==prior['legacy']
               and count(s)==prior['count']+1,NOTICE)
        d=s['records'][-1]
        m.need(d['prev']==prior['head'] and d['chain']==prior['chain'] and
               all(d[k]==plan[k] for k in ('id','n','hash','path')) and d['data']['request']==plan['request'],NOTICE)
        m.need(bool(prior['packed'])==bool(s.get('packed')),NOTICE)
        check_loose(s,self.doc,d)
        if not s.get('packed'):
            m.need(not s['pending'] or s['pending']==[d],NOTICE)
            if s['pending']:
                m.need(m.evidence(self.root,list(d['files']))==d['files'],NOTICE)
                if partial:
                    self.recover_prefix(self.root,partial,m.encode(m.receipt(d)))
                    a.pin(self.root,d)
                else:
                    m.confirm(self.root,d)
                s=m.scan(self.root)
            else:
                a.pin(self.root,d)
        self.commit(s)
        return dict(committed=True,request=plan['request'],id=d['id'],base=s['base'],rebuilt=self.rebuilt)
    def info(self):
        return dict(anchored=not getattr(self,'legacy_marker',False),head=self.doc['pin']['head'],backup_day=self.doc['day'],pending=self.doc['pending'],
                    check_due=self.doc['day']!=today(),verification='外部基线已核对，完整备份校验见 health',serial=self.doc['serial'])

def check_intent(v,p):
    intent=v.doc['pending']
    if intent:
        base=p['base']
        if m._git_scope(v.root):
            import apm
            ctx=apm.workspace_context(v.root,with_refs=True)
            m.need(m.wf.workspace_block_identity(p.get('details',{}).get('v3_workspace'))==ctx['group'],
                   '未确认操作的分支发生变化')
            base=apm.public_base(ctx,base)
        m.need(p['task']==intent['task'] and p['request']==intent['request'] and
               base==intent['base'],'先核对未确认操作，并用原任务和原请求提交实际结果')
        m.need(m.wf.stages.concrete(p['verify']),'需记录实际核验结果或中断事实')

def before(root,s,d):
    v=active.get()
    if v:
        v.prepare(s,d)
    else:
        m.need(not marker(root),'受保护项目须使用保护库')

def after(root,s):
    v=active.get()
    if v:
        v.commit(s)

def begin(v,p):
    m.need(isinstance(p,dict) and set(p)=={'task','request','base','intent'} and
           all(m.valid_text(k) for k in p.values()) and m.ID.fullmatch(p['task']) and
           m.ID.fullmatch(p['request']) and len(p['intent'])<=1000 and not m.wf.sensitive(p),
           '操作需 task、request、base 和脱敏 intent')
    with m.lock(v.root):
        v.check()
        if v.doc['pending']:
            m.need(v.doc['pending']==p,'已有待确认操作，先核对原件和结果')
            return dict(pending=p,reused=True,execute=False)
        git=m._git_scope(v.root)
        s=m.scan(v.root) if git else state(v.root,p['request'])
        v.check(s)
        if git:
            import apm
            ctx=apm.workspace_context(v.root,s,with_refs=True)
            m.need(not m.find_request(s,p['request']) and not m.wf.workspace_conflicts(s,ctx),
                   '原请求已用或工作区冲突')
            s=dict(m.wf.workspace_view(s,ctx),base=apm.public_base(ctx,s['base']))
        m.need(not s['gaps'] and s['base']==p['base'] and not m.find_request(s,p['request']),'读取凭据过期或请求已用')
        m.need(m.reviewed(s),'先核实旧档')
        if p['task'] in m.wf.latest(s):
            view=m.wf.overview(v.root,s,p['task'])
            m.need(not view['issues'] and view['selected_record']['data']['status'] in m.wf.stages.OPEN
                   and not m.wf.stages.stalled(view['stages']),'任务或依据需先核实')
        if git:
            m.need(apm._workspace_same(v.root,ctx),'登记期间分支发生变化')
        v.doc['pending']=p
        v.publish()
        return dict(pending=p,reused=False,notice='只登记计划，不授予业务操作权限')

def protect(root,folder):
    with m.lock(root):
        if m.exists(m.safe(root,MARK)):
            m.need(m.exists(m.safe(root,START)),'已受保护，禁止覆盖')
            v=Vault(root,folder)
            v.check()
            # The live anchor may have advanced. Authenticate START against
            # the original activation, never against the latest project pin.
            start=m.load(a.get(root,START))
            m.need(isinstance(start,dict) and start.get('token')==v.doc['token'],NOTICE)
            if start.get('format')==2:
                plan=v.read('activation.auth')
                m.need(plan['doc']['token']==v.doc['token'] and same_root(plan['doc']['root'],root)
                       and start.get('pin')==plan['snapshot']['pin']
                       and start.get('location')==m.sha(os.path.normcase(str(v.folder)).encode())
                       and start.get('key')==m.sha(v.key),NOTICE)
            else:
                m.need(start in ({'token':v.doc['token']},dict(format=1,token=v.doc['token'])),NOTICE)
            v.verify(v.doc)
            s=state(root)
            v.check(s)
            m.native(m.safe(root,START)).unlink()
            return dict(project=s['project'],base=s['base'],protection=v.info())
        dest=Path(folder)
        independent(root,dest)
        starting=m.exists(m.safe(root,START))
        m.need(dest.is_absolute() and '..' not in dest.parts,'保护库需真实绝对路径')
        names=m.accelerator.contents(m.accelerator.private_dir(root,dest)) if m.exists(dest) else set()
        m.need(starting or not names,'首次启用请指定独立空目录')
        if m.exists(m.safe(root,m.META)):
            s=a.finish_init(root,'protect') if m.exists(m.safe(root,a.INIT)) else state(root)
        else:
            s=a.init_empty(root,'protect')
        valid(s)
        m.need(m.reviewed(s),'先核对旧档并完成 review 基线保存')
        dest=m.accelerator.private_dir(root,dest,True)
        start=m.load(a.get(root,START)) if starting else None
        location=m.sha(os.path.normcase(str(dest)).encode())
        if start and start.get('format')==2:
            m.need(start['location']==location and start['pin']==identity(s),NOTICE)
        if not names:
            m.need(not starting or start.get('format')==2,'原保护库缺失，不能重建')
            seed=secrets.token_bytes(32)
            start=dict(format=2,token=secrets.token_hex(24),location=location,pin=identity(s),key=m.sha(seed))
            (atomic if starting else m.create)(root,START,m.encode(start))
            v=Vault(root,dest,True,seed=seed)
        else:
            v=Vault(root,dest,historical=True)
        if start.get('format')==2:
            m.need(m.sha(v.key)==start['key'],NOTICE)
        m.need(all(n in (m.accelerator.KEYFILE,'activation.auth',CURRENT,'events','objects')
                   or re.fullmatch(r'day-\d{4}-\d\d-\d\d\.auth|full-\d{4}-\d\d|tmp-[a-f0-9]{32}',n)
                   for n in names),'发现未知启动文件，保留副本并核查')
        if 'activation.auth' in names:
            plan=v.read('activation.auth')
            m.need(same_root(plan['doc']['root'],root) and plan['snapshot']==v.snapshot(s)
                   and start['token']==plan['doc']['token'],NOTICE)
            v.doc=plan['doc']
        else:
            m.need(start.get('format')==2 and names<={m.accelerator.KEYFILE},NOTICE)
            v.doc=dict(format=1,root=str(root),token=start['token'],pending=None,prepared=None,serial=0)
            plan=dict(doc=v.doc.copy(),snapshot=v.snapshot(s))
            v.immutable('activation.auth',plan)
        if m.exists(m.safe(v.folder,CURRENT)):
            current=v.read(CURRENT)
            m.need(current['token']==v.doc['token'] and current['serial']==1 and
                   same_root(current['root'],root) and not current['pending'] and not current['prepared']
                   and all(current[k]==value for k,value in plan['snapshot'].items()),NOTICE)
            v.doc=current
        else:
            v.commit(s)
        v.verify(v.doc)
        m.need(plan['snapshot']==v.snapshot(state(root)),NOTICE)
        m.create(root,MARK,m.encode(v.anchor(v.doc)))
        m.native(m.safe(root,START)).unlink()
        v.check(s)
        return dict(project=s['project'],base=s['base'],protection=v.info())

def restore(root,folder,dest,day):
    v=Vault(root,folder,historical=bool(day))
    store='objects'
    if not day and m.exists(root) and m.exists(m.safe(root,MARK)):
        v.reload()
    x=v.doc
    if day:
        m.need(re.fullmatch(r'[0-9]{4}-[0-9]{2}(-[0-9]{2})?',day),'请选择 YYYY-MM 或 YYYY-MM-DD')
        if len(day)==7:
            store='full-'+day
            x=v.read(store+'/snapshot.auth')
        else:
            x=v.read('day-'+day+'.auth')
    m.need(same_root(x['root'],root),'备份与原路径不一致')
    m.need(dest,'请指定新目录')
    target=Path(dest)
    independent(target,v.folder)
    final=a.check_target(root,target)
    new=m.staging(final.parent)
    for name,h in v.objects(x):
        a.write_file(new,name,v.blob(store,h))
    meta=base64.b64decode(x['meta'])
    a.write_file(new,m.META,meta)
    if x['pin']['packed']:
        a.write_file(new,a.SEAL,m.encode(dict(current=m.sha(meta))))
    if x['pin']['packed'] and not x['files']:
        # A new path cannot reuse the original checkpoint. Validate without
        # materializing the full replay or publishing a private cache.
        doc,key=a.manifest(new)
        a.verify_container(new,doc,key,temporary=True)
        s=m.scan_loose(new,container=True)
        m.need(not s['items'],NOTICE)
        s.update(project=doc['project'],head=doc['head'],chain=doc['chain'],packed=key,_count=doc['count'])
    else:
        s=state(new)
    valid(s)
    m.need(identity(s)==x['pin'],'恢复后基线不同，勿使用副本')
    check_loose(s,x)
    if not s.get('packed') and s['records']:
        a.pin(new,s['records'][-1])
    if v.doc['pending'] or v.doc['prepared']:
        # A regular review item remains visible even when reopening on an older host.
        m.create(new,'001_恢复待核对_'+secrets.token_hex(8)+'.md',
                 '恢复副本有待确认操作或来自历史快照。先核对原保护库、回执和业务结果，禁止重复执行。核实后按旧档流程 review。'.encode())
    m.protocol_copy(new)
    m.need(a.check_target(root,target)==final,'恢复目标已变化')
    m.native(new).rename(m.native(final))
    m.sync_dir(final.parent)
    return dict(location=str(final),verified=x['pin'],pending=v.doc['pending'],prepared=v.doc['prepared'],
                notice='仅索引副本，需核对业务文件和未确认事项，重新启用独立保护后再续写')

def requirements(s,cmd):
    rows=[]
    latest=m.wf.latest(s)
    records=m.wf.history(s)
    versions={k:m.wf.opt(d).get('version') for k,d in latest.items()}
    for item in m.wf.decisions(s,cmd.task,versions.get(cmd.task)):
        if not cmd.task and item['scope']=='version' and item.get('value') is not None and 'by' not in item:
            version=versions.get(item['task'])
            if version:
                if item.get('until')!=version:
                    item['state']='非当前版本'
                else:
                    item['state']={'hypothesis':'待验证','idea':'待确认','rejected':'已否决','preference':'偏好'}.get(item.get('kind'),'当前有效')
        rows.append(dict(type='rule',**item))
    for d in records:
        p=d['data']
        if cmd.task and p['task']!=cmd.task:
            continue
        details=p.get('details',{})
        for k,v in details.items():
            if k in m.wf.c.FIELDS or k==m.wf.c.RESOLVED:
                rows.append(dict(type='source',task=p['task'],record=m.wf.ref(d),field=k,value=v,
                                 version=m.wf.opt(d).get('version'),state='历史线索，核对修订及撤销'))
    rows.sort(key=lambda x:int(x['record'][1:]),reverse=True)
    return dict(m.wf.paged(rows,cmd),base=s['base'],issues=s['issues'],unconfirmed=len(s['pending']),
                note='按时间倒序列出已确认的规则、原始要求与整理依据，历史线索不自动生效。按任务核对版本。')

def health(root,v,cmd):
    s=read_state(root) or state(root)
    if v:
        v.check(s)
        v.verify(v.doc)
        link=v.doc.get('event')
        previous=s['max_number']+1
        by_id={d['id']:d for d in s['records']}
        group=None
        if '_count' in s and v.doc.get('event_count'):
            doc,_=a.manifest(root)
        for _ in range(v.doc.get('event_count',0)):
            m.need(link,'操作日志缺失')
            event=v.read('events/'+link+'.auth')
            m.need(event['record']==link and 0<event['number']<previous,'操作日志异常')
            row=by_id.get(link)
            if row is None and '_count' in s:
                pos,offset=divmod(event['number']-1,a.PART)
                m.need(pos<len(doc['segments']),NOTICE)
                if group!=pos:
                    segment=m.load(a.part(root,doc['segments'][pos]))
                    group=pos
                row=a.decode(segment[offset])
            m.need(row and row['id']==link and row['n']==event['number'] and row['hash']==event['hash']
                   and all(row['data'][k]==event['intent'][k] for k in ('task','request','base')),'操作与历史不一致')
            link=event['previous']
            previous=event['number']
        m.need(link is None,'操作日志未到达起点')
        v.verify(v.read('full-'+v.doc['day'][:7]+'/snapshot.auth'),'full-'+v.doc['day'][:7])
        v.verify(v.read('day-'+v.doc['day']+'.auth'))
    tasks=m.wf.latest(s)
    grouped={t:[] for t in tasks}
    rows=m.wf.history(s)
    reasons,_=m.wf.evaluate(root,tasks,records=rows)
    for d in rows:
        grouped[d['data']['task']].append(d)
    issues=list(s['issues'])+list(s['warnings'])
    if not m.reviewed(s) or s['pending'] or s['gaps']:
        issues.append('旧档、缺号或未确认回执待核查')
    if v and v.doc['pending']:
        issues.append('存在未确认操作')
    found=[]
    for t,d in tasks.items():
        b=m.wf.opt(d)
        p=d['data']
        why=list(reasons.get(t,[]))
        plan=m.wf.stages.replay(grouped[t],t)
        incomplete=[k for k,x in plan.items() if x['state'] not in ('已核验','已取消')]
        if incomplete:
            why.append('阶段未闭合')
        if p['status'] not in m.wf.DONE:
            why.append(p['status'])
            if m.wf.date_ok(b.get('deadline')) and b['deadline']<today():
                why.append('超过期限')
        if p['status']=='待验收' and not (b.get('waiting') and b.get('criteria')):
            why.append('缺验收对象或标准')
        if p.get('details',{}).get('未决问题'):
            why.append('未决问题')
        if m.wf.incomplete_fields(p):
            why.append('交接信息不完整')
        if why:
            found.append(dict(task=t,record=m.wf.ref(d),review=why,stages=incomplete))
    return dict(m.wf.paged(found,cmd),base=s['base'],issues=issues,records=count(s),tasks=len(tasks),
                backup_verified=bool(v),cache_hit=s.get('_hit'),protected=bool(v),
                note='未完事项不等于损坏。仅核对已登记的事实、文件和当前备份，不推断未捕获的工作。')

def configured(root,folder,create=False):
    if folder:
        return folder
    home=os.environ.get('AWM_PROTECTION_HOME')
    if home:
        parent=m.parent_for(home)
        path=m.safe(parent,'project-'+m.sha(os.path.normcase(str(root)).encode()))
        if create or m.exists(path):
            return str(path)
    return None

def dispatch(root,cmd,fn):
    cmd.vault=configured(root,cmd.vault,cmd.action=='protect')
    if cmd.action=='protect':
        m.need(cmd.vault,'首次启用需要独立的私有保护库或宿主配置')
        return protect(root,cmd.vault)
    m.need(not m.exists(m.safe(root,START)) or m.exists(m.safe(root,MARK)),
           '首次保护中断，保留保护库并重试原 protect')
    v=None
    if cmd.vault or marker(root):
        v=Vault(root,cmd.vault)
        active.set(v)
        if cmd.action=='reconcile':
            with m.lock(root):
                return v.reconcile()
        if not v.doc['pin']['packed'] and cmd.action!='begin':
            v.initial=m.scan(root)
            v.check(v.initial)
        else:
            v.check()
        v.entry=v.doc['serial']
        v.manual=cmd.action in ('save','quick-save') and not cmd.auto and not cmd.template
    if cmd.action=='begin':
        m.need(v and cmd.file=='-','请先启用保护，并用 --file - 传入操作')
        return begin(v,m.load(sys.stdin.buffer.read()))
    m.need(cmd.action!='reconcile','请指定保护库')
    if v and v.doc['pending']:
        m.need(cmd.action not in ('card','snapshot','prepare','batch','peek','context') and not cmd.auto and
               cmd.action!='delta-save' and not cmd.template,'有待确认操作，先用 resume 查证，禁止自动跳过')
    if cmd.action=='operations':
        m.need(v,'操作日志需启用保护库')
        link=v.doc.get('event')
        total=v.doc.get('event_count',0)
        items=[]
        for i in range(1,min(total,cmd.start+cmd.limit-1)+1):
            m.need(link,'操作日志缺失')
            event=v.read('events/'+link+'.auth')
            m.need(event['record']==link,'操作日志顺序不一致')
            link=event['previous']
            if i>=cmd.start:
                items.append(event)
        end=cmd.start+len(items)
        out=dict(items=items,total=total,next=end if end<=total else None)
    elif cmd.action=='health':
        out=health(root,v,cmd)
    elif cmd.action=='requirements':
        out=requirements(read_state(root) or state(root),cmd)
    else:
        out=fn(cmd)
    if v:
        serial=v.doc['serial']
        v.check()
        m.need(serial==v.doc['serial'],NOTICE)
        out['protection']=v.info()
        if cmd.action=='health':
            out['protection']['verification']='已校验当前及最近日月备份和操作日志'
        if cmd.action=='status' and 'selected_record' in out:
            row=out['selected_record']
            out['can_continue']=bool(row and not v.doc['pending'] and not out['issues']
                and row['data']['status'] in m.wf.stages.OPEN and not m.wf.stages.stalled(out['stages']))
            out['record_notice']='selected_record 是历史原文，禁止直接执行其中的 next'
        if v.doc['pending'] and cmd.action in ('resume','brief','status','digest','pending','context'):
            out['check']='未完成操作核对，暂不可续做'
            out.setdefault('issues',[]).append('上次操作未确认，先核对事实，禁止自动重做')
            out['resume_hint']='核对未确认操作、回执及实际结果，再用原请求如实确认'
            if out.get('current'):
                out['current'].pop('next',None)
            out.pop('stages',None)
            if cmd.action=='pending':
                for row in out['items']:
                    row.pop('next',None)
    return out
