"""Project-local projections over confirmed events. No additional source of truth."""
import json
import unicodedata
import memory as m

# Only these historical fields should follow a task. Never replay arbitrary details.
FIELDS = {'原始需求','用户要求','关键要求','硬性要求','用户原话','用户限制','约束','限制条件',
          '验收标准','已否决','否决原因','失败尝试','项目背景','原始要求','原始约束',
          'requirements','original_request','constraints','rejected','acceptance_criteria'}
RESOLVED = '已整理原始要求'

def check_resolution(p,records):
    data=p.get('details',{})
    if RESOLVED not in data:
        return
    note=data[RESOLVED]
    m.need(isinstance(note,dict) and set(note)=={'截至','依据'} and m.valid_text(note['依据']),
           '整理历史需要截至记录和依据')
    prev=next((x for x in reversed(records) if x['data']['task']==p['task']),None)
    m.need(prev and note['截至']==m.wf.ref(prev) and p.get('rules'),
           '需核对该任务最近记录，逐条登记保留、替换或撤销的规则')
    m.need(any(r['scope']=='task' and (r.get('kind','requirement') in ('requirement','decision','fact','correction')
                                       or r.get('value') is None)
               for r in p['rules']),'整理原始要求需要任务级规则或撤销记录')

def traces(records,target,version):
    items={}
    resolved=None
    recent=[]
    last_change=None
    previous=None
    for d in records:
        p=d['data']
        if p['task']!=target:
            continue
        details=p.get('details',{})
        src=m.wf.ref(d)
        # Older arbitrary notes never constitute a resolution event.
        if m.supports(d,(1,6,0)) and RESOLVED in details:
            check_resolution(p,[previous] if previous else [])
            items.clear()
            resolved=dict(record=src,**details[RESOLVED])
        previous=d
        for key,value in details.items():
            if key not in FIELDS or value in (None,'',[],{}):
                continue
            scope=m.wf.opt(d).get('version')
            ident=(key,m.sha(m.encode(value)),scope)
            items[ident]=dict(field=key,value=value,record=src,version=scope,
                              other_version=bool(scope and scope!=version))
        if last_change!=p['change']:
            last_change=p['change']
            recent.append(dict(record=src,change=m.wf.short(p['change'],140)))
    return dict(requirement_sources=list(items.values())[::-1],last_consolidation=resolved,
                recent_changes=recent[-3:][::-1])

def display(v):
    return v if isinstance(v,str) else json.dumps(v,ensure_ascii=False,separators=(',',':'))

def enrich(out,v,full):
    notes=v['requirement_sources']
    if notes:
        out['source_count']=len(notes)
        out['sources_to_check']=[]
        out['source_notice']='原话与历史线索，先对照当前规则、版本与修订，不自动生效。'
        for x in notes[:6 if full else 3]:
            val=display(x['value'])
            row=dict(x,value=m.wf.short(val,180))
            if len(val)>180:
                out['read_more']=True
            if len(m.encode(row))>1600:
                break
            out['sources_to_check'].append(row)
        if len(out['sources_to_check'])<len(notes):
            out['read_more']=True
    if full:
        out['recent_changes']=v['recent_changes']
    if v['last_consolidation']:
        info=v['last_consolidation']
        out['last_consolidation']=dict(info,依据=m.wf.short(info['依据'],160))
        if len(info['依据'])>160:
            out['read_more']=True
    if v['selected_record']:
        p=v['selected_record']['data']
        if any(len(p[k])>(230 if full else 128) for k in
               (['goal','checkpoint','next','remaining','verify','done'] if full else ['goal','checkpoint','next'])):
            out['read_more']=True
        if full and (len(v['selected_record']['files'])>10 or len(v['artifact_changes'])>3 or
                     any(len(k)>80 for k in v['selected_record']['files'])):
            out['read_more']=True

def resume(v):
    out=m.wf.concise(v,True)
    d=v['selected_record']
    if d:
        # All summaries use the same next-step filter in concise().
        extra=[k for k in d['data'].get('details',{})
               if k not in FIELDS|{'awm13',RESOLVED,'stages_v1','v3_workspace','阶段复用'}]
        if extra:
            out['additional_fields']=[m.wf.short(k,45) for k in extra[:8]]
            out['read_more']=True
        box=m.wf.opt(d)
        if v.get('acceptance_history'):
            out['acceptance_history']=m.wf.short(display(v['acceptance_history']),320)
            if len(display(v['acceptance_history']))>320:
                out['read_more']=True
        for k in ('deadline','expiry','version','missing','acceptance'):
            if box.get(k):
                out[k]=m.wf.short(display(box[k]),220)
                if len(display(box[k]))>220:
                    out['read_more']=True
        if v['reference_only'] or v['version_candidates']:
            out['read_more']=True
        if any(len(str(box.get(k,'')))>90 for k in ('criteria','waiting')) or len(box.get('depends',{}))>8:
            out['read_more']=True
    if out.get('read_more'):
        out['follow_up']='用 context 按需补读 checkpoint / rules / sources / files / notes / other 或查 status。'
    if v['stages']:
        import stages
        out['stages']=stages.highlight(v['stages'],not v['issues'] and d['data']['status'] in stages.OPEN)
    # Trim bulky optional sections before giving up on the full resume shape,
    # also for tasks that have no stages at all.
    if len(m.encode(out).decode())>5000:
        for key in ('tasks','recent_changes','sources_to_check','reference_only','files','rules'):
            out.pop(key,None)
            out['read_more']=True
            if len(m.encode(out).decode())<=5000:
                break
    if len(m.encode(out).decode())>5000:
        out={k:out[k] for k in ('skill','format','project','base','records','focus','selected','check','unconfirmed','task_count','rule_count')}
        out.update(read_more=True,follow_up='用 context 分页核对断点、阶段、规则和依据，先检查 status 异常。')
    return out

def minimal(out):
    if not out.get('current'):
        return out
    keys=('skill','project','base','as_of','selected','current','issues','warnings','review_required',
          'unconfirmed','withheld_count','check','resume_hint','stages','match','read_more','rule_count',
          'conflicts','waiting','criteria','expiry','deadline','version','file_changes','missing',
          'truncated_counts','version_candidates')
    result={k:out[k] for k in keys if k in out and out[k] not in ('',None)}
    result['rules']=out.get('rules',[])[:4]
    if (out.get('sources_to_check') or out.get('reference_count') or out.get('depends')
            or out.get('inputs_and_outputs') or out.get('acceptance_history') or out.get('acceptance') or out.get('legacy_count')
            or out.get('rule_count',0)>len(result['rules']) or out.get('read_more')):
        result.update(read_more=True,follow_up='执行同任务完整 resume，核对规则、原件和异常后再推进。')
    return result

def normalize(s):
    if s.isascii():
        return s.lower()
    return unicodedata.normalize('NFKC',s.casefold())

def keywords(query):
    terms=normalize(query or '').split()
    m.need(terms and len(terms)<=12 and len(query)<=256,'用 --query 给出 1 至 12 个关键词')
    return terms

def locate(root,s,a):
    """An explicit name never falls through to an unrelated focus."""
    terms=keywords(a.query)
    hits=[]
    candidates=m.wf.latest(s)
    if a.for_version:
        candidates={x['data']['task']:x for x in m.wf.history(s)
                    if m.wf.opt(x).get('version')==a.for_version}
    for task,d in candidates.items():
        p=d['data']
        box=m.wf.opt(d)
        names=[p['title'],*d['files'],*box.get('aliases',[]),*box.get('tags',[])]
        matched=[n for n in names if all(t in normalize(n) for t in terms)]
        if terms==[normalize(task)]:
            matched.insert(0,task)
        if matched:
            hits.append(dict(task=task,title=m.wf.short(p['title'],70),status=p['status'],
                             record=m.wf.ref(d),matched=m.wf.short(matched[0],100)))
    if len(hits)==1:
        out=resume(m.wf.overview(root,s,hits[0]['task'],a.for_version))
        if a.for_version:
            hit=out.get('current')
            if hit:
                out['match']={k:hit[k] for k in ('id','title','status','record')}
        else:
            out['match']=hits[0]
        return out
    issue='有多个匹配任务，请核对名称或文件' if hits else '没有匹配任务，请核对项目、原名或历史'
    problems=[issue,*s['issues']]
    if not m.reviewed(s):
        problems.append('旧档需全文核对')
    if s['pending']:
        problems.append('未回执及后续记录未用于定位')
    return dict(m.wf.paged(hits,a),selected=None,current=None,unconfirmed=len(s['pending']),
                issues=problems,legacy_count=len(s['legacy']),gaps=s['gaps'],
                resume_hint='只读定位，未选中任务。不要改做默认任务。')

def decision_matches(rows,query):
    # Compute supersession first. Include revisions even if the old value disappeared.
    terms=keywords(query)
    def group(r):
        owner=None if r['scope']=='project' else r['task']
        return (owner,r['scope'],r['key'],r.get('until'),r['record'] if r['scope']=='once' else None)
    def matches(r):
        fields=[normalize(str(r[k])) for k in ('key','value','source','reason','until') if r.get(k)]
        return all(any(t in f for f in fields) for t in terms)
    groups={group(r) for r in rows if matches(r)}
    return [r for r in rows if group(r) in groups]

def match_fields(p,terms):
    first=None
    remaining=set(terms) if len(terms)>1 else None
    for key,value in p.items():
        if key in ('base','request'):
            continue
        text=normalize(display(value))
        if first is None and terms[0] in text:
            first=(key,text)
            if remaining is None:
                return first
        if remaining is not None:
            remaining={t for t in remaining if t not in text}
            if not remaining:
                return first

def search_item(d,match,term):
    key,text=match
    pos=text.index(term)
    return dict(record=m.wf.ref(d),task=d['data']['task'],time=d['time'],field=key,
                excerpt=text[max(0,pos-45):pos+100],path=d['path'],sha256=d['hash'])

def search(s,a):
    terms=keywords(a.query)
    results=[]
    total=0
    for d in reversed(m.wf.history(s)):
        p=d['data']
        if a.task and p['task']!=a.task:
            continue
        match=match_fields(p,terms)
        if not match:
            continue
        total+=1
        if a.start<=total<a.start+a.limit:
            results.append(search_item(d,match,terms[0]))
    end=a.start+len(results)
    return dict(items=results,total=total,next=end if end<=total else None,unconfirmed=len(s['pending']),issues=s['issues'],
                note='仅搜索已核验记录。片段经大小写和全半角归一化，仅供定位，需核对原文、版本和当前决定。')
