"""Optional authenticated private read index (schema v2).

Only an immutable, fully sealed prefix is stored. Current tail rows and any
newly sealed suffix are validated from the authoritative bytes on every read;
ordinary reads never write the index. Nothing in the cache replaces source
records, receipts, chains, task snapshots or protection checks.
"""
from __future__ import annotations
import zlib
import os
import json
import hmac
from bisect import bisect_left
from collections import deque
from pathlib import Path
import memory as m

ar=m.archive
wf=m.wf
c=wf.c
ac=m.accelerator
GROUP=25
MAX_ROWS=100000
MAX_BYTES=64*1024*1024
MAX_TERMS=250000
SCHEMA="read-index-320-v2"
MAGIC=b"AWMREAD2\x00"
CACHE_LIMIT=24*1024*1024
MAX_SUFFIX=4096
DENSE_LIMIT=128
REUSE_MIN=2000

def popcount(value):
    """Population count for the non-negative block bitsets, also on Python 3.9."""
    method=getattr(int,"bit_count",None)
    return method(value) if method is not None else bin(value).count("1")

def mark(key,word):
    return ac.gram(key,word).hex()

def _workspace_stamp(workspace):
    if workspace is None:
        return 'default'
    parts=[workspace.get('group'),sorted(workspace.get('branch_refs') or []),
           sorted(workspace.get('ambiguous_tags') or []),sorted(workspace.get('bindings',{}).items())]
    return m.sha(m.encode(parts))

def namespace(root,doc,key,workspace=None):
    parts=[ac.namespace(root,doc,key),SCHEMA,GROUP]
    for mod in ("apm","fastread","release"):
        parts.append(m.sha(m.rawfile(Path(__file__).with_name(mod+".py"))))
    parts.append(_workspace_stamp(workspace))
    return hmac.digest(key,m.encode(parts),'sha256').hex()

def gram_words(text):
    for n in (1,2,4):
        for i in range(len(text)-n+1):
            yield text[i:i+n]

def _json_string_end(blob,pos):
    m.need(blob[pos:pos+1]==b'"','分段行字符串边界异常')
    pos+=1
    while True:
        end=blob.find(b'"',pos)
        m.need(end>=0,'分段行字符串未闭合')
        slash=end-1
        count=0
        while slash>0 and blob[slash]==92:
            count+=1; slash-=1
        if count%2==0:
            return end
        pos=end+1

def _body_span(encoded):
    """Byte span of the JSON-quoted record body string within one row."""
    m.need(encoded[:1]==b'[' and encoded[-1:]==b']','归档行格式异常')
    end=_json_string_end(encoded,1)
    m.need(encoded[end+1:end+2]==b',','归档行字段分隔异常')
    start=end+2
    return start,_json_string_end(encoded,start)+1

def require_supported(root,doc,loose):
    if (not doc['count'] or doc['count']>MAX_ROWS or loose['records'] or
            loose['legacy'] or loose['issues'] or loose['warnings'] or loose['pending']):
        raise ac.Unsupported('仅适用于 1–100000 条、无旧散档及异常的分段项目')
    if m.protection_marker(root):
        raise m.Stop('受保护项目请使用原保护流程')

def tag_id(key,tag):
    return '-' if tag is None else ac.tag(key,b'w',tag).hex()

def _task_id(key,task):
    return ac.tag(key,b't',task).hex()[:24]

def _id_tag(key,value):
    return ac.tag(key,b'i',value).hex()[:24]

def _req_tag(key,value):
    return ac.tag(key,b'r',value).hex()[:24]

def _sensitive_row(d):
    p=d['data']
    return (p['status']!='进行中' or 'acceptance' in wf.opt(d) or
            set(p.get('details',{}))-{'awm13','v3_workspace'} or 'review' in p)

def _cjk_only(term):
    return bool(term) and all('\u4e00'<=ch<='\u9fff' for ch in term)

def _literal_hits(data,terms):
    """Certain positive match for normalized CJK terms in plain string fields.

    NFKC/casefold preserve a contiguous run of basic CJK ideographs. Returning
    False is not a rejection: callers fall back to the exact matcher.
    """
    remaining=set(terms)
    for key,value in data.items():
        if key in ('base','request') or not isinstance(value,str):
            continue
        for term in tuple(remaining):
            if term in value:
                remaining.discard(term)
        if not remaining:
            return True
    return False

def stamp_ok(root,stamp):
    m.need(ar.manifest(root)[1]==stamp,'读取期间提交位置变化，请重新读取')

def _decompress(payload):
    m.need(isinstance(payload,(bytes,bytearray)) and payload.startswith(MAGIC),'索引封装异常')
    dec=zlib.decompressobj()
    try:
        raw=dec.decompress(payload[len(MAGIC):],MAX_BYTES+1)
    except zlib.error as exc:
        raise m.Stop('索引载荷损坏') from exc
    m.need(len(raw)<=MAX_BYTES and dec.eof and not dec.unused_data and not dec.unconsumed_tail,
           '索引载荷超过预算或截断')
    return raw

def _envelope(ix):
    raw=m.encode(ix)
    m.need(len(raw)<=MAX_BYTES,'私有索引超过 64 MiB')
    return MAGIC+zlib.compress(raw,6)

def _load_index(path,key,ns):
    ac.private_check(path)
    st=m.native(path).lstat()
    m.need(m.stat.S_ISREG(st.st_mode) and st.st_nlink==1 and not m.linked_stat(st),'缓存文件类型异常')
    m.need(32<st.st_size<=MAX_BYTES+1024,'索引大小异常')
    blob=m.rawfile(path)
    m.need(len(blob)>32,'索引大小异常')
    payload=blob[32:]
    m.need(hmac.compare_digest(blob[:32],hmac.digest(key,ns.encode()+payload,'sha256')),
           '本机读取索引校验失败')
    ix=m.load(_decompress(payload))
    m.need(isinstance(ix,dict) and ix.get('schema')==SCHEMA,'本机索引版本不一致')
    return ix

def _hex(value,length):
    return isinstance(value,str) and m.re.fullmatch('[0-9a-f]{%d}'%length,value) is not None

def _validate_shape(ix):
    sealed=ix.get('sealed')
    m.need(isinstance(sealed,list) and all(_hex(x,64) for x in sealed),'索引段列表异常')
    count=len(sealed)*ar.PART
    m.need(ix.get('sealed_count')==count,'索引边界异常')
    spans=ix.get('spans')
    m.need(isinstance(spans,list) and len(spans)==count*2,'索引行位置异常')
    body_spans=ix.get('body_spans')
    m.need(isinstance(body_spans,list) and len(body_spans)==count*2,'索引正文位置异常')
    retained=ix.get('retained')
    m.need(isinstance(retained,list) and len(retained)<=count,'索引保留集异常')
    counts=ix.get('counts')
    m.need(isinstance(counts,dict) and all(type(v) is int and v>=0 for v in counts.values())
           and sum(counts.values())==count,'索引计数异常')
    blocks=ix.get('blocks')
    m.need(isinstance(blocks,dict) and len(blocks)<=MAX_TERMS,'索引词项异常')
    ids=ix.get('ids'); reqs=ix.get('requests')
    m.need(isinstance(ids,list) and isinstance(reqs,list) and len(ids)==len(reqs)==count,
           '索引去重标识异常')
    dense=ix.get('dense'); tag_masks=ix.get('tag_masks')
    m.need(type(ix.get('dense_count')) is int and ix.get('dense_count')==count and
           isinstance(dense,dict) and len(dense)<=DENSE_LIMIT and
           isinstance(tag_masks,dict),
           '索引高频词表异常')
    sensitive=ix.get('sensitive')
    m.need(isinstance(sensitive,list),'索引敏感任务标识异常')
    latest=ix.get('sealed_latest')
    m.need(isinstance(latest,list),'索引任务位置异常')
    m.need(ix.get('sealed_head') is None or _hex(ix.get('sealed_head'),32),'索引链边界异常')
    m.need(_hex(ix.get('sealed_chain'),64),'索引链边界异常')
    m.need(ix.get('sealed_focus') is None or (isinstance(ix.get('sealed_focus'),str) and
           len(ix.get('sealed_focus'))==24),'索引焦点异常')
    m.need(type(ix.get('count')) is int and ix['count']>=count,'索引记录数异常')
    m.need(_hex(ix.get('head'),32) or ix.get('head') is None,'索引头部异常')
    m.need(_hex(ix.get('chain'),64),'索引链异常')

def _prefix_ok(ix,doc):
    k=len(ix['sealed'])
    return (k<=len(doc['segments']) and doc['segments'][:k]==ix['sealed'] and
            ix['sealed_count']<=doc['count'])

def _source_maps(ix):
    return ({x[0]:x[1] for x in ix['sealed_latest']}, ix.get('sealed_focus'))

def _add_words(p,words):
    for name,value in p.items():
        if name not in ('base','request'):
            text=c.normalize(c.display(value))
            m.need(len(text)<=131072,'单字段过大，请使用普通读取')
            words.update(gram_words(text))

def _put_block(postings,bits,words,block):
    bit=1<<block
    for word in words:
        postings[word]=postings.get(word,0)|bit
    words.clear()
    m.need(len(postings)<=MAX_TERMS,'索引词项过多，请使用普通读取')

def _final_blocks(postings,key):
    table={}
    for word,bits in postings.items():
        code=mark(key,word)
        table[code]=bits|table.get(code,0)
    return {k:format(v,'x') for k,v in table.items()}

def _dense_full(root,doc,sealed_count,key,dense_words,workspace=None):
    """Second build pass: exact record bitsets for a bounded top-128 word set."""
    dense_words=set(dense_words)
    if not dense_words:
        return {},{}
    nbytes=(sealed_count+7)//8
    masks={w:bytearray(nbytes) for w in dense_words}
    tags={}
    i=0
    for pi,raw in ar.checked_parts(root,doc):
        rows=m.load(raw)
        m.need(isinstance(rows,list) and len(rows)==ar.PART,'归档分段异常')
        for row in rows:
            body=row[1]
            d=json.loads(body.split('~~~json\n',1)[1].rsplit('\n~~~\n',1)[0])
            p=d['data']; tid=tag_id(key,wf.workspace_group(d,workspace))
            if tid not in tags:
                tags[tid]=bytearray(nbytes)
            byte=i>>3; bit=1<<(i&7)
            tags[tid][byte]|=bit
            present=set()
            for name,value in p.items():
                if name in ('base','request'):
                    continue
                text=c.normalize(c.display(value))
                m.need(len(text)<=131072,'单字段过大，请使用普通读取')
                for width in (1,2):
                    for pos in range(len(text)-width+1):
                        word=text[pos:pos+width]
                        if word in dense_words:
                            present.add(word)
            for word in present:
                masks[word][byte]|=bit
            i+=1
    m.need(i==sealed_count,'高频词构建行数不一致')
    dense={mark(key,w):format(int.from_bytes(buf,'little'),'x') for w,buf in masks.items()}
    tag_hex={tid:format(int.from_bytes(buf,'little'),'x') for tid,buf in tags.items()}
    return dense,tag_hex

def _retention(sealed_count,first,last,focus_rows,rules,change_tails,members,sensitive):
    needed=set(first.values())|set(last.values())|set(focus_rows.values())|set(rules)
    for rows in change_tails.values():
        needed.update(rows)
    for th in sensitive:
        needed.update(members.get(th,()))
    return sorted(i for i in needed if i<sealed_count)

def _make_index(doc,stamp,key,sealed,sealed_count,sealed_head,sealed_chain,
                sealed_latest,sealed_focus,retained,spans,body_spans,counts,blocks,sensitive,
                ids,reqs,prev,chain,dense,tag_masks):
    index=dict(schema=SCHEMA,stamp=stamp,count=doc['count'],head=prev,chain=chain,
               sealed=list(sealed),sealed_count=sealed_count,sealed_head=sealed_head,
               sealed_chain=sealed_chain,
               sealed_latest=[[k,v] for k,v in sorted(sealed_latest.items())],
               sealed_focus=sealed_focus,retained=retained,spans=spans,body_spans=body_spans,
               counts=counts,blocks=blocks,
               sensitive=sorted(sensitive),ids=sorted(ids),requests=sorted(reqs))
    index.update(dense=dense,tag_masks=tag_masks,dense_count=sealed_count)
    _validate_shape(index)
    return index

def _publish(root,private,key,ns,ix,stamp,workspace=None):
    payload=_envelope(ix)
    temp='write-'+os.urandom(16).hex()
    target=ns+'.cache'
    blob=hmac.digest(key,ns.encode()+payload,'sha256')+payload
    m.need(len(blob)<=MAX_BYTES+1024,'私有索引超过预算')
    m.create(private,temp,blob)
    try:
        stamp_ok(root,stamp)
        guard=(workspace or {}).get("_publish_guard")
        if guard:
            guard()
        m.replace_checked(private,temp,target)
        m.sync_dir(private)
        m.need(m.rawfile(m.safe(private,target))==blob,'缓存回读不一致')
    finally:
        if m.exists(m.safe(private,temp)):
            m.native(m.safe(private,temp)).unlink()

def _safe_manifest(root):
    doc,key=ar.manifest(root)
    return doc,key

def _tail_or_rows(root,doc,rows,*,start_n,prev,chain,key,old_ids,old_reqs,
                  old_sensitive,sealed_end,postings,counts,spans,block_start,
                  latest,focus,sensitive,ids,reqs,sensitive_transition_ok,
                  old_sensitive_set=None):
    """Validate decoded suffix rows starting at ``start_n`` (0-based)."""
    raise AssertionError("internal helper documented only; see Snapshot/build")

class Snapshot:
    """Ephemeral verified view over one committed state. No mutation API."""
    def __init__(self,root,folder,workspace=None):
        self.root=root
        doc,self.stamp=ar.manifest(root)
        private,self.key=ac.trust(root,folder)
        self.workspace=workspace
        ns=namespace(root,doc,self.key,workspace)
        path=m.safe(private,ns+'.cache')
        ix=_load_index(path,self.key,ns)
        _validate_shape(ix)
        self.doc=doc
        self.ix=ix
        loose=m.scan_loose(root,container=True)
        require_supported(root,doc,loose)
        self.loose=loose
        self.n=doc['count']
        self._sealed_count=ix['sealed_count']
        m.need(_prefix_ok(ix,doc),'索引前缀与当前提交不一致')
        if ix.get('stamp')!=self.stamp and self._sealed_count<REUSE_MIN:
            # Small projects gain less than the cost of mixing a cached prefix
            # with a changed tail. Preserve the 3.1.0 fallback contract here.
            raise ac.Unsupported('小项目保存后使用完整读取')
        if self.n-self._sealed_count>MAX_SUFFIX:
            raise ac.Unsupported('索引落后较多，请完整读取或显式重建')
        self.memo={}
        self.examined=0
        self._parts={}
        self._cache_bytes=0
        self._suffix=[]
        self._load_suffix(root,doc,private,ns)
        self._counts=dict(ix['counts'])
        for d in self._suffix:
            tid=tag_id(self.key,wf.workspace_group(d,self.workspace))
            self._counts[tid]=self._counts.get(tid,0)+1
        m.need(sum(self._counts.values())==self.n,'读取索引计数不完整')
        self.state=None

    def _remember_part(self,pi,raw):
        if pi in self._parts:
            return
        size=len(raw)
        while self._parts and self._cache_bytes+size>CACHE_LIMIT:
            old_i=next(iter(self._parts))
            self._cache_bytes-=len(self._parts.pop(old_i))
        if self._cache_bytes+size<=CACHE_LIMIT:
            self._parts[pi]=raw
            self._cache_bytes+=size

    def _part(self,pi):
        raw=self._parts.get(pi)
        if raw is None:
            raw=m.rawfile(m.safe(self.root,ar.part_path(self.doc['segments'][pi])))
            m.need(m.sha(raw)==self.doc['segments'][pi],'归档段指纹异常，停止操作')
            self._remember_part(pi,raw)
        return raw

    def _frame_bytes(self,i):
        block,slot=divmod(i,ar.PART)
        raw=self._part(block)
        spans=self.ix['spans']
        lo,hi=spans[2*i],spans[2*i+1]
        return raw[lo:hi]

    def _load_suffix(self,root,doc,private,ns):
        ix=self.ix; key=self.key
        k_old=len(ix['sealed'])
        boundary=self._sealed_count
        ids=ix['ids']; reqs=ix['requests']
        sensitive_set=set(ix['sensitive'])
        latest, focus_hash=_source_maps(ix)
        prev=ix['sealed_head']; chain=ix['sealed_chain']
        suffix=[]; seen_ids=set(); seen_reqs=set()
        by_part={}
        for n,i in enumerate(ix['retained']):
            by_part.setdefault(i//ar.PART,[]).append(i)
        n=boundary
        def check_d(d,index):
            nonlocal prev,chain,focus_hash
            p=d['data']; th=_task_id(key,p['task'])
            m.need(d['project']==doc['project'] and d['n']==index+1 and
                   d['prev']==prev and d['chain']==chain,
                   '索引边界后的记录链或项目不符合')
            it=_id_tag(key,d['id']); rt=_req_tag(key,p['request'])
            m.need(it not in seen_ids and rt not in seen_reqs and
                   not (bisect_left(ids,it)<len(ids) and ids[bisect_left(ids,it)]==it) and
                   not (bisect_left(reqs,rt)<len(reqs) and reqs[bisect_left(reqs,rt)]==rt),
                   '索引边界后出现重复记录或请求')
            seen_ids.add(it); seen_reqs.add(rt)
            latest[th]=d['n']-1
            if p.get('focus',True):
                focus_hash=th
            if _sensitive_row(d) and th not in sensitive_set:
                raise ac.Unsupported('边界后出现原索引未记录的敏感任务，请完整读取或显式重建')
            prev=d['id']; chain=m.sha(m.encode([chain,d['id'],d['hash']]))
            suffix.append(d)
        for pi,raw in ar.checked_parts(root,doc):
            self._remember_part(pi,raw)
            if pi<k_old:
                for i in by_part.get(pi,()):
                    lo,hi=ix['spans'][2*i],ix['spans'][2*i+1]
                    row=json.loads(raw[lo:hi])
                    d=ar.decode(row)
                    m.need(d['n']==i+1 and d['project']==doc['project'],'索引指针与原记录不一致')
                    self.memo[i]=d
                continue
            rows=m.load(raw)
            m.need(isinstance(rows,list) and len(rows)==ar.PART,'归档段记录数异常')
            for row in rows:
                d=ar.decode(row)
                check_d(d,n); n+=1
        for row in doc['tail']:
            d=ar.decode(row)
            check_d(d,n); n+=1
        m.need(n==self.n and prev==doc['head'] and chain==doc['chain'],'索引末端不完整')
        want_latest={_task_id(key,t):v for t,v in doc['latest'].items()}
        want_focus=_task_id(key,doc['focus']) if doc['focus'] is not None else None
        m.need(latest==want_latest and focus_hash==want_focus,'任务快照或焦点与索引不一致')
        stamp_ok(root,self.stamp)
        for d in suffix:
            self.memo[d['n']-1]=d
        self._suffix=suffix

    def frame(self,i):
        if i>=self._sealed_count:
            return ar.frame(self.memo[i])
        raw=self._frame_bytes(i)
        return json.loads(raw)

    def row(self,i):
        if i not in self.memo:
            d=ar.decode(self.frame(i))
            m.need(d['n']==i+1 and d['project']==self.doc['project'],'索引指针与原记录不一致')
            self.memo[i]=d
        return self.memo[i]

    def projected(self):
        if self.state is None:
            rows=[self.memo[i] for i in sorted(self.ix['retained'])]
            rows.extend(self._suffix)
            rows.sort(key=lambda d:d['n'])
            doc=self.doc
            s=dict(self.loose,project=doc['project'],head=doc['head'],chain=doc['chain'],
                   base=m.sha(m.encode([str(self.root),self.stamp,[]])),records=rows,
                   packed=self.stamp,max_number=self.n,_count=self.n)
            self.state=s
        return self.state

    def visible_count(self,workspace):
        counts=self._counts
        return counts.get('-',0)+counts.get(tag_id(self.key,workspace),0)

    def candidates(self,terms):
        if not self._sealed_count:
            return
        mask=(1<<(self._sealed_count//GROUP))-1
        for term in terms:
            width=4 if len(term)>=4 else min(2,len(term))
            for start in range(len(term)-width+1):
                code=mark(self.key,term[start:start+width])
                mask &= int(self.ix['blocks'].get(code,'0'),16)
                if not mask:
                    return
        while mask:
            pos=mask.bit_length()-1
            mask ^= 1<<pos
            yield from range(min(self._sealed_count,(pos+1)*GROUP)-1,pos*GROUP-1,-1)

    def search(self,args,tag):
        terms=c.keywords(args.query)
        literal=all(_cjk_only(t) for t in terms)
        dense_mask=None
        if args.task is None and self.ix.get('dense_count')==self._sealed_count:
            dm=(1<<self._sealed_count)-1
            for term in terms:
                value=self.ix['dense'].get(mark(self.key,term))
                if value is None:
                    dm=None; break
                dm &= int(value,16)
            if dm is not None:
                if not args.all_branches:
                    tags=self.ix['tag_masks']
                    dm &= int(tags.get('-','0'),16)|int(tags.get(tag_id(self.key,tag),'0'),16)
                dense_mask=dm
        rows=[]
        total=0
        def consider(i,d):
            nonlocal total
            self.examined+=1
            if not args.all_branches and wf.workspace_group(d,self.workspace) not in (None,tag):
                return
            if args.task and d['data']['task']!=args.task:
                return
            hit=literal and _literal_hits(d['data'],terms)
            match=None
            if not hit:
                match=c.match_fields(d['data'],terms)
                if not match:
                    return
            if True:
                total+=1
                if args.start<=total<args.start+args.limit:
                    if match is None:
                        match=c.match_fields(d['data'],terms)
                        m.need(match is not None,'索引搜索命中不一致')
                    rows.append(c.search_item(self.row(i),match,terms[0]))
        for i in range(self.n-1,self._sealed_count-1,-1):
            consider(i,self.memo[i])
        if dense_mask is not None:
            while dense_mask:
                i=dense_mask.bit_length()-1
                dense_mask ^= 1<<i
                self.examined+=1
                total+=1
                if args.start<=total<args.start+args.limit:
                    d=self.row(i)
                    match=c.match_fields(d['data'],terms)
                    m.need(match is not None,'索引高频词命中不一致')
                    rows.append(c.search_item(d,match,terms[0]))
            end=args.start+len(rows)
            return dict(items=rows,total=total,next=end if end<=total else None,unconfirmed=0,issues=[])
        for i in self.candidates(terms):
            if i>=self._sealed_count:
                continue
            d=self.memo.get(i)
            if d is None:
                raw=self._part(i//ar.PART)
                bs,be=self.ix['body_spans'][2*i],self.ix['body_spans'][2*i+1]
                body=json.loads(raw[bs:be])
                d=json.loads(body.split('~~~json\n',1)[1].rsplit('\n~~~\n',1)[0])
                if self.workspace and self.workspace.get('bindings'):
                    d['hash']=m.sha(body.encode('utf8'))
            consider(i,d)
        end=args.start+len(rows)
        return dict(items=rows,total=total,next=end if end<=total else None,unconfirmed=0,issues=[])

# ---------------------------------------------------------------------------
# Explicit builder. It verifies every current byte before publishing an index.

def _build_full(root,doc,stamp,loose,private,key,ns,stamp_check=True,workspace=None):
    sealed_count=len(doc['segments'])*ar.PART
    m.need(doc['count']>=sealed_count,'归档清单计数异常')
    prev=ix_head=None
    chain='0'*64
    latest={}; focus=[None]
    n=0
    spans=[]; body_spans=[]; postings={}; counts={}; words=set(); block=0
    first={}; last={}; focus_rows={}; rules=set(); change_tails={}; last_changes={}
    members={}; sensitive=set()
    ids=[]; reqs=[]
    seen_ids=set(); seen_reqs=set()
    def meta(d,i):
        p=d['data']; tag=wf.workspace_group(d,workspace); th=_task_id(key,p['task'])
        keyrow=(tag,th)
        if keyrow not in first:
            first[keyrow]=i
        last[keyrow]=i
        if p.get('focus',True):
            focus_rows[tag]=i
            focus[0]=th
        if p.get('rules'):
            rules.add(i)
        changes=change_tails.setdefault(keyrow,deque(maxlen=4))
        if last_changes.get(keyrow)!=p['change']:
            changes.append(i); last_changes[keyrow]=p['change']
        members.setdefault(th,[]).append(i)
        if _sensitive_row(d):
            sensitive.add(th)
        tid=tag_id(key,tag); counts[tid]=counts.get(tid,0)+1
        words_ok=True
        _add_words(p,words)
    def block_done(i):
        nonlocal block
        _put_block(postings,0,words,block); block+=1
    for pi,raw in ar.checked_parts(root,doc):
        rows=m.load(raw)
        m.need(isinstance(rows,list) and len(rows)==ar.PART and raw.startswith(b'[') and raw.endswith(b']'),
               '归档分段异常')
        off=1
        for seq,row in enumerate(rows):
            encoded=m.encode(row)
            end=off+len(encoded)
            expected=b']' if seq+1==ar.PART else b','
            m.need(raw.startswith(encoded,off) and raw[end:end+1]==expected,'分段编码非标准，请使用普通读取')
            spans.extend((off,end)); off=end+1
            bs,be=_body_span(encoded); body_spans.extend((off-1-len(encoded)+bs,off-1-len(encoded)+be))
            d=ar.decode(row)
            i=n; p=d['data']; th=_task_id(key,p['task'])
            m.need(d['project']==doc['project'] and d['n']==i+1 and d['prev']==prev and d['chain']==chain,
                   '归档项目、顺序、前序链或请求异常')
            it=_id_tag(key,d['id']); rt=_req_tag(key,p['request'])
            m.need(it not in seen_ids and rt not in seen_reqs,'归档记录或请求重复')
            seen_ids.add(it); seen_reqs.add(rt); ids.append(it); reqs.append(rt)
            latest[th]=d['n']-1
            meta(d,i)
            if (i+1)%GROUP==0:
                block_done(i)
            prev=d['id']; chain=m.sha(m.encode([chain,d['id'],d['hash']]))
            n+=1
        m.need(off==len(raw),'索引行偏移不一致')
    m.need(n==sealed_count,'归档段记录数异常')
    sealed_head,sealed_chain=prev,chain
    sealed_latest=dict(latest)
    sealed_focus=focus[0]
    for row in doc['tail']:
        d=ar.decode(row); p=d['data']; th=_task_id(key,p['task'])
        m.need(d['project']==doc['project'] and d['n']==n+1 and d['prev']==prev and d['chain']==chain,
               '尾段记录链、项目或编号异常')
        it=_id_tag(key,d['id']); rt=_req_tag(key,p['request'])
        m.need(it not in seen_ids and rt not in seen_reqs,'尾段记录或请求重复')
        seen_ids.add(it); seen_reqs.add(rt)
        latest[th]=d['n']-1
        if p.get('focus',True):
            focus[0]=th
        if _sensitive_row(d):
            sensitive.add(th)
        prev=d['id']; chain=m.sha(m.encode([chain,d['id'],d['hash']]))
        n+=1
    m.need(n==doc['count'] and prev==doc['head'] and chain==doc['chain'],'归档尾部不完整')
    m.need(latest=={_task_id(key,t):v for t,v in doc['latest'].items()} and
           focus[0]==(_task_id(key,doc['focus']) if doc['focus'] is not None else None),
           '任务快照或焦点不一致')
    m.need(len(spans)==sealed_count*2 and len(ids)==sealed_count,'索引行数不一致')
    retained=_retention(sealed_count,first,last,focus_rows,rules,change_tails,members,sensitive)
    # int.bit_count() exists from Python 3.10. Keep the same non-negative
    # population counts and ranking on the declared Python 3.9 minimum.
    ranked=sorted(((popcount(bits),word) for word,bits in postings.items() if len(word)<=2),
                  key=lambda item:(-item[0],item[1]))
    dense_words=[word for _,word in ranked[:DENSE_LIMIT]]
    dense,tag_masks=_dense_full(root,doc,sealed_count,key,dense_words,workspace)
    index=_make_index(doc,stamp,key,doc['segments'],sealed_count,sealed_head,sealed_chain,
                      sealed_latest,sealed_focus,retained,spans,body_spans,counts,_final_blocks(postings,key),sensitive,
                      ids,reqs,prev,chain,dense,tag_masks)
    if stamp_check:
        stamp_ok(root,stamp)
    _publish(root,private,key,ns,index,stamp,workspace)
    return dict(records=doc['count'],retained=len(retained),bytes=m.native(m.safe(private,ns+'.cache')).stat().st_size,
                head=doc['head'],index_only=True,project_id=doc['project'],sealed=sealed_count)

def _build_incremental(root,doc,stamp,loose,private,key,ns,ix,workspace=None):
    k_old=len(ix['sealed'])
    boundary=ix['sealed_count']
    sealed_end=len(doc['segments'])*ar.PART
    m.need(boundary<=sealed_end<=doc['count'] and ix['count']<=doc['count'],
           '旧索引不是当前记录的可复用前缀')
    if boundary==0 and sealed_end>0:
        # An index built before any segment was sealed has an empty dense word
        # table; incremental updates could never fill it. Rebuild completely.
        raise ac.Unsupported('早期索引缺少高频词位图，请完整重建')
    spans=list(ix['spans']); body_spans=list(ix['body_spans'])
    retained=set(ix['retained'])
    counts=dict(ix['counts'])
    sensitive=set(ix['sensitive'])
    ids=set(ix['ids']); reqs=set(ix['requests'])
    latest=dict(ix['sealed_latest']); focus_hash=ix['sealed_focus']
    blocks={code:int(bits,16) for code,bits in ix['blocks'].items()}
    dense_int={code:int(bits,16) for code,bits in ix['dense'].items()}
    tag_int={tid:int(bits,16) for tid,bits in ix['tag_masks'].items()}
    new_postings={}; words=set(); block=boundary//GROUP
    new_first={}; new_last={}; new_focus={}; new_rules=set(); new_changes={}
    new_last_change={}; seen_keys=set(); old_sensitive_rows=set()
    retained_by_part={}
    for idx in sorted(ix['retained']):
        m.need(0<=idx<boundary,'索引保留集越界')
        retained_by_part.setdefault(idx//ar.PART,[]).append(idx)
    prev=ix['sealed_head']; chain=ix['sealed_chain']; n=boundary
    for pi,raw in ar.checked_parts(root,doc):
        if pi<k_old:
            # Restore exact per-(tag, task) change tails and last_change from
            # already-verified retained rows across the old sealed prefix.
            for idx in retained_by_part.get(pi,()):
                lo,hi=ix['spans'][2*idx],ix['spans'][2*idx+1]
                d=ar.decode(json.loads(raw[lo:hi]))
                m.need(d['n']==idx+1 and d['project']==doc['project'],'索引边界记录不一致')
                p=d['data']; tag=wf.workspace_group(d,workspace); th=_task_id(key,p['task'])
                keyrow=(tag,th)
                seen_keys.add(keyrow)
                changes=new_changes.setdefault(keyrow,deque(maxlen=4))
                if new_last_change.get(keyrow)!=p['change']:
                    changes.append(idx); new_last_change[keyrow]=p['change']
            continue
        rows=m.load(raw)
        m.need(isinstance(rows,list) and len(rows)==ar.PART and raw.startswith(b'[') and raw.endswith(b']'),
               '归档分段异常')
        off=1
        for seq,row in enumerate(rows):
            encoded=m.encode(row)
            end=off+len(encoded)
            expected=b']' if seq+1==ar.PART else b','
            m.need(raw.startswith(encoded,off) and raw[end:end+1]==expected,'分段编码非标准，请使用普通读取')
            spans.extend((off,end)); off=end+1
            bs,be=_body_span(encoded); body_spans.extend((off-1-len(encoded)+bs,off-1-len(encoded)+be))
            d=ar.decode(row); i=n; p=d['data']; th=_task_id(key,p['task'])
            m.need(d['project']==doc['project'] and d['n']==i+1 and d['prev']==prev and d['chain']==chain,
                   '新增段项目、顺序、前序链或编号异常')
            it=_id_tag(key,d['id']); rt=_req_tag(key,p['request'])
            m.need(it not in ids and rt not in reqs,'新增段出现重复记录或请求 ID')
            ids.add(it); reqs.add(rt)
            latest[th]=i
            if p.get('focus',True):
                focus_hash=th
            if _sensitive_row(d) and th not in sensitive:
                raise ac.Unsupported('新增封存段引入原索引未覆盖的敏感任务，请完整重建')
            tag=wf.workspace_group(d,workspace); keyrow=(tag,th)
            tid=tag_id(key,tag); counts[tid]=counts.get(tid,0)+1
            if keyrow not in seen_keys:
                new_first.setdefault(keyrow,i)
            new_last[keyrow]=i
            if p.get('focus',True):
                new_focus[tag]=i
            if p.get('rules'):
                new_rules.add(i)
            changes=new_changes.setdefault(keyrow,deque(maxlen=4))
            if new_last_change.get(keyrow)!=p['change']:
                changes.append(i); new_last_change[keyrow]=p['change']
            if th in sensitive:
                old_sensitive_rows.add(i)
            row_words=set(); _add_words(p,row_words); words.update(row_words)
            tag_int[tid]=tag_int.get(tid,0)|(1<<i)
            if dense_int:
                for word in row_words:
                    if len(word)<=2:
                        code=mark(key,word)
                        if code in dense_int:
                            dense_int[code]|=1<<i
            if (i+1)%GROUP==0:
                _put_block(new_postings,0,words,block); block+=1
            prev=d['id']; chain=m.sha(m.encode([chain,d['id'],d['hash']]))
            n+=1
        m.need(off==len(raw),'索引行偏移不一致')
    m.need(n==sealed_end and len(spans)==sealed_end*2 and len(body_spans)==sealed_end*2,
           '新增封存段行数或偏移不一致')
    needed=set(new_first.values())|set(new_last.values())|set(new_focus.values())|new_rules|old_sensitive_rows
    for rows in new_changes.values():
        needed.update(rows)
    retained.update(needed)
    sealed_head,sealed_chain=prev,chain
    sealed_latest=dict(latest); sealed_focus=focus_hash
    tail_ids=set(); tail_reqs=set()
    for row in doc['tail']:
        d=ar.decode(row); p=d['data']; th=_task_id(key,p['task'])
        m.need(d['project']==doc['project'] and d['n']==n+1 and d['prev']==prev and d['chain']==chain,
               '尾段记录链、项目或编号异常')
        it=_id_tag(key,d['id']); rt=_req_tag(key,p['request'])
        m.need(it not in ids and rt not in reqs and it not in tail_ids and rt not in tail_reqs,
               '尾段出现重复记录或请求 ID')
        tail_ids.add(it); tail_reqs.add(rt)
        latest[th]=n
        if p.get('focus',True):
            focus_hash=th
        if _sensitive_row(d) and th not in sensitive:
            raise ac.Unsupported('尾段引入原索引未覆盖的敏感任务，请完整重建')
        prev=d['id']; chain=m.sha(m.encode([chain,d['id'],d['hash']]))
        n+=1
    m.need(n==doc['count'] and prev==doc['head'] and chain==doc['chain'],'归档尾部不完整')
    m.need(latest=={_task_id(key,t):v for t,v in doc['latest'].items()} and
           focus_hash==(_task_id(key,doc['focus']) if doc['focus'] is not None else None),
           '任务快照或焦点不一致')
    m.need(len(ids)==sealed_end and len(reqs)==sealed_end,'索引去重标识数量不一致')
    for word,bits in new_postings.items():
        code=mark(key,word)
        blocks[code]=blocks.get(code,0)|bits
    m.need(len(blocks)<=MAX_TERMS,'索引词项超过预算')
    blocks_json={code:format(bits,'x') for code,bits in blocks.items()}
    dense_hex={code:format(bits,'x') for code,bits in dense_int.items()}
    tag_hex={tid:format(bits,'x') for tid,bits in tag_int.items()}
    index=_make_index(doc,stamp,key,doc['segments'],sealed_end,sealed_head,sealed_chain,
                      sealed_latest,sealed_focus,sorted(retained),spans,body_spans,counts,blocks_json,sensitive,
                      sorted(ids),sorted(reqs),prev,chain,dense_hex,tag_hex)
    stamp_ok(root,stamp)
    _publish(root,private,key,ns,index,stamp,workspace)
    return dict(records=doc['count'],retained=len(retained),
                bytes=m.native(m.safe(private,ns+'.cache')).stat().st_size,head=doc['head'],
                index_only=True,project_id=doc['project'],sealed=sealed_end,updated_prefix=True)

def build(root,folder,workspace=None):
    m.need(m.packed(root),'仅分段项目支持私有读取索引，散档仍可正常查询')
    doc,stamp=_safe_manifest(root)
    loose=m.scan_loose(root,container=True)
    require_supported(root,doc,loose)
    private,key=ac.trust(root,folder,create=True)
    ns=namespace(root,doc,key,workspace)
    old=None
    try:
        old=_load_index(m.safe(private,ns+'.cache'),key,ns)
        _validate_shape(old)
    except (OSError,m.Stop,ValueError,KeyError,TypeError,IndexError,zlib.error):
        old=None
    if old is not None and _prefix_ok(old,doc) and ix_compatible(old):
        try:
            return _build_incremental(root,doc,stamp,loose,private,key,ns,old,workspace)
        except ac.Unsupported:
            pass
    return _build_full(root,doc,stamp,loose,private,key,ns,workspace=workspace)


def ix_compatible(ix):
    return isinstance(ix,dict) and ix.get('schema')==SCHEMA
