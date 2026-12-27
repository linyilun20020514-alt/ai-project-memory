"""Read models, write policy and diagnostics for format 3. No network, no implicit writes."""
from collections import Counter
from datetime import date
from functools import lru_cache
from pathlib import Path
import re
import memory as m
import continuity as c
import stages

ACTIONS=['peek','lessons','context','card','resume','search','prepare','capture','brief','digest','pending','decisions','check','diagnose',
         'doctor','snapshot','handoff','lookup','timeline']
MISSING={'继续优化','待定','同上','后续再说','继续','下一步','稍后处理','未知','待补充','待填写'}
DONE={'已取消','已完成'}
LEVELS={'轻量','标准','完整','紧急'}
EXTRA={'level','inputs','outputs','depends','waiting','criteria','acceptance','missing','retired',
       'aliases','tags','rechecked','version','expiry','notes','deadline','basis','decided_by'}
# One mask table for workflow and memory (compared casefold-insensitively).
MASK=m.MASK_VALUES
SEP=r'["\x27]?(?:\s*(?:设置为|改成|改为|是(?!否)|为|等于|如下[：:]?|is\b|[:=：#])\s*|\s+)[“‘「"\x27]*'
VALUE=r'([^\s,，。；;”」\\\x22\x27}\]]+)'
_BOUND=r'(?<![A-Za-z0-9_])'
# Source patterns for the four heavy Unicode regexes. They are compiled lazily
# (below) so read-only startup paths never pay for compiling them.
_PERSONAL=r'(?i)(?:账号|账户|店铺|(?:用户|客户|买家|卖家)(?=[ _-]*(?:id|编号|名称|名|号码))|' \
    +_BOUND+r'(?:user|customer)(?=[ _-]*(?:id|编号|名称|名|号码))|' \
    r'手机号|手机|电话|身份证|旺旺|万相台|'+_BOUND+r'account|'+_BOUND+r'shop)' \
    r'[ _-]*(?:id|编号|名称|名|号码)?'+SEP+VALUE
_CONTACT=r'(?i)(?<!\d)1[3-9](?:[ -]?\d){9}(?!\d)|[\w.+%-]+@[\w.-]+\.[a-z]{2,}'
_TIME_UNITS=r'(?:个小时|小时|分钟|秒钟?|毫秒|ms\b|s\b|天|周|个月|工时|min\b|h\b|轮|次|步|个?阶段)'
_MONEY=(r'(?i)('+_BOUND+r'GMV|'+_BOUND+r'ROI|推广花费|退款金额|成交额|销售额|广告费|客单价|花费)'
        r'["\s]*[:=：]?["\s￥¥]*[-+]?\d+(?:\.\d+)?'
        r'(?:\s*('+_TIME_UNITS+r'))?(?:\s*(年|月|日|表|版|方案|个)(?!(?:\s*(?:[均度亿万元块千百化]|预算))))?')
_NATURAL_SECRET=r'(?i)(?:密码|口令|密钥|令牌|验证码|(?:付款|支付|登录|访问)凭[证据]|私钥|' \
    +_BOUND+r'(?:password|passwd|api[ _-]?key|access[ _-]?token|client[ _-]?secret|' \
    r'private[ _-]?key|secret(?:[ _-]?key)?|token)\b)'+SEP+VALUE
@lru_cache(maxsize=1)
def _regexes():
    """Compile the heavy Unicode patterns once, on first write-path use only."""
    return (re.compile(_PERSONAL),re.compile(_CONTACT),re.compile(_MONEY),re.compile(_NATURAL_SECRET))

def __getattr__(name):
    # Backwards-compatible lazy regex attributes (PERSONAL/CONTACT/MONEY/NATURAL_SECRET).
    if name in ('PERSONAL','CONTACT','MONEY','NATURAL_SECRET'):
        idx=('PERSONAL','CONTACT','MONEY','NATURAL_SECRET').index(name)
        return _regexes()[idx]
    raise AttributeError('module workflow has no attribute '+name)
_URL_CRED=re.compile(r'(?i)(?:https?|ftp)://[^\s/:@"]+:[^\s/@"]+@')
# 32/40/64 hex: 40-character Git commit ids must never reach the phone regex.
_FP=re.compile(r'(?i)(?<![a-z0-9])[a-f0-9]{32}(?:[a-f0-9]{8}|[a-f0-9]{32})?(?![a-z0-9])')
_EMPTY_SECRET=re.compile(r'空的?|空时(?:请)?(?:重置|提示|报错|拒绝登录)|必填(?:项|字段)?')
_EXPLICIT_SEP=re.compile(r'(?i)(?:设置为|改成|改为|是|为|等于|如下|\bis\b|[:=：#“‘「"\x27])')
# Technical collocations that bare-space SEP would read as "keyword value" without being secrets.
_SECRET_PHRASES=re.compile(
    r'(?i)(?:消耗(?:量|率|统计|分析|优化|控制)?|用量(?:统计|分析|上限|限制)?|使用(?:量|率|情况|统计|限制)?|'
    r'预算(?:控制|上限|分配)?|成本(?:分析|优化|控制)?|计费(?:方式|规则|统计)?|统计(?:结果|口径|表)?|'
    r'优化(?:方案|策略|建议)?|节省(?:比例|方案)?|限制(?:条件|规则|值)?|上限|长度|数量|额度|计数|清理|回收|'
    r'过期(?:时间|策略|处理|提醒|检测)?|刷新(?:机制|策略|频率)?|轮换(?:周期|策略)?|校验(?:规则|逻辑|失败)?|'
    r'配置(?:项|文件|说明)?|管理|重置|策略|机制|说明|文档|规范|字段|参数|名称|类型|格式|大小|分布|'
    r'reset|resets|resetting|expire[sd]?|expir(?:y|ation)|refresh(?:ed|ing)?|rotat(?:e[sd]?|ing|ion)|'
    r'usage|limits?|budgets?|counts?|costs?|consumption|quotas?|polic(?:y|ies)|length|size|'
    r'config|check|validation|manager|management|field|param|type|format|spec|docs?)')
# Common domain nouns after an account keyword + bare space ("店铺 视觉规范").
_ACCOUNT_PHRASES=frozenset(('视觉规范','视觉','规范','设计','管理','运营','体验','风格','模板','页面','列表',
                            '数据','分析','报表','适配','端适配','端','版','截图','界面','布局'))
_MASK_CASEFOLD=frozenset(x.casefold() for x in MASK)

def _leaves(value,prefix=''):
    """Yield (field_path, leaf_text) pairs; object keys are never glued to values."""
    if isinstance(value,dict):
        for k,v in value.items():
            yield from _leaves(v,prefix+'.'+str(k) if prefix else str(k))
    elif isinstance(value,list):
        for i,v in enumerate(value):
            yield from _leaves(v,prefix+'[%d]'%i)
    elif isinstance(value,str):
        yield prefix,value
    elif isinstance(value,(int,float)) and not isinstance(value,bool):
        yield prefix,str(value)

def _dict_keys(value,prefix=''):
    """Yield (container_path, key_text) for every dict key so key names are scanned too."""
    if isinstance(value,dict):
        for k,v in value.items():
            ks=str(k)
            yield prefix,ks
            yield from _dict_keys(v,prefix+'.'+ks if prefix else ks)
    elif isinstance(value,list):
        for i,v in enumerate(value):
            yield from _dict_keys(v,prefix+'[%d]'%i)

def _match_value(text,mt):
    val=mt.group(1)
    if val.startswith('[') and mt.end(1)<len(text) and text[mt.end(1)]==']':
        return val+']'
    return val

def _bare_space_sep(mt):
    prefix=mt.group(0)[:mt.start(1)-mt.start(0)]
    return bool(prefix) and prefix[-1].isspace() and not _EXPLICIT_SEP.search(prefix)

def _masked(value):
    if not isinstance(value,str):
        return False
    return value.strip().casefold() in _MASK_CASEFOLD

def _personal_hit(text,mt):
    val=_match_value(text,mt)
    if _masked(val) or len(val)<2:
        return False
    if _bare_space_sep(mt) and val.strip() in _ACCOUNT_PHRASES:
        return False
    return True

def _money_hit(mt):
    """True unless the match is a 花费 duration or a non-monetary integer date/plan suffix."""
    word=mt.group(1)
    raw=mt.group(0)
    has_currency='￥' in raw or '¥' in raw
    if word=='花费' and mt.group(2) and not has_currency:
        return False
    if word!='花费' and mt.group(3) and not has_currency and '.' not in raw:
        # "GMV 2026年", "ROI 3个方案": integer label for a date/plan, not a metric.
        return False
    return True

def _flags_for_text(text,key=''):
    """Flags for one isolated field (or one Markdown string when key is empty)."""
    flags=[]
    PERSONAL,CONTACT,MONEY,NATURAL_SECRET=_regexes()
    flat=re.sub(r'[\r\n\t]+',' ',text)
    texts=[flat]
    if key:
        # The field name itself stays in scope for that single field only.
        texts.append(re.sub(r'[\r\n\t]+',' ',key)+': '+flat)
    for blob in texts:
        masked=_FP.sub('[fingerprint]',blob)
        if '账号或个人信息' not in flags and (
                CONTACT.search(masked) or any(_personal_hit(masked,mt) for mt in PERSONAL.finditer(masked))):
            flags.append('账号或个人信息')
        if '经营数值' not in flags and any(_money_hit(mt) for mt in MONEY.finditer(masked)):
            flags.append('经营数值')
        if '凭证' not in flags and _credential_hit(blob):
            flags.append('凭证')
    return flags

def _credential_hit(text):
    """Credential-shaped value inside one isolated text (never across fields)."""
    if m.secret_hit(text):
        return True
    if _URL_CRED.search(text):
        return True
    NATURAL_SECRET=_regexes()[3]
    for mt in NATURAL_SECRET.finditer(text):
        value=_match_value(text,mt)
        if _masked(value) or _EMPTY_SECRET.fullmatch(value):
            continue
        if _bare_space_sep(mt) and _SECRET_PHRASES.fullmatch(value):
            continue
        return True
    return False

def sensitive(data):
    """Heuristic sensitivity scan. Accepts dict, list or str (stages.card passes Markdown).

    Dicts are scanned per leaf string/number and per dict key so compact JSON
    separators can never glue two unrelated fields into a false match; a string
    stays one flat text.
    """
    if isinstance(data,str):
        return _flags_for_text(data)
    flags=[]
    if isinstance(data,(dict,list)):
        for path,text in _leaves(data):
            key=re.split(r'[.\[]',path.rsplit('.',1)[-1])[0] if path else ''
            for flag in _flags_for_text(text,key):
                if flag not in flags:
                    flags.append(flag)
        for _parent,ktext in _dict_keys(data):
            for flag in _flags_for_text(ktext):
                if flag not in flags:
                    flags.append(flag)
        return flags
    for flag in _flags_for_text(m.encode(data).decode()):
        if flag not in flags:
            flags.append(flag)
    return flags


def awaiting_user(value):
    """True when the recorded next step explicitly defers to the user's decision."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(re.match(
        r'^(?:[-*•]\s*|\d+[.)、]\s*)?(?:等待|等|待)(?:\s*(?:用户|您|你)|下一步指示|指示)|'
        r'^(?:[-*•]\s*|\d+[.)、]\s*)?(?:等|待|等待)(?:下一步)?指示|'
        r'^(?:[-*•]\s*|\d+[.)、]\s*)?请用户\s*(?:确认|决定|选择)|'
        r'^(?:[-*•]\s*|\d+[.)、]\s*)?(?:waiting\s+for\s+user|awaiting\s+user)\b', text, re.I))


def _safe_path(path):
    """Sanitise field paths so a sensitive dict key is never echoed literally."""
    if not path:
        return "内容"
    parts=[]
    for seg in path.split('.'):
        base=seg.split('[',1)[0]
        if base and _flags_for_text(base):
            parts.append('（敏感键名）'+seg[len(base):])
        else:
            parts.append(seg)
    return '.'.join(parts)

def sensitive_detail(data):
    """Locate the matches behind a rejection: field path + a short snippet.

    Only used to explain a refusal so the caller can fix that field in one pass.
    Personal/credential values are masked and never echoed in full.
    """
    out = []
    PERSONAL,CONTACT,MONEY,_NATURAL=_regexes()
    if isinstance(data, str):
        entries=[("内容","",data)]
    elif isinstance(data,(dict,list)):
        entries=[(_safe_path(path),re.split(r'[.\[]',path.rsplit('.',1)[-1])[0] if path else '',value)
                 for path,value in _leaves(data)]
        entries.extend((((_safe_path(parent)+"（键名）") if parent else "键名"),"",ktext)
                       for parent,ktext in _dict_keys(data))
    else:
        entries=[("内容","",m.encode(data).decode())]
    for name,key,value in entries:
        flat=re.sub(r'[\r\n\t]+',' ',value)
        blobs=[flat]
        if key:
            blobs.append(re.sub(r'[\r\n\t]+',' ',key)+': '+flat)
        masked_blobs=[_FP.sub('[fingerprint]',b) for b in blobs]
        hit_money=None
        for mb in masked_blobs:
            hit_money=next((mt for mt in MONEY.finditer(mb) if _money_hit(mt)),None)
            if hit_money is not None:
                break
        if hit_money is not None:
            msg="字段 %s 命中「%s」" % (name, hit_money.group(0).strip()[:30])
            if msg not in out:
                out.append(msg)
        contact=None
        for mb in masked_blobs:
            contact=CONTACT.search(mb)
            if contact is not None:
                break
        if contact is not None:
            raw_hit=contact.group(0)
            masked=re.sub(r'[^@.\s]' if '@' in raw_hit else r'\d','*',raw_hit)[:30]
            msg="字段 %s 含疑似个人信息「%s」" % (name, masked)
            if msg not in out:
                out.append(msg)
        else:
            personal=None
            for mb in masked_blobs:
                personal=next((mt for mt in PERSONAL.finditer(mb) if _personal_hit(mb,mt)),None)
                if personal is not None:
                    break
            if personal is not None:
                raw_hit=personal.group(0)
                v_lo=personal.start(1)-personal.start(0)
                v_hi=personal.end(1)-personal.start(0)
                masked=(raw_hit[:v_lo]+'***'+raw_hit[v_hi:])[:30]
                msg="字段 %s 含疑似个人信息「%s」" % (name, masked)
                if msg not in out:
                    out.append(msg)
        if any(_credential_hit(b) for b in blobs):
            msg="字段 %s 含疑似凭证值（不回显）" % name
            if msg not in out:
                out.append(msg)
    return out

def opt(d):
    if not d:
        return {}
    raw=d['data'].get('details',{}).get('awm13',{})
    return raw if isinstance(raw,dict) else {}

def history(s):
    # A later receipt cannot certify a revision downstream of an unconfirmed one.
    if not s['pending']:
        return s['records']
    pending={x['id'] for x in s['pending']}
    out=[]
    for d in s['records']:
        if d['id'] in pending:
            break
        out.append(d)
    return out

def workspace_block(record):
    block=record.get('data',{}).get('details',{}).get('v3_workspace')
    return block if isinstance(block,dict) else None

def workspace_tag(record):
    block=workspace_block(record)
    return block.get('tag') if block and isinstance(block.get('tag'),str) else None

def full_commit(value):
    return isinstance(value,str) and re.fullmatch(r'(?:[a-f0-9]{40}|[a-f0-9]{64})',value) is not None

def workspace_block_identity(block):
    """Stable identity for records written by 3.2.1+, or None for old labels."""
    if not isinstance(block,dict) or block.get('v')!=2:
        return None
    kind=block.get('kind')
    if kind=='git-branch' and isinstance(block.get('ref'),str) and block['ref'].startswith('refs/heads/'):
        return 'B:'+block['ref']
    if kind=='git-detached' and full_commit(block.get('commit')):
        return 'D:'+block['commit'].lower()
    if kind=='nogit':
        return 'N'
    return None

def workspace_block_ok(block):
    """Recognize the narrow, generated workspace block used by delta/rules-only saves."""
    if not isinstance(block,dict) or not m.valid_text(block.get('tag')):
        return False
    kind=block.get('kind')
    if block.get('v')==1:
        return set(block)=={'v','tag','kind'} and kind in ('nogit','git-branch','git-detached')
    if block.get('v')!=2:
        return False
    if kind=='git-branch':
        return (set(block)=={'v','tag','kind','ref'} and isinstance(block.get('ref'),str)
                and block['ref'].startswith('refs/heads/'))
    if kind=='git-detached':
        return (set(block)=={'v','tag','kind','commit'} and full_commit(block.get('commit'))
                and block['tag']=='detached:'+block['commit'][:12])
    if kind=='nogit':
        return set(block)=={'v','tag','kind'}
    return False

def legacy_branch_candidates(tag, workspace):
    """Possible branch refs for a pre-3.2.1 short label.

    Git's symbolic-ref --short produces the branch name, or "heads/" plus the
    branch name when a tag makes the plain name ambiguous. 3.2.0 always used
    the plain, unstripped branch name. Both legacy spellings are therefore
    candidates even after refs are deleted. Live names cannot prove past ownership.
    """
    if not isinstance(tag,str) or not tag.startswith('branch:'):
        return []
    name=tag[len('branch:'):]
    if not name:
        return []
    refs=['refs/heads/'+name]
    if name.startswith('heads/'):
        alt='refs/heads/'+name[len('heads/'):]
        if alt!=refs[0]:
            refs.append(alt)
        return sorted(refs)
    known=workspace.get('branch_refs')
    if known is not None:
        return sorted(ref for ref in refs if ref in set(known))
    mapping=workspace.get('legacy_candidates')
    if isinstance(mapping,dict) and tag in mapping:
        try:
            return sorted(set(str(x) for x in mapping[tag]))
        except TypeError:
            return []
    current=workspace.get('ref')
    return [ref for ref in refs if ref==current]

def workspace_group(record, workspace=None):
    """Canonical grouping key used by views and the authenticated read index.

    None is the historical untagged group visible on every workspace. Legacy
    short labels are resolved against the repository's actual branch refs;
    when both spellings are real branches the record is ambiguous, excluded
    from every current-task view, and surfaced as read-only diagnostics.
    """
    block=workspace_block(record)
    if block is None:
        m.need('v3_workspace' not in record.get('data',{}).get('details',{}),'工作区标记损坏')
        return None
    if block.get('v')==2:
        m.need(workspace_block_ok(block),'工作区完整身份损坏')
    else:
        m.need(block.get('v',1)==1 and m.valid_text(block.get('tag')),'旧工作区标记损坏')
    ident=workspace_block_identity(block)
    if ident is not None:
        return ident
    tag=block.get('tag') if isinstance(block.get('tag'),str) else None
    if tag is None:
        return None
    kind=block.get('kind') if block else None
    if kind=='nogit' or tag=='nogit':
        return 'N' if workspace is not None else tag
    if tag.startswith('branch:'):
        if workspace is None:
            return tag
        binding=workspace.get('bindings',{}).get(record.get('hash'))
        if binding and binding in legacy_branch_candidates(tag,workspace):
            return 'B:'+binding
        refs=legacy_branch_candidates(tag,workspace)
        if len(refs)==1:
            return 'B:'+refs[0]
        if len(refs)>1:
            return 'AMB:'+tag
        return 'GONE:'+tag
    if kind=='git-detached' or tag.startswith('detached:'):
        if workspace is not None and workspace.get('kind')=='git-detached' and tag==workspace.get('tag'):
            return workspace.get('group') or 'D:'+str(workspace.get('commit_full'))
        return 'DS:'+tag
    return 'LEGACY:'+tag

def workspace_diagnostic(record, workspace):
    block=workspace_block(record) or {}
    tag=workspace_tag(record)
    return {'record':ref(record),'id':record.get('id'),'skill':record.get('skill'),
            'time':record.get('time'),'source':{'v':block.get('v',1),'kind':block.get('kind'),
            'workspace_tag':tag},'candidate_refs':legacy_branch_candidates(tag,workspace)}

def workspace_view(s,workspace,all_branches=False):
    # Only project the semantic task view. The log, chain, receipts, base,
    # request uniqueness, pending barrier and identity resolution stay shared.
    if not workspace:
        return s
    if isinstance(workspace,str):
        if all_branches:
            return s
        rows=history(s)
        visible=[row for row in rows if workspace_tag(row) in (None,workspace)]
        if len(visible)==len(rows):
            return s
        scoped=dict(s,records=visible,_branch_projection=True)
        for k in ('_count','_sealed'):
            scoped.pop(k,None)
        return scoped
    ws=workspace
    group=ws.get('group')
    rows=history(s)
    visible=[]; ambiguous={}
    def note(row,grp):
        if grp and grp.startswith('AMB:'):
            cands=legacy_branch_candidates(workspace_tag(row),ws)
            if all_branches or group in ('B:'+x for x in cands):
                ambiguous[ref(row)]=workspace_diagnostic(row,ws)
            return True
        return False
    for row in rows:
        grp=workspace_group(row,ws)
        if grp is None or (group is not None and grp==group):
            visible.append(row)
        elif note(row,grp):
            pass
        elif all_branches:
            visible.append(row)
    # Include ambiguous pending/tail records in the read-only diagnostics too.
    # They are never added to visible records or to the current task context.
    if len(s.get('records',[]))!=len(rows):
        seen=set(id(row) for row in rows)
        for row in s.get('records',[]):
            if id(row) in seen or ref(row) in ambiguous:
                continue
            note(row,workspace_group(row,ws))
    if not ambiguous and (all_branches or len(visible)==len(rows)):
        return s
    scoped=dict(s,records=visible,_branch_projection=True)
    for k in ('_count','_sealed'):
        scoped.pop(k,None)
    if ambiguous:
        scoped['_workspace_ambiguous']=sorted(ambiguous.values(),key=lambda x:x['record'])
    return scoped

def workspace_conflicts(s,workspace,all_branches=False):
    view=workspace_view(s,workspace,all_branches)
    return view.get('_workspace_ambiguous',[]) if view is not s else []

def latest(s):
    return {r['data']['task']:r for r in history(s)}

def ref(d):
    return 'H%06d'%d['n']

def textmap(obj,label):
    m.need(isinstance(obj,dict) and all(m.valid_text(k) and m.valid_text(v) for k,v in obj.items()),
           label+' 必须是非空键值组成的对象，可用空对象表示无项目')
    return obj

def date_ok(value):
    try:
        return isinstance(value,str) and date.fromisoformat(value).isoformat()==value
    except ValueError:
        return False

def proof_key(value):
    import unicodedata
    return ''.join(ch for ch in c.normalize(value) if unicodedata.category(ch)[0] not in ('P','Z','C'))

_ZERO_FAILURE=re.compile(r'(?i)(?<!\d)0\s*(?:条\s*失败|个\s*失败|失败|failed\b)|零失败|无失败|未发现不合格')

def consistent_accept(a):
    cleaned=_ZERO_FAILURE.sub('',c.normalize(a['evidence']))
    text=proof_key(cleaned)
    if a['result'] in ('通过','用户取消验收') and re.search(
            r'拒绝|不同意|不允许|不能|不可验收|尚未|还没|未完成|未做好|未达标|不确定|待确认|待复核|待验收|待定|返工|不合格|未核验|失败|未同意|未批准|暂缓|不予|未能|没有同意|未通过|未确认|notapproved|notaccepted|rejected|failed|pendingapproval',text):
        return False
    if a['result']=='通过':
        return not re.search(r'未通过|不通过|未获通过|没有通过|拒绝验收|未验收|尚未确认|未确认|部分通过|^退回$|^(failed|rejected|notapproved)$',text)
    if a['result']=='用户取消验收':
        return not re.search(r'未取消|没有取消|仍需验收|不同意免验|不免验|未通过|^退回$',text)
    return text not in ('验收通过','全部通过','用户已通过','客户已通过')

def valid_accept(a):
    return (isinstance(a,dict) and set(a)=={'who','when','result','scope','evidence'}
            and all(m.valid_text(x) for x in a.values()) and a['result'] in ('通过','退回','部分通过','用户取消验收')
            and date_ok(a['when']) and consistent_accept(a) and all(stages.concrete(a[k]) and
                a[k].strip().casefold() not in {'无依据','未验收','暂无','无证据','待确认','n/a','none','null','-'}
                for k in ('who','scope','evidence')))

def acceptance_basis(p,box,files):
    return (p['goal'],p['done'],p['checkpoint'],p.get('details',{}).get('采用版本'),p.get('details',{}).get('参数'),files,box.get('version'),box.get('criteria'),box.get('depends',{}),
            box.get('inputs',{}),box.get('outputs',{}))

def acceptance_history(records,task):
    # A waiting state survives intermediate edits, pauses, partial approval and rejection.
    trace=None
    basis=None
    seen_proofs=set()
    for d in records:
        p=d['data']
        if p['task']!=task:
            continue
        b=opt(d)
        event=b.get('acceptance')
        current=acceptance_basis(p,b,d['files'])
        if p['status']=='待验收':
            trace=dict(required=True,record=ref(d),waiting=b.get('waiting'),criteria=b.get('criteria'))
        elif trace and not trace['required'] and (p['status']!='已完成' or current!=basis or stages.KEY in p.get('details',{})):
            trace=dict(required=True,previous=trace['record'],record=ref(d),reason='返工或验收范围变化，旧结论失效')
        if event is not None:
            approved=(valid_accept(event) and event['result'] in ('通过','用户取消验收')
                      and p['status']=='已完成')
            if approved:
                identity=proof_key(event['evidence'])
                if identity in seen_proofs and (not trace or trace['required'] or
                        trace.get('evidence')!=event):
                    approved=False
                seen_proofs.add(identity)
            trace=dict(required=not approved,record=ref(d),evidence=event)
        basis=current
    return trace

BLOCKED_UPSTREAM={'受阻','已取消','待确认','暂停','待验收'}

def restored_changes(s,old,declared):
    # Compare against the last confirmed file, even across multiple missing events.
    pending=set(opt(old).get('missing',{})) & declared.keys()
    if not pending:
        return False
    for d in reversed(history(s)):
        if d['data']['task']!=old['data']['task']:
            continue
        for path in pending.copy():
            if path in opt(d).get('retired',{}):
                return True
            if path in d['files']:
                if d['files'][path]!=declared[path]:
                    return True
                pending.remove(path)
        if not pending:
            return False
    return True

def stale(tasks):
    """Follow direct and indirect dependency IDs and file changes, without changing persisted statuses."""
    reasons={k:[] for k in tasks}
    links={k:[] for k in tasks}
    for t,d in tasks.items():
        box=opt(d)
        declared=box.get('depends',{})
        if not isinstance(declared,dict):
            reasons[t].append('依赖字段无效')
            continue
        if box.get('missing'):
            reasons[t].append('接手资料缺失')
        if box.get('expiry') and (not date_ok(box['expiry']) or box['expiry']<date.today().isoformat()):
            reasons[t].append('结论有效期已过或日期无效')
        for k,rid in declared.items():
            links[t].append(k)
            if k not in tasks:
                reasons[t].append('找不到上游 '+k)
            elif tasks[k]['id']!=rid:
                reasons[t].append('上游已有新版 '+k)
            elif tasks[k]['data']['status'] in BLOCKED_UPSTREAM:
                reasons[t].append('上游状态需核实 '+k)
    return reasons,links

def evaluate(root,tasks,only=None,*,records=()):
    reasons,links=stale(tasks)
    wanted=set(tasks) if only is None else set(only)&set(tasks)
    todo=list(wanted)
    while todo:
        for dep in links[todo.pop()]:
            if dep in tasks and dep not in wanted:
                wanted.add(dep)
                todo.append(dep)
    diffs={}
    grouped={t:[] for t in wanted}
    project_rules=[]
    for row in records:
        task=row['data']['task']
        if task in grouped:
            grouped[task].append(row)
        if any(x['scope']=='project' for x in row['data'].get('rules',[])):
            project_rules.append(row)
    memo={}
    for t in wanted:
        local=grouped[t]
        if any(stages.unknown(x['data'].get('details',{})) and m.supports(x,(1,8,0)) for x in local):
            reasons[t].append('未知阶段格式，仅可只读核对')
        if any(x['data'].get('rules') for x in local):
            rules=sorted({x['id']:x for x in project_rules+local}.values(),key=lambda x:x['n'])
            version=opt(tasks[t]).get('version')
            _,other,_,conflicts=build_rules(rules,t,version)
            if other and not version:
                reasons[t].append('版本限定规则尚未确认适用版本')
            if conflicts:
                reasons[t].append('规则冲突，需核对')
        if tasks[t]['data']['status']=='已完成':
            trace=acceptance_history(local,t)
            if trace and trace['required']:
                reasons[t].append('历史完成记录缺少有效验收依据')
        if any(stages.KEY in x['data'].get('details',{}) for x in local):
            if any('review_required' in row for row in stages.replay(local,t).values()):
                reasons[t].append('旧阶段证据或适用范围需复核')
        diffs[t]=m.checks(root,tasks[t]['files'],memo)
        if diffs[t]:
            reasons[t].append('文件变动或缺失')
    # Visit each dependent once even for a long chain.
    downstream={}
    for t in sorted(wanted):
        for k in links[t]:
            downstream.setdefault(k,[]).append(t)
    queue=sorted(k for k in wanted if reasons[k])
    for k in queue:
        for t in downstream.get(k,[]):
            if not reasons[t]:
                reasons[t].append('依赖需复核 '+k)
                queue.append(t)
    return {k:reasons[k] for k in sorted(wanted) if reasons[k]},diffs

def incomplete_fields(p):
    return (any(proof_key(p[k]) in MISSING or not proof_key(p[k]) or p[k].lstrip().startswith('【填写')
                for k in ('change','done','remaining','checkpoint','next','verify'))
            or (p['status'] in DONE and (not stages.concrete(p['verify']) or
                proof_key(p['verify']) in {'通过','完成','已完成','已核验','未验证','无依据','未核验','无','ok','none'})))

def validate_new(root,p,s,files=None):
    """Write-time requirements only. Old archives must still parse with the old shape."""
    task=p['task']
    m.need(not m._nul_fields(p),'内容不能包含空字符')
    m.need(not incomplete_fields(p),'请补齐具体进展、待办和核验事实，避免占位说明')
    c.check_resolution(p,history(s))
    stages.replay(history(s),task,p)
    box=p.get('details',{}).get('awm13',{})
    m.need(isinstance(box,dict) and set(box)<=EXTRA,'details.awm13 字段未知，请重新取得模板')
    m.need(box.get('level','标准') in LEVELS,'存档层级无效')
    for key in ('checkpoint','next','verify'):
        m.need(p[key].strip(' \r\n。！!…').lower() not in MISSING and not p[key].startswith('【填写'),
               key+' 需要具体位置、动作、验证标准或已结束原因')
    for key in ('title','goal','change','done','remaining'):
        m.need(not p[key].startswith('【填写'),key+' 尚未填写')
    for key in ('waiting','criteria','version','notes','basis','decided_by'):
        if key in box:
            m.need(m.valid_text(box[key]),key+' 需文字说明')
    for key in ('expiry','deadline'):
        if key in box:
            m.need(date_ok(box[key]),'日期请用 YYYY-MM-DD')
    for field in ('aliases','tags'):
        labels=box.get(field,[])
        m.need(isinstance(labels,list) and len(labels)<=20 and
               all(m.valid_text(x) and x==x.strip() and len(x)<=64 and x.isprintable() for x in labels)
               and len({c.normalize(x) for x in labels})==len(labels),field+' 请提供至多 20 个互异短名称')
    flags=sensitive(p)
    if flags:
        where=sensitive_detail(p)
        hint=('｜定位：'+'；'.join(where[:6])) if where else ''
        m.need(False,'疑似包含'+ '、'.join(flags)+'，请改用掩码或文件、表名、单元格引用。未写入。'+hint)
    for rule in p.get('rules',[]):
        m.need(rule['scope']=='version' or 'until' not in rule,'until 仅适用于指定版本规则')
    if p['status']=='待验收':
        m.need(box.get('waiting') and box.get('criteria'),'待验收需填写等待对象和验收标准')
    if 'acceptance' in box:
        m.need(valid_accept(box['acceptance']) and proof_key(box['acceptance']['evidence']) not in ('','无','暂无','无证据','待定','未验收'),'验收需记录对象、日期、结果、范围和具体证据，证据与结果应一致')
        m.need(p['status']!='已完成' or box['acceptance']['result'] in ('通过','用户取消验收'),'未通过验收不能标记完成')
        m.need(box['acceptance']['result']!='用户取消验收' or p['status']=='已完成','免验需与最终完成记录一起提交')
    tasks=latest(s)
    old=tasks.get(task)
    if 'acceptance' in box and box['acceptance']['result'] in ('通过','用户取消验收'):
        event=box['acceptance']
        previous_event=next((opt(x)['acceptance'] for x in reversed(history(s))
                             if x['data']['task']==task and isinstance(opt(x).get('acceptance'),dict)
                             and opt(x)['acceptance'].get('result') in ('通过','用户取消验收')),None)
        if previous_event and stages.KEY in p.get('details',{}) and previous_event.get('scope')==event['scope']:
            m.need(event['scope']!=previous_event.get('scope') or m.valid_text(box.get('rechecked')),
                   '阶段变更需更新验收范围，范围不变请用 rechecked 说明')
    if old and p['status']=='已完成' and 'acceptance' in box:
        event=box['acceptance']
        # New evidence must identify the new scope even when the approver is unchanged.
        for past in reversed(history(s)):
            if past['data']['task']!=task:
                continue
            previous=opt(past).get('acceptance')
            if isinstance(previous,dict) and previous.get('result') in ('通过','用户取消验收'):
                if proof_key(str(previous.get('evidence')))==proof_key(event['evidence']):
                    m.need(previous==event and past['id']==old['id'] and old['data']['status']=='已完成'
                           and stages.KEY not in p.get('details',{}) and
                           acceptance_basis(old['data'],opt(old),old['files'])==acceptance_basis(p,box,files),
                           '不能复用旧验收证据，请附覆盖新范围的本轮确认')
                    break
    if old and p['status']=='已完成' and 'acceptance' not in box:
        trace=acceptance_history(history(s),task)
        if trace:
            m.need(not trace['required'] and stages.KEY not in p.get('details',{}) and
                   acceptance_basis(old['data'],opt(old),old['files'])==acceptance_basis(p,box,files),
                   '缺少本轮验收依据，返工、暂停和部分通过不能解除验收要求')
    inputs=textmap(box.get('inputs',{}),'inputs')
    outputs=textmap(box.get('outputs',{}),'outputs')
    missing=textmap(box.get('missing',{}),'missing')
    retired=textmap(box.get('retired',{}),'retired')
    declared={**inputs,**outputs}
    refs=p.get('artifacts',[])
    m.need(len(set(refs))==len(refs),'成果路径重复')
    identities=set()
    for path in refs:
        stat=m.native(m.safe(root,path)).lstat()
        identity=(stat.st_dev,stat.st_ino)
        m.need(not stat.st_ino or identity not in identities,'多个路径指向同一文件，请统一登记文件角色')
        identities.add(identity)
    for path in list(refs)+list(missing)+list(retired):
        m.safe(root,path)
        m.need(path.split('/')[0] not in (m.INDEX,'历史存档'),'不能引用索引本身')
    m.need(not set(inputs)&set(outputs) and set(refs)==set(declared),'需在分析前 prepare 绑定输入，交付后 capture 核对输出')
    m.need(not set(missing)&set(retired) and not set(declared)&(set(missing)|set(retired)),'缺失、已停用与当前文件不能重叠')
    m.need(not missing or p['status'] in ('暂停','受阻','待确认'),'缺失资料只可按未解决状态交接')
    if old:
        old_refs=set(old['files']) | set(opt(old).get('missing',{}))
        m.need(old_refs<=set(declared)|set(missing)|set(retired),'存在未交代的旧文件，请保留或写明缺失、停用原因')
    if files is not None:
        m.need(files==declared,'分析依据或成果在核对后发生变化，重新读取并验证结论，禁止仅刷新指纹')
    deps=textmap(box.get('depends',{}),'depends')
    seen=set()
    pending=list(deps)
    while pending:
        key=pending.pop()
        m.need(key!=task,'任务依赖出现循环')
        if key in seen:
            continue
        seen.add(key)
        m.need(key in tasks,'缺少上游任务 '+key)
        pending.extend(opt(tasks[key]).get('depends',{}))
    for key,rid in deps.items():
        m.need(tasks[key]['id']==rid,'上游版本改变，请复核 '+key)
    if files is not None and deps and p['status'] not in ('暂停','受阻','待确认'):
        m.need(all(tasks[k]['data']['status'] not in BLOCKED_UPSTREAM for k in deps),
               '上游状态需核实，请记录受阻或拆分独立任务')
        m.need(not evaluate(root,tasks,deps,records=history(s))[0],'上游依据发生变化，先复核或记录受阻')
    if old:
        changed=any(h!=declared.get(k) for k,h in old['files'].items())
        changed=changed or bool(set(old['files']) & (set(opt(old).get('inputs',{})) ^ set(inputs)))
        changed=changed or restored_changes(s,old,declared)
        expiry=opt(old).get('expiry')
        if expiry and (not box.get('expiry') or box['expiry']>expiry):
            changed=True
        changed=changed or opt(old).get('depends',{})!=deps or bool(retired)
        if changed:
            m.need(m.valid_text(box.get('rechecked')) and box['rechecked'].strip() not in MISSING,
                   '依据或依赖发生变更，需记录具体复核结果 rechecked')
    if 'rechecked' in box:
        m.need(m.valid_text(box['rechecked']),'rechecked 需提供复核说明')

def roles_known(d):
    box=opt(d)
    ins,outs=box.get('inputs',{}),box.get('outputs',{})
    return (isinstance(ins,dict) and isinstance(outs,dict) and not set(ins)&set(outs)
            and {**ins,**outs}==d['files'])

def prepare(root,s,a):
    m.need(not s['pending'] and not s['issues'],'有待核验历史，先检查')
    t=a.task
    m.need(t and m.ID.fullmatch(t),'请指定 --task 稳定任务编号')
    tasks=latest(s)
    old=tasks.get(t)
    old_box=opt(old)
    deps=a.depends if a.depends is not None else list(old_box.get('depends',{}))
    m.need(all(k in tasks and k!=t for k in deps),'请核对上游任务编号')
    names=a.input if a.input is not None else list(old_box.get('inputs',{}))
    if old and a.level=='轻量':
        m.need(roles_known(old) and set(names)==set(old_box.get('inputs',{})),
               '依据有变化或旧版角色不明，请使用标准存档核对原文')
        hashes=dict(old_box.get('inputs',{}))
    else:
        hashes=m.evidence(root,names)
    box=dict(level=a.level,inputs=hashes,outputs={},depends={k:tasks[k]['id'] for k in deps})
    for key in ('aliases','tags','version','expiry','deadline','criteria','waiting','missing'):
        if key in old_box:
            box[key]=old_box[key]
    if a.for_version:
        box['version']=a.for_version
    p={k:'【填写'+k+'】' for k in m.KEYS}
    p.update(task=t,request=m.new_id(),base=s['base'],status='进行中',
             artifacts=list(hashes),rules=[],details={'awm13':box})
    if old:
        p['focus']=t==next((x['data']['task'] for x in reversed(history(s)) if x['data'].get('focus',True)),None)
        box['outputs']={k:v for k,v in old_box.get('outputs',{}).items() if k not in hashes}
        p['artifacts']+=list(box['outputs'])
        for name in ('参数','采用版本','未决问题','历史缺口','定位信息'):
            if name in old['data'].get('details',{}):
                p['details'][name]=old['data']['details'][name]
        for k in ('title','goal','status'):
            p[k]=old['data'][k]
        if a.level=='轻量':
            m.need(not evaluate(root,tasks,[t],records=history(s))[0]
                   and (not (set(hashes)-set(old['files']))) and box['depends']==old_box.get('depends',{})
                   and box.get('version')==old_box.get('version') and set(hashes)==set(old_box.get('inputs',{})),
                   '依据有变化或旧版角色不明，请使用标准存档核对原文')
            for k in ('done','remaining','checkpoint','next','verify'):
                if k in old['data']:
                    p[k]=old['data'][k]
            p['change']='本次手动保存，业务状态无变化。沿用 '+ref(old)
            for key in ('basis','notes','decided_by'):
                if key in old_box:
                    box[key]=old_box[key]
            p['artifacts']=list(old['files'])
            box['outputs']={k:h for k,h in old['files'].items() if k not in hashes}
            if p['status']=='待验收' and not (box.get('waiting') and box.get('criteria')):
                raise m.Stop('旧档缺验收依据，改用标准保存补充等待对象和条件')
    return p

def build_rules(records,target,version):
    rules={}
    for d in records:
        owner=d['data']['task']
        for r in d['data'].get('rules',[]):
            scope=r['scope']
            if scope=='once' or (scope!='project' and owner!=target):
                continue
            k=(scope,r['key'],r.get('until'))
            if r['value'] is None:
                rules.pop(k,None)
            else:
                rules[k]=dict(r,task=None if scope=='project' else owner,
                              record=d['id'],file=d['path'],source_record=ref(d))
    active,other,advice=[],[],[]
    for r in rules.values():
        if r.get('until') and r['until']!=version:
            other.append(r)
        elif r.get('kind') in ('idea','hypothesis','preference','rejected'):
            advice.append(r)
        else:
            active.append(r)
    grouped={}
    for r in active:
        grouped.setdefault(r['key'],set()).add(r['value'])
    conflicts=sorted(k for k,values in grouped.items() if len(values)>1)
    return active,other,advice,conflicts

def overview(root,s,task=None,version=None,evaluated=None):
    records=history(s)
    tasks=latest(s)
    focus=next((d['data']['task'] for d in reversed(records) if d['data'].get('focus',True)),None)
    target=task or focus
    d=tasks.get(target)
    selected_version=version or opt(d).get('version')
    as_of=None
    version_issue=None
    if version and opt(d).get('version')!=version:
        match=next((row for row in reversed(records) if row['data']['task']==target
                    and opt(row).get('version')==version),None)
        if match:
            as_of=ref(match)
            records=records[:records.index(match)+1]
            tasks={row['data']['task']:row for row in records}
            focus=next((row['data']['task'] for row in reversed(records) if row['data'].get('focus',True)),None)
            d=match
            version_issue='历史版本只读，按 '+as_of+' 回放，文件仍按当前磁盘核对'
        else:
            d=None
            tasks={}
            focus=None
            version_issue='未找到该版本断点，只能查询适用规则，不回退到现行断点'
    active,other,advice,conflicts=build_rules(records,target,selected_version)
    changes,diffs=evaluate(root,tasks,[target],records=records) if evaluated is None else evaluated
    issues=list(s['issues'])
    if s['gaps']:
        issues.append('存在缺号，请检查历史编号的分配依据')
    if not m.reviewed(s):
        issues.append('旧档首次出现或发生变化，请全文核对并纳入基线')
    if s['pending']:
        issues.append('发现缺回执的档案，该条及之后的记录不参与正式恢复')
    if task and not d and not version_issue:
        issues.append('找不到指定任务')
    if target in changes:
        issues.append('依据、文件或上游任务需重新核对，暂停依赖它们的结论')
    if conflicts:
        issues.append('规则存在冲突，请回查原文')
    if s['project'] and not records and not s.get('packed'):
        issues.append('已建身份但尚无完整新记录，请查中断和缺失')
    if version_issue:
        issues.append(version_issue)
    if any(stages.unknown(row['data'].get('details',{})) and m.supports(row,(1,8,0))
           for row in records if row['data']['task']==target):
        issues.append('未知阶段格式，已保留原文，仅供核对，请用兼容版本续写')
    if other and not selected_version:
        issues.append('有版本限定规则，未确认适用版本，暂不启用')
    trace=acceptance_history(records,target) if d else None
    if trace and trace['required'] and d['data']['status']=='已完成':
        issues.append('历史完成记录缺少有效验收依据，请先核实')
    plan=stages.replay(records,target) if d else {}
    if plan and d and d['data']['status'] in ('已完成','待验收') and not stages.closed(plan):
        issues.append('任务与阶段状态不符，先核实是否由旧版写入')
    # A historical view must not grant a current write token.
    token=m.sha(m.encode(['historical',s['base'],target,version])) if version_issue else s['base']
    return dict(stages=plan,as_of=as_of,acceptance_history=trace,skill=m.SKILL,protocol='续接规则-'+m.SKILL+'.md',project=s['project'],folder=str(root),
        format=m.FORMAT,base=token,withheld_count=len(s['records'])-len(history(s)),records=s.get('_count',len(records)),on_disk=s.get('_count',len(s['records'])),
        legacy_count=len(s['legacy']),legacy_digest=s['legacy_digest'],
        head=records[-1]['id'] if records else None,next_number=s['max_number']+1,gaps=s['gaps'],
        focus=focus,selected=target,version=selected_version,
        tasks=[dict(id=t,title=x['data']['title'],status=x['data']['status'],path=x['path']) for t,x in tasks.items()],
        selected_record=d,**c.traces(records if d else [],target,selected_version),current_rules=active,version_candidates=other,reference_only=advice,
        conflicts=conflicts,artifact_changes=diffs.get(target,{}),review_required=changes,
        issues=issues,warnings=s['warnings'],unconfirmed=[x['path'] for x in s['pending']],
        check='需核查' if issues else '未见结构异常，仍须核对语义、权限与成果原件')

def short(v,n=90):
    v=str(v)
    return v if len(v)<=n else v[:n-1]+'…'

def field_summary(d,full=False,allow_next=False):
    p=d['data']
    keys=['goal','checkpoint','next','remaining','verify','done'] if full else ['goal','checkpoint','next']
    return dict(id=p['task'],title=short(p['title'],70),status=p['status'],record=ref(d),
                **{k:short(p[k],230 if full else 128) for k in keys if k!='next' or allow_next})

def paged(items,a):
    end=min(a.start-1+a.limit,len(items))
    return dict(items=items[a.start-1:end],total=len(items),next=end+1 if end<len(items) else None)

def one_rule(r):
    return [r['scope'],r['key'],short(r['value'],110),r['source_record'],r.get('kind','requirement')]

def resume_hint(v):
    # Evidence only. Neither the view nor inspecting it grants authority or runs work.
    if v['unconfirmed'] or v['issues'] or v['review_required'] or v['conflicts']:
        return '先核对异常及受影响范围'
    d=v['selected_record']
    if not d:
        return '核实当前项目和主任务'
    status=d['data']['status']
    if status in DONE:
        return '主任务已结束，不自动重做'
    if status=='待验收':
        return '只核验并汇报验收要求，不推进、不执行 next 的后续动作，等待实际验收'
    if status in ('待确认','受阻','暂停'):
        return '先核对原阻碍是否解除'
    if stages.stalled(v['stages']):
        return '没有可推进阶段，先核实阻碍或已取消的范围'
    if stages.closed(v['stages']):
        return '保留阶段均已核验，检查整体交付要求与验收状态'
    if v.get('requirement_sources'):
        return '先对照原始要求、后续修订与原件。仅在用户要求续做且无冲突时推进。'
    return '收到续做请求并核对原件和授权后，直接推进'

def concise(v,full=False):
    d=v['selected_record']
    out={k:v[k] for k in ('skill','format','project','base','records','legacy_count','focus','selected','version')}
    out.update(resume_hint=resume_hint(v),issues=[short(x,120) for x in v['issues'][:6]],warnings=[short(x,90) for x in v['warnings'][:2]],
               check=v['check'],review_required=list(v['review_required'])[:10],
               unconfirmed=len(v['unconfirmed']),task_count=len(v['tasks']),
               version_candidates=len(v['version_candidates']),conflicts=[short(x,50) for x in v['conflicts'][:5]],
               rules=[one_rule(r) for r in v['current_rules'][:16]],
               rule_count=len(v['current_rules']),reference_count=len(v['reference_only']),
               tasks=[[x['id'],short(x['title'],24),x['status']] for x in v['tasks'][:12]],
               current=field_summary(d,full,not v['issues'] and d['data']['status'] in stages.OPEN
                                     and not stages.stalled(v['stages'])) if d else None,
               more='摘要用于定位。用 context 补读本任务截断项。more_tasks 仅表示另有任务，需查候选时看 pending。')
    if v['unconfirmed']:
        out['withheld_count']=v['withheld_count']
    if v['as_of']:
        out['as_of']=v['as_of']
    if v['legacy_count']:
        out['legacy_digest']=v['legacy_digest']
    if d:
        out.update(inputs_and_outputs=len(d['files']),depends=list(opt(d).get('depends',{}))[:8],
                   waiting=short(opt(d).get('waiting','')),criteria=short(opt(d).get('criteria','')))
    if full:
        out['reference_only']=[one_rule(r) for r in v['reference_only'][:12]]
        if d:
            out['change']=short(d['data']['change'],170)
            out['basis']=short(opt(d).get('basis',''),120)
            out['file_changes']=list(v['artifact_changes'])[:3]
        out['files']=[[short(k,80),h] for k,h in list(d['files'].items())[:10]] if d else []
    c.enrich(out,v,full)
    if v['version_candidates'] or (d and any(opt(d).get(k) for k in ('rechecked','retired','notes'))):
        out['read_more']=True
    limits={'issues':6,'warnings':2,'conflicts':5,'review_required':10}
    totals={k:len(v[k]) for k,n in limits.items() if len(v[k])>n}
    if d and len(opt(d).get('depends',{}))>8:
        totals['depends']=len(opt(d)['depends'])
    if totals:
        out.update(truncated_counts=totals,read_more=True)
    if (any(len(str(x))>n for k,n in [('issues',120),('warnings',90),('conflicts',50)] for x in v[k])
            or any(len(x['title'])>24 for x in v['tasks'][:12])
            or (d and (len(d['data']['title'])>70 or any(len(opt(d).get(k,''))>90 for k in ('waiting','criteria'))
                or (full and (len(d['data']['change'])>170 or len(opt(d).get('basis',''))>120
                    or any(x['change'].endswith('…') for x in v['recent_changes'])))))):
        out['read_more']=True
    limit_bytes=4850 if full else 2900
    # Serialize at most a handful of times: skip the loop altogether when the
    # summary already fits, and trim proportionally when over budget.
    if len(m.encode(out).decode())>limit_bytes:
        for key in ['recent_changes','files','reference_only','tasks','rules','sources_to_check']:
            if not out.get(key):
                continue
            while out[key]:
                size=len(m.encode(out).decode())
                if size<=limit_bytes:
                    break
                over=size-limit_bytes
                out['read_more']=True
                if len(out[key])>1:
                    avg=max(1,size//len(out[key]))
                    drop=min(len(out[key])-1,max(1,over//avg))
                    del out[key][-drop:]
                else:
                    out[key]=[]
                    break
            if len(m.encode(out).decode())<=limit_bytes:
                break
    if len(out['tasks'])<out['task_count']:
        out['more_tasks']=True
    if (len(out['rules'])<out['rule_count'] or len(out.get('reference_only',[]))<out['reference_count']
            or any(len(r['value'])>110 for r in v['current_rules']+v['reference_only'])
            or (not d and out.get('more_tasks'))):
        out['read_more']=True
    if len(m.encode(out).decode())>(4900 if full else 2940):
        out={k:out[k] for k in ('skill','format','project','base','records','focus','selected','check','unconfirmed','task_count','rule_count')}
        out['source_count']=len(v['requirement_sources'])
        out.update(read_more=True,resume_hint='先补读原文',more='摘要超出预算，完整查看 status 和相关原文后才能继续。')
    return out

def receipt_summary(result):
    x={k:result[k] for k in ('result','id','number','request','sha256','path','total','records','legacy_count','item_count','base','semantic_check')}
    x.update(task=result['verified_record']['task'],status=result['verified_record']['status'])
    x['artifact_changes']=len(result['changed_since'])
    x['protocol']=result['protocol']
    return x

def decisions(s,target,version):
    rows=[]
    last={}
    for d in history(s):
        p=d['data']
        for r in p.get('rules',[]):
            if target and r['scope']!='project' and p['task']!=target:
                continue
            k=(None if r['scope']=='project' else p['task'],r['scope'],r['key'],r.get('until'))
            prev=last.get(k)
            if prev is not None and r['scope']!='once' and prev['value'] is not None:
                prev['state']='已撤销' if r['value'] is None else '已被替代'
                prev['by']=ref(d)
            state={'hypothesis':'待验证','idea':'待确认','rejected':'已否决','preference':'偏好'}.get(r.get('kind'),'当前有效')
            if r['value'] is None:
                state='已撤销'
            elif r['scope']=='once':
                state='临时有效（仅原轮）'
            elif r.get('until') and r['until']!=version:
                state='非当前版本' if version else '待确认版本'
            row=dict(r,record=ref(d),task=p['task'],state=state)
            rows.append(row)
            last[k]=row
    return rows

def diagnose(root,*,automatic=False):
    """Read-only independent evidence. A partial list never supplies a writable base."""
    if m.exists(m.safe(root,m.archive.SEAL)):
        try:
            if automatic:
                # A CLI error must not trigger an unbounded second replay. A
                # hash-only check cannot vouch for record semantics or receipts.
                doc,key=m.archive.manifest(root)
                m.archive.verify_parts(root,doc)
                m.need(m.archive.manifest(root)[1]==key,'诊断期间项目变化')
                return dict(read_only=True,integrity='partial',storage='segments',
                            action='仅核对了清单与段指纹，未检查完整历史和回执。请单独执行 diagnose')
            s=m.archive.validation_summary(root)
            return dict(read_only=True,integrity='broken' if s['issues'] else 'scanned',
                        records=s['count'] if 'count' in s else len(s['records']),
                        head=s['head'],issues=s['issues'],storage='segments')
        except Exception as exc:
            return dict(read_only=True,integrity='broken',issues=[str(exc) if isinstance(exc,m.Stop) else type(exc).__name__],
                        action='保留原件，从可信备份恢复到新目录')
    found=[]
    caveats=[]
    warnings=[]
    try:
        for path in m.walk(root,warnings):
            found.append(path)
    except Exception as exc:
        caveats.append(str(exc) if isinstance(exc,m.Stop) else type(exc).__name__)
    index={}
    for rel in sorted(found,key=m.order):
        label=rel.split('/')[-1]
        match=m.FILE.fullmatch(label)
        if match:
            index[match[3]]=(rel,match)
    receipts=set()
    try:
        proofs=m.safe(root,m.PROOF)
        if m.exists(proofs):
            for item in m.children(proofs):
                if re.fullmatch(r'[a-f0-9]{32}[.]json',item.name):
                    receipts.add(item.stem)
    except Exception:
        caveats.append('回执目录不可核对')
    partial=[]
    prior=None
    chain='0'*64
    for rid,(rel,match) in index.items():
        item={'record':'H'+match[1],'file':rel,'evidence':[]}
        partial.append(item)
        try:
            raw=m.rawfile(m.safe(root,rel))
            d=m.parse_record(raw,match)
            d.update(path=rel,hash=m.sha(raw))
            if d['prev']!=prior or d['chain']!=chain:
                item['evidence'].append('前序不匹配')
            prior=rid
            chain=m.sha(m.encode([d['chain'],rid,d['hash']]))
            if rid not in receipts:
                item['evidence'].append('缺回执')
            elif not m.receipt_matches(m.load(m.rawfile(m.safe(root,m.PROOF+'/'+rid+'.json'))),d):
                item['evidence'].append('回执不符')
        except Exception as exc:
            item['evidence'].append('记录或回执不可读 '+type(exc).__name__)
    orphans=[]
    for rid in receipts-set(index):
        try:
            pr=m.load(m.rawfile(m.safe(root,m.PROOF+'/'+rid+'.json')))
            orphans.append('H%06d'%int(pr['n']))
        except Exception:
            orphans.append('未知编号')
    try:
        scan=m.scan(root)
        caveats.extend(scan['issues'])
        if scan['pending']:
            caveats.append('存档缺少回执')
    except Exception as exc:
        caveats.append(str(exc) if isinstance(exc,m.Stop) else type(exc).__name__)
    return dict(integrity='broken' if caveats or orphans else 'scanned',read_only=True,
        warnings=warnings,issues=caveats,files=found,missing=sorted(orphans),partial=partial,
        action='只读诊断。核对原始记录、前序和回执，优先从可信备份核实。禁止自动补号、改写历史或凭此续写。')

def quality(root,s,task=None,*,receipt_only=False):
    tasks=latest(s)
    rows=[]
    evaluation=evaluate(root,tasks,[task] if task else None,records=history(s))
    stale_map=evaluation[0]
    risk=list(s.get('_risks',[]))
    for d in history(s):
        if d['n']<=s.get('_sealed',0):
            continue
        flags=sensitive(d['data'])
        if flags:
            risk.append([ref(d),flags])
    grouped={t:[] for t in tasks}
    project_rows=[]
    for row in history(s):
        grouped[row['data']['task']].append(row)
        if any(r['scope']=='project' for r in row['data'].get('rules',[])):
            project_rows.append(row)
    for t,d in tasks.items():
        if task and task!=t:
            continue
        p=d['data']
        b=opt(d)
        reasons=list(stale_map.get(t,[]))
        local=grouped[t]
        relevant=sorted({x['id']:x for x in project_rows+local}.values(),key=lambda x:x['n'])
        _,other,_,conflicts=build_rules(relevant,t,b.get('version'))
        if conflicts and '规则冲突，需核对' not in reasons:
            reasons.append('同名约束冲突')
        if other and not b.get('version') and '版本限定规则尚未确认适用版本' not in reasons:
            reasons.append('版本条件未核对')
        if incomplete_fields(p):
            reasons.append('断点或核验说明不足')
        if p['status']=='待验收' and not (b.get('criteria') and b.get('waiting')):
            reasons.append('缺验收对象或标准')
        if p['status'] not in DONE and date_ok(b.get('deadline')) and b['deadline']<date.today().isoformat():
            reasons.append('已过截止日')
        if d['files'] and not (b.get('inputs') or b.get('outputs')):
            reasons.append('旧档缺少分析时的版本凭据')
        if p['status']=='已完成' and (p['verify'] in ('无','未验证','无依据') or b.get('missing')):
            reasons.append('完成依据有缺口')
        if reasons:
            rows.append(dict(task=t,record=ref(d),review=reasons))
    if receipt_only:
        return dict(findings=rows,privacy=risk,issues=overview(root,s,task,evaluated=evaluation)['issues'])
    counts=Counter(m.sha(m.encode([d['data'][k] for k in ('task','goal','done','remaining','checkpoint','next','verify')])) for d in history(s))
    return dict(findings=rows,privacy=risk,repeated_states=sum(x-1 for x in counts.values() if x>1),
                warnings=s['warnings'],issues=overview(root,s,task,evaluated=evaluation)['issues'],
                scope='仅结构、已声明关系、文本模式和文件指纹。未确认语义、授权、隐私完整性与业务正确性。')

def arguments(parser):
    fmt=parser.add_mutually_exclusive_group()
    fmt.add_argument('--brief',action='store_true')
    fmt.add_argument('--minimal',action='store_true')
    fmt.add_argument('--full',action='store_true')
    parser.add_argument('--section',choices=['stages','ready','rules','sources','files','notes','other','checkpoint'])
    parser.add_argument('--query')
    parser.add_argument('--input',action='append')
    parser.add_argument('--depends',action='append')
    parser.add_argument('--for-version')
    parser.add_argument('--level',choices=sorted(LEVELS),default='标准')
    parser.add_argument('--template',action='store_true')
    parser.add_argument('--agents')
    parser.add_argument('--year',type=int)
    parser.add_argument('--request')
    parser.add_argument('--write',action='store_true')

def doctor(a):
    from release import inventory
    paths=[str(m.resolved(Path(__file__)).parents[1])]
    if a.agents:
        paths=m.load(m.rawfile(Path(a.agents)))
        m.need(isinstance(paths,list) and 0<len(paths)<=200 and all(m.valid_text(x) for x in paths),'清单需为本机安装目录数组')
    return inventory(paths,m.SKILL)

def query(root,s,a):
    if a.action=='resume' and a.query is not None:
        return c.locate(root,s,a)
    if a.action=='search':
        if a.for_version:
            return c.search(dict(s,records=[d for d in history(s) if opt(d).get('version')==a.for_version]),a)
        return c.search(s,a)
    if a.action=='prepare':
        return prepare(root,s,a)
    if a.action=='capture':
        m.need(a.input,'使用 --input 文件相对路径，可重复')
        return m.evidence(root,a.input)
    if a.action=='lookup':
        m.need(a.request and m.ID.fullmatch(a.request),'使用 --request 请求编号')
        valid={d['id'] for d in history(s)}
        d=next((d for d in s['records'] if d['data']['request']==a.request),None)
        if not d:
            return dict(found=False,issues=s['issues'])
        return dict(found=True,verified=d['id'] in valid,record=ref(d),id=d['id'],path=d['path'],
                    hash=d['hash'],file_changes=m.checks(root,d['files']))
    if a.action=='check':
        return quality(root,s,a.task)
    evaluated=None
    if a.action=='pending' and not a.for_version:
        evaluated=evaluate(root,latest(s),[a.task] if a.task else None,records=history(s))
    v=overview(root,s,a.task,a.for_version,evaluated)
    d=v['selected_record']
    scoped=history(s)
    if a.for_version and not a.task and a.action in ('pending','timeline','decisions','lessons'):
        m.need(v['selected'],'请指定任务编号')
        a.task=v['selected']
    if v['as_of']:
        scoped=[x for x in scoped if x['n']<=d['n']]
    elif a.for_version and not d:
        scoped=[]
    if a.action=='context':
        return stages.page(v,a)
    if a.action=='card':
        return stages.export(root,s,v,a)
    if a.action=='resume':
        return c.resume(v)
    if a.action in ('brief','status','digest','snapshot'):
        out=concise(v,a.action=='digest')
        if a.action=='snapshot' and a.write:
            m.need(not v['issues'] and d,'先核对异常或选择有效任务')
            m.need(not sensitive(out),'摘要含敏感线索，保留内存视图，不生成额外副本')
            with m.lock(root):
                now=m.scan(root,s if '_count' in s else None)
                m.need(s['base']==now['base'] and not overview(root,now,a.task,a.for_version)['issues'],'资料已经变化')
                folder=m.INDEX+'/读取进度/AWM-state'
                m.make(root,folder)
                payload=m.encode(out)
                path=folder+'/'+m.sha(payload)+'.json'
                if not m.exists(m.safe(root,path)):
                    m.create(root,path,payload)
                m.need(m.rawfile(m.safe(root,path))==payload,'同名快照有差异')
                out['snapshot']=path
        return out
    if a.action=='pending':
        rows=[]
        tasks={x['data']['task']:x for x in scoped}
        why,_=evaluated or evaluate(root,tasks,[a.task] if a.task else None,records=scoped)
        grouped={k:[] for k in tasks}
        for row in scoped:
            grouped[row['data']['task']].append(row)
        for k,x in tasks.items():
            if a.task and a.task!=k:
                continue
            if x['data']['status'] not in DONE or k in why:
                b=opt(x)
                allowed=((not a.task or not v['issues']) and not v['as_of'] and x['data']['status'] in stages.OPEN and k not in why and
                         not s['pending'] and not s['issues'] and not s['gaps'] and m.reviewed(s)
                         and not stages.stalled(stages.replay(grouped[k],k)))
                rows.append(dict(field_summary(x,allow_next=allowed),updated=x['time'],waiting=b.get('waiting','未记录'),
                      criteria=b.get('criteria','未记录'),review=why.get(k,[]),deadline=b.get('deadline')))
        return dict(paged(rows,a),issues=v['issues'])
    if a.action=='lessons':
        m.need(d,'请指定有效任务')
        rows=[dict(record=r['source_record'],field=r['key'],value=r['value'],reason=r['reason'])
              for r in v['reference_only'] if r.get('kind')=='rejected']
        for event in reversed(scoped):
            data=event['data']
            if data['task']==v['selected']:
                for field,value in data.get('details',{}).items():
                    if field in ('失败尝试','已否决','否决原因','rejected'):
                        rows.append(dict(record=ref(event),field=field,value=value,historical=True))
        if a.query is not None:
            terms=c.keywords(a.query)
            rows=[r for r in rows if all(t in c.normalize(c.display(r)) for t in terms)]
        return dict(paged(rows,a),selected=v['selected'],issues=v['issues'],
                    note='历史经验只作线索，需核实版本、适用条件和后续修订。')
    if a.action=='decisions':
        rows=decisions(dict(s,records=scoped),v['selected'],v['version'])
        if a.query is not None:
            rows=c.decision_matches(rows,a.query)
        return dict(paged(rows,a),issues=v['issues'],selected=v['selected'])
    if a.action=='timeline':
        rows=[dict(record=ref(x),task=x['data']['task'],time=x['time'],status=x['data']['status'],
               change=short(x['data']['change'],140),acceptance=opt(x).get('acceptance')) for x in scoped
               if (not a.year or x['time'].startswith('%04d-'%a.year)) and
               (not a.task or x['data']['task']==a.task)]
        return dict(paged(rows,a),issues=v['issues'])
    if a.action=='handoff':
        # Only enumerated states, synthetic labels and counts may leave this projection.
        return dict(skill=m.SKILL,records=len(history(s)),pending=len(s['pending']),
            tasks=[dict(item=i,record=ref(x),status=x['data']['status'],files=len(x['files']))
                   for i,x in enumerate(latest(s).values(),1)],needs_review=bool(v['issues']),
            note='仅统计，不含任务原文、账号、路径或经营数据。重新接手仍需在受控项目读取原件。')
    raise m.Stop('未知操作')
