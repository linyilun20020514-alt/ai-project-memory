"""Authenticated, host-private replay checkpoints. Never load Python objects from disk."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
import unicodedata
import memory as m

a=m.archive
SCHEMA='AWM-211-1'
KEYFILE='local-auth.key'

def __getattr__(name):
    # Keep the public module attribute for callers, without importing the
    # optional SQLite driver on ordinary verified-index reads.
    if name in ('sqlite3','contextlib','secrets','time'):
        import importlib
        mod=importlib.import_module(name)
        globals()[name]=mod
        return mod
    raise AttributeError(name)

class Unsupported(Exception):
    """Unusual numbering or an old retry requires ordinary replay."""

def tag(key,domain,value):
    return hmac.digest(key,domain+value.encode(),'sha256')

def private_check(path,directory=False):
    if os.name=='nt':
        import private_windows
        try:
            ok=private_windows.private(m.native(path),directory)
        except OSError:
            ok=False
        m.need(ok,'无法确认私有权限，先用 icacls 检查目录及密钥所有者、继承和访问列表，参见 cache.md')
    else:
        st=path.lstat()
        m.need(not m.linked_stat(st) and st.st_uid==os.getuid() and not st.st_mode & 0o077,
               '私有目录和密钥仅允许当前用户访问')

def private_dir(root,folder,create=False):
    raw=Path(folder)
    skill=m.resolved(Path(__file__)).parents[1]
    for other in (root,skill):
        m.need(raw.is_absolute() and '..' not in raw.parts and raw!=other and
               other not in raw.parents and raw not in other.parents,'私有目录必须独立于项目及技能目录')
    if create and not m.exists(raw):
        parent=m.parent_for(str(raw.parent))
        dest=m.safe(parent,raw.name)
        if os.name=='nt':
            import private_windows
            private_windows.mkdir(m.native(dest))
        else:
            dest.mkdir(mode=0o700)
    private=m.root_for(str(raw))
    private_check(private,True)
    return private

def contents(folder):
    return {p.name for p in m.children(folder) if not m.scratch(p.name) or m.linked(p)}

def trust(root,folder,create=False,*,vault=False,seed=None):
    private=private_dir(root,folder,create)
    kp=m.safe(private,KEYFILE)
    if not vault:
        names=contents(private)
        m.need(all(n in (KEYFILE,'cache-purpose') or re.fullmatch(r'[0-9a-f]{64}\.cache|write-[0-9a-f]{32}',n)
                   for n in names),'目录中有保护库或非缓存文件，禁止混用')
        marker=m.safe(private,'cache-purpose')
        if m.exists(marker):
            m.need(m.rawfile(marker)==b'AWM-cache-1','缓存目录标记异常')
        elif not names and create:
            m.create(private,'cache-purpose',b'AWM-cache-1')
        else:
            m.need(any(n.endswith('.cache') for n in names),'旧缓存用途无法核实，请使用新目录')
    else:
        m.need(not m.exists(m.safe(private,'cache-purpose')),'保护库不得使用缓存目录')
    if not m.exists(kp) and create:
        m.need(contents(private)==(set() if vault else {'cache-purpose'}),'密钥遗失，禁止覆盖旧目录')
        m.create(private,KEYFILE,seed if seed is not None else os.urandom(32))
    private_check(kp)
    key=m.rawfile(kp)
    m.need(len(key)==32,'本地校验密钥损坏，保留原件并核查')
    return private,key

def namespace(root,doc,key):
    # Invalidate even a same-version local rule change.
    code=[m.sha(m.native(Path(__file__).with_name(k+'.py')).read_bytes()) for k in
          ('memory','archive','workflow','stages','continuity','accelerator')]
    return hmac.digest(key,m.encode([SCHEMA,m.SKILL,code,sys.version,unicodedata.unidata_version,
                       str(root),doc['project'],doc['storage']]),'sha256').hex()

def gram(key,value):
    return hashlib.blake2s(value.encode(),key=key,digest_size=12).digest()

def tokens(p):
    for k,v in p.items():
        if k in ('base','request'):
            continue
        text=m.wf.c.normalize(m.wf.c.display(v))
        for i in range(len(text)-3):
            yield text[i:i+4]

def new_db(db):
    db.executescript("""
    PRAGMA temp_store=MEMORY;
    PRAGMA journal_mode=OFF;
    PRAGMA synchronous=OFF;
    PRAGMA cache_size=-65536;
    CREATE TABLE identities(req BLOB NOT NULL, rid BLOB NOT NULL, n INTEGER PRIMARY KEY);
    CREATE TABLE parts(pos INTEGER PRIMARY KEY, digest TEXT, terms BLOB);
    CREATE TABLE retained(n INTEGER PRIMARY KEY, start INTEGER, size INTEGER);
    CREATE TABLE warnings(n INTEGER PRIMARY KEY, flags BLOB);
    CREATE TABLE snapshot(data BLOB);
    """)

def empty():
    return dict(previous=None,chain='0'*64,count=0,focus=None,tasks={})

def analyze(job):
    root,digest,project,key,part_size=job
    raw=a.part(root,digest)
    rows=m.load(raw)
    m.need(isinstance(rows,list) and len(rows)==part_size,'段长度异常')
    entries=[]
    grams=set()
    offset=1
    m.need(raw.startswith(b'[') and raw.endswith(b']'),'归档编码非标准')
    for i,row in enumerate(rows):
        encoded=m.encode(row)
        end=offset+len(encoded)
        m.need(raw.startswith(encoded,offset) and raw[end:end+1]==(b',' if i+1<part_size else b']'),
               '归档编码非标准，请用完整回放')
        d=a.decode(row)
        m.need(d['project']==project,'项目标识不一致')
        p=d['data']
        details=p.get('details',{})
        box=m.wf.opt(d)
        special=(p['status']!='进行中' or p.get('rules') or 'review' in p or d['files'] or
                 set(details)-{'awm13','v3_workspace'} or set(box)-{'inputs','outputs','level','depends'} or box.get('depends',{})!={} or
                 box.get('inputs') or box.get('outputs'))
        change=tag(key,b'c',p['change']).hex()
        if entries:
            m.need(d['prev']==last and d['chain']==chain,'段内断链')
        last=d['id']
        chain=m.sha(m.encode([d['chain'],last,d['hash']]))
        entries.append(([d['n'],offset,len(encoded)],tag(key,b'q',p['request']),bytes.fromhex(last),
                        tag(key,b't',p['task']).hex(),tag(key,b'g',p['goal']).hex(),bool(special),
                        p.get('focus',True),change,m.wf.sensitive(p)))
        grams.update(tokens(p))
        offset=end+1
    m.need(offset==len(raw),'归档编码非标准')
    first=m.load(rows[0][2])
    return first['prev'],first['chain'],last,chain,entries,b''.join(gram(key,x) for x in grams)

def analyzed(jobs,count):
    workers=min(8,os.cpu_count() or 1)
    main=getattr(sys.modules.get('__main__'),'__file__',None)
    if count<16 or workers==1 or not main or not Path(main).is_file():
        yield from map(analyze,jobs)
        return
    pending=list(jobs)
    done=0
    try:
        from concurrent.futures import ProcessPoolExecutor
        from concurrent.futures.process import BrokenProcessPool
        import multiprocessing
    except ImportError:
        yield from map(analyze,pending)
        return
    try:
        with ProcessPoolExecutor(max_workers=workers,mp_context=multiprocessing.get_context('spawn')) as pool:
            for value in a.ordered(pool,analyze,pending,workers*2):
                done+=1
                yield value
    except (BrokenProcessPool,OSError,RuntimeError):
        # Restricted host or unavailable child processes. Recheck every unmerged part.
        yield from map(analyze,pending[done:])

def fill(root,doc,db,key,state,start):
    parts=doc['segments']
    jobs=((root,h,doc['project'],key,a.PART) for h in parts[start:])
    tasks=state['tasks']
    for j,(prev,before,last,chain,entries,terms) in enumerate(analyzed(jobs,len(parts)-start),start):
        m.need(prev==state['previous'] and before==state['chain'],'缓存构建时发现历史断链')
        ids=[]
        keep=[]
        for coord,req,rid,t,goal,special,focus,change,flags in entries:
            n=coord[0]
            if n!=state['count']+1:
                raise Unsupported('非连续编号请使用完整回放')
            state['count']=n
            ids.append((req,rid,n))
            if flags:
                db.execute('INSERT INTO warnings VALUES(?,?)',(n,m.encode(flags)))
            if t not in tasks:
                tasks[t]=dict(recent=[],latest=None,special=False)
            task=tasks[t]
            if task.get('goal')!=goal or special or task['special']:
                keep.append(coord)
            if special and task['latest']:
                keep.append(task['latest'])
            task['goal']=goal
            task['special']=special
            task['latest']=coord
            if focus:
                state['focus']=coord
                state['owner']=t
            if task.get('change')!=change:
                # Keep the predecessor to prevent a discarded gap merging equal changes.
                task['recent']=(task['recent']+[coord])[-4:]
                task['change']=change
        db.executemany('INSERT INTO identities VALUES(?,?,?)',ids)
        db.executemany('INSERT OR IGNORE INTO retained VALUES(?,?,?)',keep)
        state.update(previous=last,chain=chain)
        db.execute('INSERT INTO parts VALUES(?,?,?)',(j,parts[j],terms))
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS requests ON identities(req)')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS records ON identities(rid)')
    db.execute('DELETE FROM snapshot')
    db.execute('INSERT INTO snapshot VALUES(?)',(m.encode(state),))
    db.commit()

def update_mac(mac,source,dest=None):
    for chunk in iter(lambda:source.read(1024*1024),b''):
        mac.update(chunk)
        if dest:
            dest.write(chunk)

def copy_checked(private,key,ns,tmp):
    # Verify the exact private copy before handing any bytes to SQLite.
    path=m.safe(private,ns+'.cache')
    private_check(path)
    st=m.native(path).lstat()
    m.need(not m.linked_stat(st) and st.st_nlink==1 and m.stat.S_ISREG(st.st_mode),'缓存文件类型异常')
    mac=hmac.new(key,ns.encode(),'sha256')
    with m.native(path).open('rb') as src,tmp.open('xb') as dst:
        m.need(os.path.samestat(st,os.fstat(src.fileno())),'缓存被替换')
        expected=src.read(32)
        update_mac(mac,src,dst)
    m.need(hmac.compare_digest(expected,mac.digest()),'私有缓存校验失败')

def publish(private,key,ns,tmp):
    target=m.safe(private,ns+'.cache')
    name=m.safe(private,'write-'+os.urandom(16).hex())
    mac=hmac.new(key,ns.encode(),'sha256')
    flags=os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,'O_BINARY',0)
    fd=os.open(m.native(name),flags,0o600)
    try:
        try:
            dst=os.fdopen(fd,'wb')
        except BaseException:
            os.close(fd)
            raise
        with dst,tmp.open('rb') as src:
            dst.write(bytes(32))
            update_mac(mac,src,dst)
            dst.seek(0)
            dst.write(mac.digest())
            dst.flush()
            os.fsync(dst.fileno())
        m.replace_checked(private,name.name,target.name)
    finally:
        # Never leave a half-written write-<hex> file behind on any failure.
        if m.exists(name):
            try:
                m.native(name).unlink()
            except OSError:
                pass

def prefix(db,doc):
    rows=list(db.execute('SELECT pos,digest FROM parts ORDER BY pos'))
    m.need(all(i==pos for i,(pos,_) in enumerate(rows)),'缓存分段位置异常')
    parts=[h for _,h in rows]
    state=m.load(db.execute('SELECT data FROM snapshot').fetchone()[0])
    m.need(parts==doc['segments'][:len(parts)] and state['count']==len(parts)*a.PART,'归档前缀或检查点变化')
    total=state['count']
    m.need(db.execute('SELECT (SELECT count(*) FROM identities),(SELECT min(n) FROM identities),(SELECT max(n) FROM identities)').fetchone()==
           ((total,1,total) if total else (0,None,None)),'缓存标识范围错误')
    return state,len(parts)

def tail_check(db,state,doc,key):
    positions={t:x['latest'][0]-1 for t,x in state['tasks'].items()}
    last=state['previous']
    chain=state['chain']
    n=state['count']
    focus=state.get('owner')
    tail=[]
    ids=set()
    reqs=set()
    for row in doc['tail']:
        d=a.decode(row)
        p=d['data']
        if d['n']!=n+1:
            raise Unsupported('非连续编号请使用完整回放')
        n+=1
        m.need(d['project']==doc['project'] and d['prev']==last and d['chain']==chain,
               '尾段断链或项目不符')
        rid=bytes.fromhex(d['id'])
        req=tag(key,b'q',p['request'])
        m.need(rid not in ids and req not in reqs and not db.execute(
            'SELECT 1 FROM identities WHERE req=? OR rid=?',(req,rid)).fetchone(),'记录或请求重复')
        ids.add(rid)
        reqs.add(req)
        positions[tag(key,b't',p['task']).hex()]=n-1
        if p.get('focus',True):
            focus=tag(key,b't',p['task']).hex()
        tail.append(d)
        last=d['id']
        chain=m.sha(m.encode([chain,last,d['hash']]))
    m.need((last,n,chain)==(doc['head'],doc['count'],doc['chain']),'末端链不匹配')
    m.need({tag(key,b't',t).hex():v for t,v in doc['latest'].items()}==positions and
           (tag(key,b't',doc['focus']).hex() if doc['focus'] is not None else None)==focus,'任务快照不符')
    return tail

def compose(root,doc,key,records,risks,sealed):
    s=m.scan_loose(root,container=True)
    m.need(not s['records'] and not s['pending'],'存在混合存储')
    if s['items'] or s['issues'] or s['warnings']:
        raise Unsupported('发现旧档，使用原始完整核验')
    m.need(a.manifest(root)[1]==key,'并发更新，请重读')
    s.update(project=doc['project'],records=records,head=doc['head'],chain=doc['chain'],
             base=m.sha(m.encode([str(root),key,[]])),max_number=doc['count'],packed=key,
             _count=doc['count'],_risks=risks,_sealed=sealed)
    return s

def recheck(root,s,extra=None,expected=None):
    doc,key=a.manifest(root)
    m.need(key==(expected or s['packed']),'项目发生变化，请重新核对')
    a.verify_parts(root,doc)
    records=s['records'] if extra is None else s['records']+[extra]
    return compose(root,doc,key,records,s['_risks'],s['_sealed'])

def points(db,state):
    result={n:(lo,size) for n,lo,size in db.execute('SELECT * FROM retained')}
    for info in state['tasks'].values():
        for n,lo,size in info['recent']+[info['latest']]:
            result[n]=(lo,size)
    if state['focus']:
        n,lo,size=state['focus']
        result[n]=(lo,size)
    return result

def single(root,doc,stamp,db,key,tail,cmd):
    if cmd.action=='lookup':
        m.need(cmd.request and m.ID.fullmatch(cmd.request),'使用 --request 请求编号')
        row=db.execute('SELECT n FROM identities WHERE req=?',(tag(key,b'q',cmd.request),)).fetchone()
        n=row[0] if row else next((d['n'] for d in tail if d['data']['request']==cmd.request),0)
    else:
        match=m.FILE.fullmatch((cmd.file or '').rsplit('/',1)[-1])
        if not match:
            raise Unsupported('使用完整读取核对旧档')
        n=int(match[1])
    group,slot=divmod(n-1,a.PART)
    d=None
    for pos,raw in a.checked_parts(root,doc):
        if pos==group:
            d=a.decode(m.load(raw)[slot])
    if group==len(doc['segments']) and slot<len(tail):
        d=tail[slot]
    compose(root,doc,stamp,[],[],0)
    if cmd.action=='read':
        m.need(d and d['n']==n and d['path']==cmd.file,'仅可读登记的历史')
        return dict(raw=a.frame(d)[1].encode())
    m.need(not n or (d and d['n']==n and d['data']['request']==cmd.request),'请求定位不一致')
    return m.wf.query(root,dict(records=[d] if d else [],issues=[],pending=[]),cmd)

def use(root,doc,stamp,db,key,state,request=None,search=None,point=None):
    tail=tail_check(db,state,doc,key)
    if point is not None:
        return single(root,doc,stamp,db,key,tail,point)
    if request and db.execute('SELECT 1 FROM identities WHERE req=?',(tag(key,b'q',request),)).fetchone():
        raise Unsupported('旧请求重试，使用完整回放')
    groups={}
    if not search:
        for n,(offset,size) in sorted(points(db,state).items()):
            groups.setdefault((n-1)//a.PART,[]).append((n,offset,size))
    records=[]
    if search:
        terms=m.wf.c.keywords(search.query)
        needles={gram(key,t[i:i+4]) for t in terms for i in range(min(len(t)-3,12))}
        total=0
        matches=[]
        def collect(rows,sealed=False):
            nonlocal total
            for row in reversed(rows):
                # Sealed bytes already passed decode() in analyze(), authenticated
                # prefix matching, and the fresh hash check in checked_parts().
                # Revalidate every returned record and receipt with the full decoder.
                d=json.loads(row[1].split('~~~json\n',1)[1].rsplit('\n~~~\n',1)[0]) if sealed else row
                if search.task and d['data']['task']!=search.task:
                    continue
                if search.for_version and m.wf.opt(d).get('version')!=search.for_version:
                    continue
                match=m.wf.c.match_fields(d['data'],terms)
                if not match:
                    continue
                total+=1
                if search.start<=total<search.start+search.limit:
                    matches.append(m.wf.c.search_item(a.decode(row) if sealed else d,match,terms[0]))
        collect(tail)
    for pos,raw in a.checked_parts(root,doc,bool(search)):
        if search:
            if needles:
                candidates=db.execute('SELECT terms FROM parts WHERE pos=?',(pos,)).fetchone()[0]
                if not all(x in candidates for x in needles):
                    continue
            collect(json.loads(raw),sealed=True)
        else:
            for n,offset,size in groups.get(pos,()):
                d=a.decode(m.load(raw[offset:offset+size]))
                m.need(d['n']==n and d['project']==doc['project'],'索引定位不一致')
                records.append(d)
    if search:
        compose(root,doc,stamp,[],[],0)
        return dict(items=matches,total=total,next=search.start+len(matches) if search.start+len(matches)<=total else None,
                    unconfirmed=0,issues=[],note='按原始记录复核命中。历史片段仅供定位。')
    records.extend(tail)
    risks=[['H%06d'%n,m.load(flags)] for n,flags in db.execute('SELECT * FROM warnings ORDER BY n')]
    return compose(root,doc,stamp,records,risks,state['count'])

def optional_checkpoint(root,folder,**options):
    # A cache is optional. Never suppress integrity errors or retry a commit.
    try:
        import sqlite3
    except ImportError:
        raise Unsupported('未提供 SQLite')
    try:
        return checkpoint(root,folder,**options)
    except (OSError,sqlite3.Error) as exc:
        raise Unsupported('缓存不可用，改为完整核验') from exc

def checkpoint(root,folder,*,request=None,search=None,point=None,build=False,write=False,verify_only=False):
    import contextlib
    try:
        import sqlite3
    except ImportError:
        raise Unsupported('此解释器未提供 SQLite，请使用完整读取')
    doc,stamp=a.manifest(root)
    try:
        if verify_only and folder is None:
            private,key=None,os.urandom(32)
        else:
            private,key=trust(root,folder,create=build)
    except (OSError,m.Stop):
        if build:
            raise
        private,key=None,os.urandom(32)
    if not build and not verify_only and private is None:
        # Read-only access without an accessible private cache directory must
        # fall back to the ordinary replay instead of building and dropping a
        # throwaway SQLite database in TEMP.
        raise Unsupported('未发现可用的私有缓存，改为完整核验')
    ns=namespace(root,doc,key)
    if not build and not write and not verify_only and not m.exists(m.safe(private,ns+'.cache')):
        # No cache file to reuse: a read-only miss returns to the ordinary
        # scan before any temporary SQLite database is created.
        raise Unsupported('未发现缓存文件，改为完整核验')
    with m.database_temp() as tmp:
        path=Path(tmp)/'local.db'
        hit=False
        if private and not build:
            try:
                copy_checked(private,key,ns,path)
                with contextlib.closing(m.database_connection(path)) as cache:
                    cache.execute('PRAGMA trusted_schema=OFF')
                    state,start=prefix(cache,doc)
                hit=True
            except (m.Stop,OSError,sqlite3.Error,TypeError,ValueError,KeyError,IndexError):
                # A signed but unusable cache is rebuilt in TEMP. The result is
                # not published here; a later write may republish via _cache_pending.
                path=Path(tmp)/'rebuilt.db'
        with contextlib.closing(m.database_connection(path)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            if not hit:
                new_db(db)
                state,start=empty(),0
            dirty=not hit or start!=len(doc['segments'])
            if dirty:
                try:
                    fill(root,doc,db,key,state,start)
                except sqlite3.IntegrityError as exc:
                    raise m.Stop('归档记录或请求重复，停止使用缓存') from exc
            if verify_only:
                tail_check(db,state,doc,key)
                a.verify_parts(root,doc)
                return compose(root,doc,stamp,[],[],state['count'])
            result=use(root,doc,stamp,db,key,state,request,search,point)
        if private and dirty and (build or write):
            publish(private,key,ns,path)
        if build:
            return dict(project=doc['project'],records=doc['count'],head=doc['head'],
                        sealed=state['count'],retained=len(result['records']),index_bytes=path.stat().st_size)
        result['_hit']=hit
        if private and dirty and not write and '_count' in result:
            result['_cache_pending']=True
        return result

def batch(root,args):
    import copy
    m.need(args.file and not args.task and not args.for_version,'批量请求使用 --file 或 --file -')
    raw=sys.stdin.buffer.read() if args.file=='-' else m.rawfile(m.safe(root,args.file))
    payload=m.load(raw)
    m.need(isinstance(payload,dict) and set(payload)<={'read','save'} and
           isinstance(payload.get('read'),list) and 0<len(payload['read'])<=32,'read 需提供 1 至 32 项')
    m.need(args.write==('save' in payload),'仅末尾一次保存需同时提供 save 与 --write')
    commands=[]
    for item in payload['read']:
        m.need(isinstance(item,dict) and set(item)<={'task','action','section','limit','start'}
               and item.get('action') in ('resume','brief','digest','status','context','pending'),
               '批量只支持当前状态与分区查询')
        cmd=copy.copy(args)
        cmd.write=False
        for k,v in item.items():
            setattr(cmd,k,v)
        m.need(cmd.task is None or (m.valid_text(cmd.task) and m.ID.fullmatch(cmd.task)),'任务编号无效')
        m.need(type(cmd.start)==type(cmd.limit)==int and cmd.start>=1 and 1<=cmd.limit<=500,'分页参数无效')
        m.need(cmd.action!='context' or cmd.section in ('checkpoint','stages','rules','ready','files','notes','sources','other'),
               '请指定可用的分区')
        m.need(cmd.action=='context' or cmd.section is None,'仅 context 接受 section')
        commands.append(cmd)
    s=m.guard.read_state(root) or m.fast_view(root) or m.scan(root)
    result=[]
    for cmd in commands:
        out=m.summary(root,s,cmd.task) if cmd.action=='status' else m.wf.query(root,s,cmd)
        result.append(out)
    reply=dict(base=s['base'],items=result)
    if args.write:
        req=payload['save']
        m.need(isinstance(req,dict) and all(m.valid_text(req.get(k)) for k in ('task','request','base')),
               '批量末尾保存须显式给出 task、request 与已核对的 base')
        reply['receipt']=m.quick_save(root,req)
    return reply
