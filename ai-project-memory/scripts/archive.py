"""Segmented authoritative storage. Same format-3 record and receipt bytes, new container."""
import json
import os
from pathlib import Path
import re
import memory as m

PART=500
DIR=m.SYS+'/segments'
SEAL=m.SYS+'/commit.json'
INIT=m.SYS+'/initializing.json'
TIP=m.SYS+'/loose-tip.json'
DB=m.SYS+'/index.sqlite3'
STAMP=m.SYS+'/index.sha256'
MAGIC='AWM-segments-v1'

def get(root,path):
    return m.rawfile(m.safe(root,path))

def atomic(root,path,raw):
    # Only internal metadata and derived files. Never replace user records.
    m.need(path in (m.META,TIP,SEAL,DB,STAMP),'非法内部目标')
    dest=m.safe(root,path)
    if m.exists(dest):
        m.rawfile(dest)
    tmp=m.SYS+'/tmp-'+m.new_id()
    m.create(root,tmp,raw)
    m.replace_checked(root,tmp,path)
    m.need(get(root,path)==raw,'内部文件回读失败')

def pin(root,d):
    atomic(root,TIP,m.encode(dict(project=d['project'],n=d['n'],id=d['id'],hash=d['hash'])))

def unfinished(root,s,d):
    # Only the exact confirmed head can finish publication on a write retry.
    if d['id']!=s['head'] or m.guard.active.get():
        return False
    if s.get('packed'):
        return m.load(get(root,SEAL)).get('prepared')==s['packed']
    return not m.exists(m.safe(root,TIP)) or m.load(get(root,TIP))['id']!=d['id']

def verify_tip(root,s):
    if m.exists(m.safe(root,TIP)):
        tip=m.load(get(root,TIP))
        m.need(type(tip['n']) is int and tip['project']==s['project'] and any(
            x['n']==tip['n'] and x['id']==tip['id'] and x['hash']==tip['hash']
            for x in s['records']),'已知提交位置缺失或改变，停止写入，核对独立备份')
    return s

def frame(d,proof=None):
    raw=m.render({k:v for k,v in d.items() if k not in ('path','hash')})
    m.need(m.sha(raw)==d['hash'],'无法原样还原正文')
    if proof is None:
        proof=m.encode(m.receipt(d))
    m.need(m.receipt_matches(m.load(proof),d),'回执与正文不匹配')
    return [d['path'],raw.decode(),proof.decode()]

def part_path(h):
    m.need(isinstance(h,str) and re.fullmatch('[a-f0-9]{64}',h),'归档段标识无效')
    return DIR+'/'+h+'.seg'

def part(root,h):
    raw=get(root,part_path(h))
    m.need(m.sha(raw)==h,'归档段指纹异常，停止操作')
    return raw

def ordered(pool,fn,items,window):
    # Bound queued work even on interpreters where Executor.map is eager.
    from collections import deque
    from itertools import islice
    it=iter(items)
    queue=deque(pool.submit(fn,x) for x in islice(it,window))
    while queue:
        value=queue.popleft().result()
        for x in it:
            queue.append(pool.submit(fn,x))
            break
        yield value

def checked_parts(root,doc,reverse=False):
    parts=doc['segments']
    order=range(len(parts))
    if reverse:
        order=reversed(order)
    # Canonical digest names cannot contain path components. As in batches(),
    # resolve the fixed directory once, then recheck each parent at every open.
    if not parts:
        return
    folder=m.safe(root,DIR)
    parents=(root/m.INDEX,root/m.SYS,folder)
    def read(i):
        digest=parts[i]
        name=part_path(digest).rsplit('/',1)[-1]
        m.need(not any(m.linked(p) for p in parents),'归档目录出现链接')
        raw=m.rawfile(folder/name)
        m.need(m.sha(raw)==digest,'归档段指纹异常，停止操作')
        return i,raw
    if len(parts)<8:
        yield from map(read,order)
    else:
        yield from m.parallel_ordered(read,order,window=4)

def verify_parts(root,doc):
    for _ in checked_parts(root,doc):
        pass

def flush(root,doc):
    raw=m.encode(doc['tail'])
    h=m.sha(raw)
    name=part_path(h)
    if not m.exists(m.safe(root,name)):
        m.create(root,name,raw)
    m.need(part(root,h)==raw,'归档段有变化')
    doc['segments'].append(h)
    doc['tail']=[]

def push(root,doc,row,d):
    task=d['data']['task']
    doc['latest'][task]=doc['count']
    if d['data'].get('focus',True):
        doc['focus']=task
    doc['tail'].append(row)
    doc['count']+=1
    if len(doc['tail'])==PART:
        flush(root,doc)

def publish(root,doc,previous=None):
    raw=m.encode(doc)
    digest=m.sha(raw)
    # The manifest replacement is the commit point. A forced exit on either
    # side leaves one of two explicitly permitted heads, never a partial append.
    if previous is not None:
        m.need(m.sha(get(root,m.META))==previous,'发布前项目已变')
        atomic(root,SEAL,m.encode(dict(current=previous,prepared=digest)))
    else:
        m.need(not m.exists(m.safe(root,m.META)),'已有项目身份')
        if m.exists(m.safe(root,SEAL)):
            m.need(m.exists(m.safe(root,INIT)) and not doc['count'] and
                   get(root,SEAL)==m.encode(dict(current=digest)),'已有提交位置与初始化记录不符')
        else:
            m.create(root,SEAL,m.encode(dict(current=digest)))
    atomic(root,m.META,raw)
    atomic(root,SEAL,m.encode(dict(current=digest)))
    return digest

def manifest(root):
    raw=get(root,m.META)
    doc=m.load(raw)
    key=m.sha(raw)
    seal=m.load(get(root,SEAL))
    m.need(key in (seal['current'],seal.get('prepared')),'提交位置不匹配，请使用完整备份')
    m.need(type(doc['format']) is int and doc['format']==4 and doc['storage']==MAGIC and re.fullmatch('[a-f0-9]{32}',doc['project'])
           and isinstance(doc['segments'],list) and isinstance(doc['tail'],list)
           and len(doc['tail'])<PART and doc['count']==len(doc['segments'])*PART+len(doc['tail']),
           '归档清单无效')
    m.need(type(doc['count']) is int and isinstance(doc['latest'],dict)
           and all(type(i) is int and 0<=i<doc['count'] for i in doc['latest'].values())
           and (doc['focus'] is None or doc['focus'] in doc['latest']),'任务位置或焦点异常')
    return doc,key

def frames(root,doc):
    # Reuse the verified parallel reader; each segment is hashed once.
    for _pos,raw in checked_parts(root,doc):
        rows=m.load(raw)
        m.need(isinstance(rows,list) and len(rows)==PART,'归档段记录数异常')
        yield from rows
    yield from doc['tail']

def decode(row,*,recovery=False):
    m.need(isinstance(row,list) and len(row)==3 and all(isinstance(v,str) for v in row),'归档行格式异常')
    name,body,proof=row
    filename=name.rsplit('/',1)[-1]
    m.need(name==m.HISTORY+'/'+filename,'归档正文路径异常')
    raw=body.encode()
    d=m.parse_record(raw,m.FILE.fullmatch(filename),text=body,recovery=recovery)
    d.update(path=name,hash=m.sha(raw))
    m.need(m.receipt_matches(m.load(proof),d),'归档回执异常')
    return d

def apply(root,loose,doc,key,entries):
    m.need(not loose['records'] and not loose['pending'],'发现混合存储，先隔离散档')
    legacy=loose['items']
    items=sorted(legacy+[(x['path'],x['hash']) for x in entries],key=lambda x:m.order(x[0])) if legacy else [(x['path'],x['hash']) for x in entries]
    known={m.order(x[0])[1] for x in legacy}
    m.need(not any(x['n'] in known for x in entries),'旧档存在重号')
    nums=sorted(known|{x['n'] for x in entries}|{0})
    unknown=set(loose['legacy_refs'])-set(nums)
    for n in sorted(unknown):
        loose['issues'].append('旧档提及但目录未核实 H'+str(n))
    gaps=[[a+1,b-1] for a,b in zip(nums,nums[1:]) if b>a+1]
    loose.update(project=doc['project'],records=entries,items=items,head=doc['head'],chain=doc['chain'],
                 base=m.sha(m.encode([str(root),key,legacy])),gaps=gaps,
                 max_number=max(nums[-1],loose['max_number']),packed=key)
    return loose

def verified_entries(root,doc,*,recovery=False):
    count=0
    prior=None
    chain='0'*64
    ids=set()
    requests=set()
    last=0
    positions={}
    focus=None
    for row in frames(root,doc):
        d=decode(row,recovery=True) if recovery else decode(row)
        m.need(d['project']==doc['project'] and d['prev']==prior and d['chain']==chain
               and d['n']>last and d['id'] not in ids and d['data']['request'] not in requests,
               '归档项目、顺序、前序链或请求异常')
        positions[d['data']['task']]=count
        if d['data'].get('focus',True):
            focus=d['data']['task']
        count+=1
        yield d
        prior=d['id']
        ids.add(prior)
        requests.add(d['data']['request'])
        last=d['n']
        chain=m.sha(m.encode([chain,prior,d['hash']]))
    m.need(positions==doc['latest'] and focus==doc['focus'],'任务快照不一致，请从备份核对')
    m.need((prior,chain,count)==(doc['head'],doc['chain'],doc['count']),'归档尾部不完整')

def scan(root,reuse=None):
    doc,key=manifest(root)
    loose=m.scan_loose(root,container=True)
    if reuse is not None and key==reuse.get('packed'):
        verify_parts(root,doc)
        entries=reuse['records']
    else:
        entries=list(verified_entries(root,doc))
    m.need(manifest(root)[1]==key,'读取时提交位置变化，请重试')
    return apply(root,loose,doc,key,entries)

def append(root,s,d,*,commit_guard=None):
    doc,old=manifest(root)
    m.need(old==s['packed'] and d['prev']==doc['head'] and d['chain']==doc['chain'],'写入前版本变化')
    row=frame(d)
    m.need(decode(row)==d,'新增正文不一致')
    push(root,doc,row,d)
    doc.update(head=d['id'],chain=m.sha(m.encode([doc['chain'],d['id'],d['hash']])))
    if commit_guard is not None:
        commit_guard()
    key=publish(root,doc,old)
    # Re-read every immutable segment and manifest. Reuse only the verified
    # prefix from this locked write, never records supplied by an on-disk cache.
    found,actual=manifest(root)
    m.need(actual==key and found==doc,'提交回读异常')
    last=found['tail'][-1] if found['tail'] else m.load(part(root,found['segments'][-1]))[-1]
    m.need(decode(last)==d,'尾记录未核验')
    if '_count' in s:
        verified=m.accelerator.recheck(root,s,d,key)
    else:
        verified=scan(root,dict(packed=key,records=s['records']+[d]))
    m.need(verified['legacy_digest']==s['legacy_digest'],'提交时旧档变化，需核实')
    refresh(root,verified)
    return verified

def raw_record(root,name):
    s=scan(root)
    for d in s['records']:
        if d['path']==name:
            return frame(d)[1].encode()
    m.need(name in dict(s['legacy']),'仅可读登记的历史')
    return get(root,name)

def finish_init(root,operation):
    plan=m.load(get(root,INIT))
    doc,key=manifest(root)
    state=scan(root)
    m.need(plan==dict(project=doc['project'],operation=operation) and not doc['count']
           and not state['items'] and not state['warnings'] and not state['issues']
           and m.load(get(root,SEAL))==dict(current=key),'初始化基线不符，请人工核对')
    m.native(m.safe(root,INIT)).unlink()
    return state

def init_empty(root,operation):
    # Caller holds writer.lock. Never reset a seal from an unknown project.
    index=m.safe(root,m.INDEX)
    system=m.safe(root,m.SYS)
    m.need(not list(m.walk(root)) and {x.name for x in m.children(index)}=={'AWM'},
           '已有历史或未知文件，请核查后再初始化')
    names={x.name for x in m.children(system) if not m.scratch(x.name) and not re.fullmatch('tmp-[0-9a-f]{32}',x.name) or m.linked(x)}
    m.need(m.native(m.safe(root,m.SYS+'/writer.lock')).stat().st_size==0 and
           names<={'writer.lock','initializing.json','segments','commit.json'},'已有项目内容或未知的初始化状态')
    if 'segments' in names:
        m.need(not any(m.children(m.safe(root,DIR))),'已有分段，禁止重置')
    if 'initializing.json' in names:
        plan=m.load(get(root,INIT))
        m.need(plan.get('operation')==operation,'请重试原初始化命令')
    else:
        m.need('commit.json' not in names,'旧提交缺少清单，保留原件并核对备份')
        plan=dict(operation=operation,project=m.new_id())
        m.create(root,INIT,m.encode(plan))
    result=initialize(root,plan['project'],[])
    m.native(m.safe(root,INIT)).unlink()
    return result

def initialize(root,project,rows):
    m.need(re.fullmatch('[0-9a-f]{32}',project) and not m.exists(m.safe(root,m.META)),'项目非空或身份无效')
    m.make(root,DIR)
    doc=dict(format=4,storage=MAGIC,project=project,segments=[],tail=[],latest={},focus=None,count=0,head=None,chain='0'*64)
    for row in rows:
        d=decode(row)
        m.need(d['prev']==doc['head'] and d['chain']==doc['chain'] and d['project']==project,'源记录不连续')
        push(root,doc,row,d)
        doc.update(head=d['id'],chain=m.sha(m.encode([doc['chain'],d['id'],d['hash']])))
    publish(root,doc)
    s=scan(root)
    refresh(root,s)
    return s

def refresh(root,s):
    import contextlib
    # Store ordinal pointers only. No credentials, text, commands or writable base.
    try:
        doc,key=manifest(root)
        m.need(key==s['packed'],'建立索引时版本变化')
        positions=doc['latest']
        focus=doc['focus']
        with m.database_temp() as tmp:
            path=Path(tmp)/'view.db'
            with contextlib.closing(m.database_connection(path)) as db:
                db.execute('CREATE TABLE tasks(task TEXT PRIMARY KEY, pos INTEGER, focus INTEGER)')
                db.executemany('INSERT INTO tasks VALUES(?,?,?)',
                               ((t,i,int(t==focus)) for t,i in positions.items()))
                db.commit()
            data=path.read_bytes()
        atomic(root,DB,data)
        atomic(root,STAMP,m.encode([s['packed'],m.sha(data)]))
        return True
    except (ImportError,OSError,m.Stop,ValueError):
        return False
    except Exception:
        # Index failure cannot turn a verified commit into a failed business action.
        return False

def position(root,key,task):
    import contextlib
    data=get(root,DB)
    m.need(m.load(get(root,STAMP))==[key,m.sha(data)],'索引已过期')
    with m.database_temp() as tmp:
        path=Path(tmp)/'view.db'
        path.write_bytes(data)
        with contextlib.closing(m.database_connection(path,readonly=True)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            db.set_progress_handler(lambda:1,1000000)
            row=db.execute('SELECT task,pos FROM tasks WHERE task=?',(task,)).fetchone() if task else db.execute(
                'SELECT task,pos FROM tasks WHERE focus=1').fetchone()
            m.need(row,'无焦点或任务未登记')
            return row

def peek(root,task=None):
    m.need(m.packed(root),'仅分段项目支持 peek，散档请用 resume --minimal')
    doc,key=manifest(root)
    # Verify all immutable bytes on every peek, never use timestamps as trust.
    verify_parts(root,doc)
    try:
        t,i=position(root,key,task)
        m.need(t==(task or doc['focus']) and i==doc['latest'].get(t) and 0<=i<doc['count'],'索引位置错误')
        group,slot=divmod(i,PART)
        rows=doc['tail'] if group==len(doc['segments']) else m.load(part(root,doc['segments'][group]))
        d=decode(rows[slot])
        m.need(d['data']['task']==t and d['project']==doc['project'],'索引不一致')
        used=True
    except Exception:
        s=scan(root)
        v=m.wf.overview(root,s,task)
        d=v['selected_record']
        m.need(d,'没有可预览的任务')
        used=False
    m.need(manifest(root)[1]==key,'预览时项目已变化')
    p=d['data']
    extra=next(m.walk(root),None)
    warning='有散档或便携续记，必须先 resume 核对，预览不包含这些内容。' if extra else ''
    return dict(legacy_review=bool(extra),warning=warning,project=doc['project'],head=doc['head'],task=p['task'],status=p['status'],
                checkpoint=m.wf.short(p['checkpoint'],200),record=m.wf.ref(d),indexed=used,
                preview_only=True,notice='仅上次登记快照。未核验业务文件、规则和上游，不得用于执行或保存；续做请先 resume。')

def check_target(source,destination):
    parent=m.parent_for(str(destination.parent))
    m.need(destination.is_absolute() and destination.name not in ('','.','..') and
           parent!=source and source not in parent.parents,'请选择源目录外的新目录')
    dest=m.safe(parent,destination.name)
    if m.exists(dest):
        raise FileExistsError(str(dest))
    return dest

def new_target(source,destination):
    dest=check_target(source,destination)
    m.native(dest).mkdir(exist_ok=False)
    return dest

def write_file(root,name,data):
    if '/' in name:
        m.make(root,name.rsplit('/',1)[0])
    m.create(root,name,data)

def copy_business(source,dest,path,expected):
    # Only write into the unpublished staging directory. Check before
    # copying and hash the exact bytes streamed, including large artifacts.
    src=m.safe(source,path)
    m.need(m.digest_file(src)==expected,'业务文件与登记版本不符，停止复制，请核对原件')
    if '/' in path:
        m.make(dest,path.rsplit('/',1)[0])
    target=m.safe(dest,path)
    fd=os.open(m.native(target),os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,'O_BINARY',0),0o600)
    with os.fdopen(fd,'wb') as out:
        m.need(m.digest_file(m.safe(source,path),copy_to=out)==expected,'复制中业务文件变化')
        out.flush()
        os.fsync(out.fileno())
    m.sync_dir(target.parent)

def source_rows(source,s):
    if s.get('packed'):
        doc,key=manifest(source)
        m.need(key==s['packed'],'源项目变化')
        yield from frames(source,doc)
    else:
        paths=[m.PROOF+'/'+d['id']+'.json' for d in s['records']]
        for d,(_,proof) in zip(s['records'],m.batches(source,paths)):
            yield frame(d,proof)

def convert(source,destination,packed=True,with_files=False,vault=None):
    with m.lock(source):
        m.guard.check_copy(source,vault,destination)
        return convert_locked(source,destination,packed,with_files)

def clean_container(root):
    loose=m.scan_loose(root,container=True)
    m.need(not loose['records'] and not loose['pending'] and not loose['warnings']
           and not loose['issues'],'发现混合存储、未分类文件或异常历史')
    return not loose['items']

def verify_container(root,doc,key,cache=None,*,temporary=False):
    # The signed cache covers the exact immutable segment list. Without it,
    # retain uniqueness sets, never all decoded records or a second copy.
    if cache or temporary:
        try:
            checked=m.accelerator.optional_checkpoint(root,cache,verify_only=True)
            m.need(checked['packed']==key,'核验期间清单变化')
            return
        except m.accelerator.Unsupported:
            pass
    for n,d in enumerate(verified_entries(root,doc),1):
        m.need(d['n']==n,'存在缺号，请先核对')
    m.need(manifest(root)[1]==key,'核验期间清单变化')

def replicate(source,destination):
    doc,key=manifest(source)
    final=check_target(source,destination)
    verify_container(source,doc,key,m.cache_location.get())
    dest=m.staging(final.parent)
    m.make(dest,DIR)
    for i,raw in checked_parts(source,doc):
        m.create(dest,part_path(doc['segments'][i]),raw)
    meta=get(source,m.META)
    m.need(m.sha(meta)==key,'复制时清单变化')
    m.create(dest,SEAL,m.encode(dict(current=key)))
    m.create(dest,m.META,meta)
    refresh(dest,dict(packed=key))
    m.protocol_copy(dest)
    # Match the verified manifest byte-for-byte and rehash BOTH copies.
    for folder in (dest,source):
        verify_parts(folder,doc)
        m.need(clean_container(folder) and manifest(folder)[1]==key,'发布前副本或源项目变化')
    m.need(check_target(source,destination)==final,'目标已变化')
    m.native(dest).rename(m.native(final))
    m.sync_dir(final.parent)
    return dict(project=doc['project'],head=doc['head'],records=doc['count'],location=str(final),
                storage='segments',business_files=False)

def convert_locked(source,destination,packed,with_files):
    if packed and not with_files and m.packed(source) and clean_container(source):
        return replicate(source,destination)
    s=m.scan(source)
    m.need(s['project'] and not s['issues'] and not s['pending'] and not s['gaps'] and not s['warnings'],'需先处理异常、未分类文件或缺回执')
    final=check_target(source,destination)
    # Build privately next to the target. An interrupted copy never occupies its name.
    dest=m.staging(final.parent)
    for path,h in s['legacy']:
        data=get(source,path)
        m.need(m.sha(data)==h,'旧档有变化')
        write_file(dest,path,data)
    if with_files:
        pins={}
        for row in m.wf.latest(s).values():
            for path,expected in row['files'].items():
                m.need(pins.setdefault(path,expected)==expected,'不同任务登记同一路径的不同版本，请单独迁移原件')
        for path,expected in sorted(pins.items()):
            copy_business(source,dest,path,expected)
    if packed:
        out=initialize(dest,s['project'],source_rows(source,s))
    else:
        for name,body,proof in source_rows(source,s):
            d=decode([name,body,proof])
            write_file(dest,name,body.encode())
            write_file(dest,m.PROOF+'/'+d['id']+'.json',proof.encode())
        write_file(dest,m.META,m.encode(dict(format=3,project=s['project'])))
        if s['records']:
            pin(dest,s['records'][-1])
        out=m.scan(dest)
    m.need(out['project']==s['project'] and out['items']==s['items'] and out['chain']==s['chain']
           and not out['pending'] and not out['issues'],'新副本核对失败，勿使用')
    result=dict(project=out['project'],head=out['head'],records=len(out['records']),location=str(dest),
                storage='segments' if packed else 'format3',business_files=with_files)
    del out
    checked=m.scan(source,s)
    m.need(checked['base']==s['base'] and not checked['warnings'] and
           checked['receipt_hashes']==s['receipt_hashes'],'源项目变化，副本需核对')
    m.protocol_copy(dest)
    if with_files:
        m.need(not m.checks(dest,pins) and not m.checks(source,pins),'发布前业务文件变化，请核对两端原件')
    m.need(check_target(source,destination)==final,'目标已变化')
    m.native(dest).rename(m.native(final))
    m.sync_dir(final.parent)
    result['location']=str(final)
    return result

def validation_summary(root):
    if m.packed(root) and clean_container(root):
        doc,key=manifest(root)
        verify_container(root,doc,key)
        m.need(clean_container(root),'核验时出现混合历史')
        return dict(project=doc['project'],head=doc['head'],chain=doc['chain'],packed=key,
                    count=doc['count'],issues=[],pending=[],gaps=[])
    return m.scan(root)

def main():
    import argparse
    parser=argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('action',choices=['init','pack','export','verify','reindex','diff'])
    parser.add_argument('--project',required=True)
    parser.add_argument('--destination')
    parser.add_argument('--vault',default=os.environ.get('AWM_VAULT_DIR'))
    parser.add_argument('--with-files',action='store_true')
    parser.add_argument('--other')
    parser.add_argument('--expect-head')
    parser.add_argument('--expect-project')
    parser.add_argument('--limit',type=int,default=20)
    a=parser.parse_args()
    root=m.root_for(a.project)
    m.need(a.action=='verify' or not (a.expect_head or a.expect_project),'仅 verify 支持校验外部基线')
    if a.action in ('pack','export'):
        m.need(a.destination and not a.other,'请选择不存在的新目录')
        return convert(root,Path(a.destination),a.action=='pack',a.with_files,a.vault)
    m.need(not a.destination and not a.with_files,'此命令不创建副本')
    if a.action=='diff':
        import recovery
        m.need(a.other and 1<=a.limit<=500,'请指定 --other，limit 为 1–500')
        other=m.root_for(a.other)
        result=recovery.compare(root,other)
        for label,folder in [('left',root),('right',other)]:
            state=recovery.verified(folder)
            m.need(state['head']==result[label+'_head'],'比较时有变化')
            rows=state['records'][result['common']:]
            result[label+'_changes']=[dict(record=m.wf.ref(x),task=x['data']['task'],id=x['id'],
                status=x['data']['status'],change=m.wf.short(x['data']['change'],160)) for x in rows[:a.limit]]
            result[label+'_more']=len(rows)>a.limit
        return result
    if a.action=='init':
        with m.lock(root):
            if m.exists(m.safe(root,m.META)):
                m.need(m.exists(m.safe(root,INIT)),'仅未建索引项目可 init，已有项目请 pack')
                state=finish_init(root,'init')
            else:
                state=init_empty(root,'init')
            m.protocol_copy(root)
    elif a.action=='reindex':
        m.need(m.packed(root),'仅分段模式可重建索引')
        with m.lock(root):
            state=validation_summary(root)
            m.need(refresh(root,state),'索引重建失败，正式读取仍可用')
    else:
        state=validation_summary(root)
        m.need(state['project'],'没有项目身份')
        if a.expect_head is not None:
            m.need(state['head']==a.expect_head,'末次记录与外部基线不同，核对追加或回退')
        if a.expect_project is not None:
            m.need(state['project']==a.expect_project,'项目身份与外部基线不同')
        m.need(not state['issues'] and not state['pending'] and not state['gaps'],'存在异常，请先核对')
    return dict(project=state['project'],records=state['count'] if 'count' in state else len(state['records']),head=state['head'],
                chain=state['chain'],storage='segments' if state.get('packed') else 'format3')

if __name__=='__main__':
    try:
        print(json.dumps(main(),ensure_ascii=False))
    except Exception as exc:
        print(json.dumps(dict(error=str(exc) if isinstance(exc,m.Stop) else type(exc).__name__,
                              note='未确认完成，保留原件并检查目标副本'),ensure_ascii=False))
        raise SystemExit(2)
