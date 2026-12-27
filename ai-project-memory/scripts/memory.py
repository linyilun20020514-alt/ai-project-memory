"""Local, append-only project records. Python 3.9+. No network or third-party dependencies."""
from release import native,logical,resolved,children
from functools import lru_cache
def ThreadPoolExecutor(*args,**kw):
    from concurrent.futures import ThreadPoolExecutor as Pool
    return Pool(*args,**kw)

import contextlib
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import errno
import ntpath
import sys
import time
from datetime import datetime

SKILL = '3.4.0'
FORMAT = 3
INDEX = '工作区索引'
HISTORY = INDEX + '/历史'
SYS = INDEX + '/AWM'
META = SYS + '/project.json'
PROOF = SYS + '/receipts'
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}')
FILE = re.compile(r'H([0-9]+)_(\d{8}-\d{6})_([a-f0-9]{32})_记录\.md')
PREFIX = '# AI Workflow Memory / '
STATUSES = '待开始 进行中 暂停 受阻 待确认 待验收 已完成 已取消'.split()
KEYS = 'request base task title goal status change done remaining checkpoint next verify'.split()
OPTIONAL = 'artifacts details rules review focus'.split()
RULE = 'scope key value source reason'.split()
KEY_SET = frozenset(KEYS)
ALL_FIELDS = frozenset(KEYS+OPTIONAL)
RULE_SET = frozenset(RULE)
RULE_ALL = frozenset(RULE+['kind','until'])
HEX32 = re.compile('[a-f0-9]{32}')
HEX64 = re.compile('[a-f0-9]{64}')
SECRET = re.compile(r'(?i)(?:\b(?:password|passwd|secret|api[ _-]?key|cookie|authorization|access[ _-]?token|token)\b|密码|验证码|密钥|令牌|支付凭证)\s*["' + "'" + r']?\s*[:=：]\s*\S+|bearer\s+[A-Za-z0-9._-]{8,}|sk-[a-zA-Z0-9_-]{15,}|-----BEGIN [^-\n]*PRIVATE KEY|https?://\S+[?&](?:sig|key|token|signature)=')
MASK_VALUES = frozenset({'***', '[redacted]', '<redacted>', 'redacted', '已脱敏', '已隐藏', '掩码',
                         '不记录', '见源文件', '按引用', '已删除', '未记录', '待补充'})

# Every full SECRET regex match contains at least one of these literals after
# case folding. This list is intentionally a superset: it may send harmless
# text to the full regex, but it must never skip text that the regex rejects.
_SECRET_HINTS = ('password','passwd','secret','api','cookie','authorization','access','token',
                 '密码','验证码','密钥','令牌','支付凭证','bearer','sk-','-----begin',
                 '?sig=','&sig=','?key=','&key=','?token=','&token=','?signature=','&signature=')

def _secret_possible(text):
    # Python's IGNORECASE also folds U+0130/U+0131 to i; casefold covers long s
    # and Kelvin sign. Replacing the two dotted/dotless I forms keeps the
    # filter a strict superset of regex hits for ASCII keywords.
    folded=text.replace('\u0131','i').replace('\u0130','i').casefold()
    return any(hint in folded for hint in _SECRET_HINTS)

def _mask_spans(piece):
    """Split a credential match at its first key/value separator."""
    body=piece
    m2=re.search(r'[:=：]', body)
    if m2:
        return body[m2.end():]
    m2=re.match(r'(?i)(?:bearer|sk-)\s*', body)
    return body[m2.end():] if m2 else body

def _plain_value(raw):
    """Normalise a credential value; a JSON string ends at its closing quote."""
    text=raw.strip()
    if text.startswith('"'):
        i=1
        while i<len(text):
            if text[i]=='\\' and i+1<len(text):
                i+=2
                continue
            if text[i]=='"':
                after=text[i+1:]
                if not after or after[0] in ',}];；，。':
                    return text[1:i].strip().strip('\'\\ `},')
                break
            i+=1
        return text[1:].strip().strip('\'\\ `},')
    if text.startswith('\\"'):
        i=2
        while i<len(text):
            if text[i]=='"':
                bs=0
                j=i-1
                while j>=2 and text[j]=='\\':
                    bs+=1
                    j-=1
                if bs%2==0:
                    return text[2:i].strip().strip('\'\\ `},')
                if ((bs-1)//2)%2==0:
                    after=text[i+1:]
                    if not after or after[0] in '",}];；，。':
                        return text[2:i-1].strip().strip('\'\\ `},')
                    break
            i+=1
        m_end=re.search(r'(?<!\\)(?:\\\\)*"',text[2:])
        if m_end:
            return text[:2+m_end.end()-1].strip().strip('\'\\ `},')
        return text.strip().strip('\'\\ `},')
    m_end=re.search(r'(?<!\\)(?:\\\\)*"',text)
    if m_end:
        text=text[:m_end.end()-1]
    return text.strip().strip('"\'\\ `},')

def secret_hit(text, *, legacy_mask=False):
    """Detect credential-shaped text while allowing explicitly labelled masks."""
    if not _secret_possible(text):
        return False
    for match in SECRET.finditer(text):
        piece = match.group(0)
        if re.match(r'(?i)bearer\s|sk-|-----BEGIN|https?://', piece):
            return True
        raw_value = _plain_value(_mask_spans(piece))
        if legacy_mask and '***' in raw_value:
            continue
        # A mask must be a complete value. Do not treat a visible prefix/suffix as redacted.
        value=re.split(r'[;；，。]',raw_value,1)[0].rstrip('"\'\\ ')
        if value.strip().casefold() in MASK_VALUES:
            continue
        return True
    return False

class Stop(Exception):
    pass

def need(ok, why):
    if not ok:
        raise Stop(why)

def new_id():
    """Import the UUID helper only on the write paths that allocate identifiers."""
    import uuid
    return uuid.uuid4().hex

def sha(data):
    return hashlib.sha256(data).hexdigest()

def encode(x):
    try:
        return json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    except ValueError as exc:
        raise Stop('JSON 包含不可编码的值或非有限数字') from exc

def pairs(items):
    d=dict(items)
    need(len(d)==len(items),'JSON 有重复字段')
    return d

def load(raw):
    def bad(_):
        raise Stop('不支持非有限数字')
    def finite(text):
        value=float(text)
        need(math.isfinite(value),'不支持非有限数字')
        return value
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=bad,parse_float=finite)

def database_temp():
    import tempfile
    # Reserve room for both the database and its journal. Keep the host's directory.
    parent=Path(tempfile.gettempdir())
    # TEMP itself may already use an extended local name. UTF-8 byte length
    # catches CJK-heavy TEMP paths that are short in characters but long in bytes.
    local=logical(parent)
    extended=os.name=='nt' and (len(str(parent))>=100 or len(str(parent).encode('utf-8'))>=140
                                or parent!=local)
    return tempfile.TemporaryDirectory(dir=native(local,force=extended))

def database_connection(path,*,readonly=False):
    """Open only a database_temp child. Preserve immutable reads on VFS retry."""
    import sqlite3
    from urllib.parse import quote
    def uri():
        return 'file:'+quote(str(path),safe='') if os.name=='nt' else path.as_uri()
    mode='mode=ro&immutable=1' if readonly else 'mode=rwc'
    try:
        if readonly:
            return sqlite3.connect(uri()+'?'+mode,uri=True)
        return sqlite3.connect(str(path))
    except sqlite3.OperationalError as exc:
        # The default Windows VFS can exhaust its UTF-8 path budget even
        # with an extended name. Python <3.11 has no sqlite_errorcode.
        if not (os.name=='nt' and str(path).startswith('\\\\?\\')
                and getattr(exc,'sqlite_errorcode',14)&255==14):  # SQLITE_CANTOPEN
            raise
        return sqlite3.connect(uri()+'?'+mode+'&vfs=win32-longpath',uri=True)

def staging(parent):
    import tempfile
    return logical(Path(tempfile.mkdtemp(prefix='.awm-incomplete-',dir=str(native(parent,force=True)))))

def linked(path):
    return linked_stat(native(path).lstat())

def linked_stat(s):
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, 'st_file_attributes', 0) & 1024)

def root_for(value):
    p = Path(value)
    need(not str(p).startswith('\\\\'), "请使用本机盘符路径，不要手动添加设备前缀")
    need(p.is_absolute() and '..' not in p.parts and p.parent != p, '请指定项目绝对路径，禁止磁盘根目录或向上跳转')
    if native(p).is_dir() and linked(p):
        info=native(p).lstat()
        if os.name=='nt' and not stat.S_ISLNK(info.st_mode):
            raise Stop('找不到项目：该目录被识别为云盘占位或链接目录（重解析点，非普通本地目录）。'
                       '请核对是否为云同步占位/联接目录，并改为本地离线目录后重试')
        raise Stop('找不到项目，或项目是链接')
    need(native(p).is_dir(), '找不到项目，或项目是链接')
    actual = resolved(p,strict=True)
    need(actual == p, '请使用已确认的本地真实项目路径')
    return actual

def parent_for(value):
    """Existing local directory usable as a parent (a drive root is allowed)."""
    p = Path(value)
    need(not str(p).startswith('\\\\'), "请使用本机盘符路径，不要手动添加设备前缀")
    need(p.is_absolute() and '..' not in p.parts, '请指定本机绝对父目录')
    need(native(p).is_dir() and not linked(p), '父目录不存在，或是链接/重解析点')
    actual = resolved(p,strict=True)
    need(actual == p, '请使用已确认的本地真实父目录')
    return actual

@lru_cache(maxsize=4096)
def reserved(part):
    # Keep checking for Windows-only names on other systems as well.
    if hasattr(ntpath,'isreserved'):
        return ntpath.isreserved(part)
    return PureWindowsPath(part).is_reserved()

def safe(root, rel):
    need(isinstance(rel, str) and rel and '\\' not in rel and ':' not in rel and
         all(v not in ('.','..','') and not v.endswith((' ','.')) for v in rel.split('/'))
         and not any(reserved(v) for v in rel.split('/')), '只允许项目内使用 / 的普通相对路径')
    # During first directory creation Windows can temporarily resolve only
    # a prefix. Recheck all components on each attempt, never skip containment.
    for attempt in range(3):
        p=root
        for part in rel.split('/'):
            p=p/part
            try:
                need(not linked(p),'拒绝访问链接或重解析点')
            except FileNotFoundError:
                pass
        if root in resolved(p).parents:
            return p
        if os.name!='nt':
            break
        time.sleep(.015)
    raise Stop('路径越界')

def exists(path):
    try:
        native(path).lstat()
        return True
    except (FileNotFoundError,NotADirectoryError):
        return False

def protection_marker(root):
    """Cheap equivalent of guard.marker without importing the full vault module."""
    return exists(safe(root,SYS+'/protected.json')) or exists(safe(root,SYS+'/protecting.json'))

def rawfile(p):
    s = native(p).lstat()
    need(stat.S_ISREG(s.st_mode) and not linked_stat(s) and s.st_nlink == 1, '文件类型、链接数或路径异常')
    with native(p).open('rb') as f:
        need(os.path.samestat(s, os.fstat(f.fileno())), '打开时文件发生变化')
        return f.read()

def replace_checked(root,source,target):
    # Retry transient Windows sharing violations, never a whole commit.
    for i in range(7):
        try:
            dest=safe(root,target)
            os.replace(native(safe(root,source)),native(dest))
            sync_dir(dest.parent)
            return
        except PermissionError as exc:
            if i==6 or getattr(exc,'winerror',None) not in (5,32,33):
                raise
            time.sleep(.02*(2**i))

def make(root, rel):
    p = safe(root, rel)
    native(p).mkdir(parents=True, exist_ok=True)
    return safe(root, rel)

def sync_dir(folder):
    if os.name!='nt':
        fd=os.open(folder,os.O_RDONLY|getattr(os,'O_DIRECTORY',0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

def scratch(name):
    return bool(re.fullmatch(r'\.awm-[0-9a-f]{32}\.lock',name))

def publish_new(src,dst):
    # Neither immutable history nor an unexpected competing file may be replaced.
    if os.name=='nt':
        for i in range(7):
            try:
                os.rename(native(src),native(dst))
                return
            except PermissionError as exc:
                if i==6 or getattr(exc,'winerror',None) not in (5,32,33):
                    raise
                time.sleep(.02*(2**i))
    if sys.platform.startswith('linux') or sys.platform=='darwin':
        import ctypes
        libc=ctypes.CDLL(None,use_errno=True)
        if sys.platform=='darwin':
            rc=libc.renamex_np(os.fsencode(src),os.fsencode(dst),4)
        elif hasattr(libc,'renameat2'):
            rc=libc.renameat2(-100,os.fsencode(src),-100,os.fsencode(dst),1)
        else:
            rc=None
        if rc==0:
            return
        if rc is not None and ctypes.get_errno() not in (errno.ENOSYS,errno.EINVAL,errno.EOPNOTSUPP,getattr(errno,'ENOTSUP',errno.EOPNOTSUPP)):
            code=ctypes.get_errno()
            raise OSError(code,os.strerror(code),str(dst))
    # Other POSIX platforms (and filesystems without RENAME_NOREPLACE) fail
    # closed on an interrupted hard-link publication.
    os.link(src,dst)
    src.unlink()

def create(root, rel, data):
    dest=safe(root,rel)
    if exists(dest):
        raise FileExistsError(str(dest))
    temp=dest.with_name('.awm-'+new_id()+'.lock')
    name=temp.relative_to(root).as_posix()
    fd=os.open(native(safe(root,name)),os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,'O_BINARY',0),0o600)
    try:
        with os.fdopen(fd,'wb') as f:
            need(f.write(data)==len(data),'写入长度不符')
            f.flush()
            os.fsync(f.fileno())
        need(rawfile(safe(root,name))==data,'临时文件回读失败')
        publish_new(safe(root,name),safe(root,rel))
        sync_dir(dest.parent)
        need(rawfile(safe(root,rel))==data,'已写入待核验，禁止盲重试')
    finally:
        if exists(temp):
            for attempt in range(7):
                try:
                    native(safe(root,name)).unlink()
                    break
                except PermissionError as exc:
                    if attempt==6 or getattr(exc,'winerror',None) not in (5,32,33):
                        raise
                    time.sleep(.02*(2**attempt))
                except FileNotFoundError:
                    break

@contextlib.contextmanager
def lock(root):
    make(root, SYS)
    p = safe(root, SYS + '/writer.lock')
    before=native(p).lstat() if exists(p) else None
    if before:
        need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and not linked(p),'写锁路径异常')
    # Two processes racing to create writer.lock can transiently see
    # PermissionError on Windows; a short backoff retry is safe here because
    # the actual mutual exclusion is the byte lock acquired below.
    stream=None
    for attempt in range(7):
        try:
            stream=native(p).open('a+b')
            break
        except PermissionError as exc:
            if attempt==6 or os.name!='nt' or getattr(exc,'winerror',None) not in (5,32,33):
                raise
            time.sleep(.02*(2**attempt))
    with stream as f:
        opened=os.fstat(f.fileno())
        need(stat.S_ISREG(opened.st_mode) and opened.st_nlink==1 and
             os.path.samestat(opened,native(safe(root,SYS+'/writer.lock')).lstat()) and
             (before is None or os.path.samestat(before,opened)), '写锁文件已变化')
        if os.name=='nt':
            import msvcrt
        else:
            import fcntl
        deadline=time.monotonic()+LOCK_SECONDS
        while True:
            try:
                if os.name=='nt':
                    f.seek(0)
                    msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
                else:
                    fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES,errno.EAGAIN,errno.EDEADLK) and getattr(exc,'winerror',0)!=33:
                    raise
                left=deadline-time.monotonic()
                need(left>0,'等待写锁超时，另一会话可能正在写入。核对原请求和最新状态。')
                time.sleep(min(left,.05))
        yield

LOCK_SECONDS=120.0

def valid_text(s):
    return isinstance(s, str) and bool(s.strip()) and '\x00' not in s

@lru_cache(maxsize=64)
def version_tuple(label):
    return tuple(map(int,label.split('.'))) if re.fullmatch(r'[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}',label) else ()

def supports(d, since):
    # Recognize a feature by its introduction, independent of the reader version.
    label=d.get('skill','')
    if not isinstance(label,str):
        return False
    return d.get('format',FORMAT)==3 and version_tuple(label)>=since

def validate(p, *, legacy_mask=False, locate=False):
    need(isinstance(p,dict) and set(p)>=KEY_SET and set(p)<=ALL_FIELDS, '字段缺失或未知，请核对存档模板')
    need(all(valid_text(p[k]) for k in KEYS), '必填字段必须是非空文本')
    need(ID.fullmatch(p['request']) and ID.fullmatch(p['task']), '请求和任务 ID 仅用字母、数字、短横线和下划线')
    need(p['status'] in STATUSES and HEX64.fullmatch(p['base']), '状态或读取凭据格式不正确')
    need(isinstance(p.get('focus', True),bool), 'focus 应为布尔值')
    need(isinstance(p.get('artifacts',[]),list) and isinstance(p.get('rules',[]),list)
         and isinstance(p.get('details',{}),dict), 'artifacts 和 rules 用数组，details 用对象')
    if 'review' in p:
        need(isinstance(p['review'],str) and HEX64.fullmatch(p['review']), '旧版核对摘要格式不正确')
    seen = set()
    for r in p.get('rules', []):
        need(isinstance(r,dict) and set(r)>=RULE_SET and set(r)<=RULE_ALL, '规则字段不匹配')
        need(all(valid_text(r[k]) for k in set(r)-{'value'}) and
             (r['value'] is None or valid_text(r['value'])), '规则需有范围、键、来源和事实依据')
        need(r['scope'] in ('project','task','version','once') and
             r.get('kind','requirement') in ('requirement','decision','rejected','idea','hypothesis','preference','fact','correction'), '不支持的规则范围或类别')
        if r['scope']=='version':
            need('until' in r, '版本规则须注明适用的具体版本')
        k=(r['scope'],r.get('until'),r['key'])
        need(k not in seen, '同次修改存在重复规则键')
        seen.add(k)
    try:
        text=json.dumps(p,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)
    except ValueError as exc:
        raise Stop('JSON 包含不可编码的值或非有限数字') from exc
    if secret_hit(text,legacy_mask=legacy_mask):
        if locate:
            hits=wf.sensitive_detail(p)
            if hits:
                raise Stop('疑似含有凭证，先脱敏后重试｜定位：'+'；'.join(hits[:6]))
        raise Stop('疑似含有凭证，先脱敏后重试')

def digest_file(path,*,copy_to=None):
    h = hashlib.sha256()
    s = native(path).lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and not linked(path), '只核对普通项目文件')
    with native(path).open('rb') as f:
        need(os.path.samestat(s,os.fstat(f.fileno())), '文件发生替换')
        for part in iter(lambda:f.read(1024*1024), b''):
            h.update(part)
            if copy_to is not None:
                need(copy_to.write(part)==len(part),'副本写入长度不符')
    again = native(path).lstat()
    need(os.path.samestat(s,again) and s.st_size==again.st_size and s.st_mtime_ns==again.st_mtime_ns, '成果核对期间发生变化')
    return h.hexdigest()

def evidence(root, refs):
    need(all(valid_text(x) and x.split('/')[0] not in (INDEX,'历史存档') for x in refs), '仅填需要接手的业务文件相对路径')
    return {r:digest_file(safe(root,r)) for r in refs}

def render(d):
    return (PREFIX+str(FORMAT)+'\n\n~~~json\n'+json.dumps(d, ensure_ascii=False, indent=2)+
            '\n~~~\n\nEND_OF_INDEX_'+d['id']+'\n').encode()

@lru_cache(maxsize=1024)
def cached_record(raw,name):
    return parse_record(raw,FILE.fullmatch(name))

# Reader checks the original byte representation, including object order and
# whitespace. The writer stays on stdlib json.dumps(indent=2). Never parse by
# stripping whitespace or accepting alternative, unverified serializations.
_quote=json.encoder.encode_basestring
@lru_cache(maxsize=64)
def _padding(level):
    return '\n'+'  '*level

def _pretty(value,level=0):
    t=type(value)
    if t is str:
        return _quote(value)
    if t is dict:
        if not value: return '{}'
        child=level+1
        pad=_padding(child)
        return '{'+pad+(','+pad).join(_quote(k)+': '+(_quote(v) if type(v) is str else _pretty(v,child))
                                        for k,v in value.items())+_padding(level)+'}'
    if t is list:
        if not value: return '[]'
        child=level+1
        pad=_padding(child)
        return '['+pad+(','+pad).join(_pretty(v,child) for v in value)+_padding(level)+']'
    if value is None: return 'null'
    if t is bool: return 'true' if value else 'false'
    if t is int: return str(value)
    return json.dumps(value,ensure_ascii=False,allow_nan=False)

def _matches_record(text,doc):
    try:
        return text==(PREFIX+str(FORMAT)+'\n\n~~~json\n'+_pretty(doc)+
                      '\n~~~\n\nEND_OF_INDEX_'+doc['id']+'\n')
    except RecursionError:
        return render(doc)==text.encode('utf8')

def _record_outer(raw, match, *, text=None):
    """Parse and authenticate structural bytes without validating business fields."""
    s = raw.decode('utf8') if text is None else text
    need(s.startswith(PREFIX+str(FORMAT)+'\n\n~~~json\n') and match,'记录格式不受支持或文件名不匹配')
    d = load(s.split('\n~~~json\n',1)[1].rsplit('\n~~~\n',1)[0])
    need(isinstance(d,dict), '记录外层结构异常')
    required={'project','format','skill','id','n','prev','chain','legacy','time','files','data'}
    need(set(d) in (required,required|{'quick_hash'}), '记录外字段缺失或未知')
    need(isinstance(d['project'],str) and HEX32.fullmatch(d['project']) and
         isinstance(d['id'],str) and HEX32.fullmatch(d['id']) and
         isinstance(d['chain'],str) and HEX64.fullmatch(d['chain']) and
         isinstance(d['legacy'],str) and HEX64.fullmatch(d['legacy']) and
         (d['prev'] is None or isinstance(d['prev'],str) and HEX32.fullmatch(d['prev'])),
         '记录身份或链标识格式异常')
    need(isinstance(d['skill'],str) and valid_text(d['skill']) and isinstance(d['time'],str) and valid_text(d['time']) and
         isinstance(d['files'],dict) and all(isinstance(k,str) and k and isinstance(v,str) and HEX64.fullmatch(v)
                                             for k,v in d['files'].items()),
         '记录时间、版本或文件指纹结构异常')
    need('quick_hash' not in d or isinstance(d['quick_hash'],str) and HEX64.fullmatch(d['quick_hash']),
         '快速保存指纹格式异常')
    need(d['id']==match[3] and type(d['n']) is int and 0<d['n']<10**30 and d['n']==int(match[1]) and d['format']==FORMAT and
         _matches_record(s,d), '记录正文、结束标识或编码不一致')
    return d

def parse_record(raw, match, *, text=None, recovery=False):
    d = _record_outer(raw, match, text=text)
    data=d['data']
    if recovery:
        data=repairable_data(data)
    validate(data,legacy_mask=(d['skill']=='3.0.0'))
    return d

def _nul_fields(value, prefix='data'):
    found=[]
    if isinstance(value,dict):
        for key,item in value.items():
            ks=str(key)
            if isinstance(key,str) and '\x00' in key:
                found.append((prefix+'.<key>',key.count('\x00')))
            found.extend(_nul_fields(item,prefix+'.'+ks.replace('\x00','\u2400')))
    elif isinstance(value,list):
        for i,item in enumerate(value):
            found.extend(_nul_fields(item,prefix+'['+str(i)+']'))
    elif isinstance(value,str) and '\x00' in value:
        found.append((prefix,value.count('\x00')))
    return found

def repairable_data(data):
    need(isinstance(data,dict),'旧记录业务结构异常')
    clean=dict(data)
    for k in KEYS:
        if isinstance(clean.get(k),str):
            clean[k]=clean[k].replace('\x00','\u2400')
    need(not _nul_fields(clean),'自定义字段或规则包含 NUL，拒绝自动替换')
    return clean


def inspect_raw_records(root):
    """Read-only diagnostics for records the strict reader refuses.

    Only structural metadata and invalid field names/counts are returned; no
    record text, NUL-bearing value, or candidate task goal is emitted. Source
    bytes, receipts and chain links are never changed.
    """
    loose = not packed(root)
    anomalies=[]; count=0; prior=None; chain='0'*64; container=None
    if loose:
        for rel in sorted(walk(root,[]),key=order):
            name=rel.rsplit('/',1)[-1]
            if not FILE.fullmatch(name):
                continue
            raw=rawfile(safe(root,rel))
            match=FILE.fullmatch(name)
            try:
                d=_record_outer(raw,match,text=raw.decode('utf8'))
                d.update(path=rel,hash=sha(raw))
                proof_raw=rawfile(safe(root,PROOF+'/'+d['id']+'.json'))
                proof_ok=receipt_matches(load(proof_raw),d)
            except Exception as exc:
                anomalies.append({'path':rel,'error':str(exc) if isinstance(exc,Stop) else type(exc).__name__})
                continue
            count+=1
            issues=[]
            if (d['prev'],d['chain'])!=(prior or (None,'0'*64)):
                issues.append('前序断链或链摘要不一致')
            if not proof_ok:
                issues.append('回执不匹配')
            try:
                validate(d['data'],legacy_mask=(d['skill']=='3.0.0'))
                valid=True
            except Stop as exc:
                valid=False; issues.append(str(exc))
            nuls=_nul_fields(d['data'])
            if not valid or nuls or issues:
                row={'record':'H%06d'%d['n'],'id':d['id'],'skill':d.get('skill'),
                     'time':d.get('time'),'path':rel,'issues':issues,
                     'nul_fields':[{'field':f,'count':n} for f,n in nuls]}
                anomalies.append(row)
            prior=(d['id'],sha(encode([chain,d['id'],sha(raw)])))
            chain=prior[1]
    else:
        doc,key=archive.manifest(root)
        container={'key':key,'count':doc['count'],'segments':len(doc['segments'])}
        last=0
        for seq,row in enumerate(archive.frames(root,doc)):
            try:
                need(isinstance(row,list) and len(row)==3 and all(isinstance(v,str) for v in row),'归档行格式异常')
                name,body,proof_text=row
                d=_record_outer(body.encode('utf8'),FILE.fullmatch(name.rsplit('/',1)[-1]),text=body)
                d.update(path=name,hash=sha(body.encode('utf8')))
                proof_ok=receipt_matches(load(proof_text),d)
            except Exception as exc:
                anomalies.append({'path':'segment:%d'%seq,'error':str(exc) if isinstance(exc,Stop) else type(exc).__name__})
                continue
            # Ordered ids may legally jump over numbers used by legacy files.
            if d.get('n',0)<=last:
                anomalies.append({'record':'H%06d'%d.get('n',0),'id':d.get('id'),'issues':['归档编号不连续'],
                                  'skill':d.get('skill'),'time':d.get('time'),'nul_fields':[]})
            else:
                last=d['n']
            count+=1
            issues=[]
            if (d['prev'],d['chain'])!=(prior or (None,'0'*64)):
                issues.append('前序断链或链摘要不一致')
            if not proof_ok:
                issues.append('回执不匹配')
            try:
                validate(d['data'],legacy_mask=(d['skill']=='3.0.0'))
                valid=True
            except Stop as exc:
                valid=False; issues.append(str(exc))
            nuls=_nul_fields(d['data'])
            if not valid or nuls or issues:
                anomalies.append({'record':'H%06d'%d['n'],'id':d['id'],'skill':d.get('skill'),
                                  'time':d.get('time'),'path':name,'issues':issues,
                                  'nul_fields':[{'field':f,'count':n} for f,n in nuls]})
            prior=(d['id'],sha(encode([chain,d['id'],sha(body.encode('utf8'))])))
            chain=prior[1]
    if container is not None:
        doc,key=archive.manifest(root)
        if (prior is None and doc['head'] is not None) or (prior and (prior[0]!=doc['head'] or chain!=doc['chain'])):
            anomalies.append({'path':'AWM/commit.json','issues':['记录末端与归档提交不一致']})
    return {'source':'segmented' if container else 'loose','records_scanned':count,
            'container':container,'anomalies':anomalies,'read_only':True}

def recovery_source(root):
    """Use the ordinary source verifier, relaxing only the required-text NUL check.
    Original raw bytes, hashes, request IDs, receipts and chain links stay intact.
    """
    need(not exists(safe(root,archive.INIT)),'存在中断的初始化，禁止重建')
    if packed(root):
        doc,key=archive.manifest(root)
        need(load(archive.get(root,archive.SEAL))==dict(current=key),'存在未完成的提交')
        loose=scan_loose(root,container=True)
        need(not exists(safe(root,PROOF)) and not exists(safe(root,archive.TIP)),'发现混合回执或提交位置')
        entries=list(archive.verified_entries(root,doc,recovery=True))
        need(archive.manifest(root)[1]==key,'恢复期间提交发生变化')
        state=archive.apply(root,loose,doc,key,entries)
    else:
        state=archive.verify_tip(root,scan_loose(root,recovery=True))
        if exists(safe(root,archive.TIP)):
            tip=load(archive.get(root,archive.TIP))
            need(tip['id']==state['head'],'散档尾部与已知提交不同，需先人工核查')
    need(state.get('project') and state['records'] and not state['pending'] and
         not state['issues'] and reviewed(state),'项目身份、旧档基线或回执异常，拒绝恢复')
    return state


def walk(root,warnings=None):
    # Inventory only project index locations. Never search other business folders.
    dirs=[INDEX,'历史存档']
    for path in children(root):
        if re.match(r'(?i)^(?:001[_-]|H\d{3,}[_-]|待核号_)',path.name) and path.suffix.lower() in ('.txt','.md','.json'):
            yield path.name
    while dirs:
        folder=dirs.pop()
        p=safe(root,folder)
        if not exists(p):
            continue
        with os.scandir(native(p)) as listing:
            entries=sorted(listing,key=lambda x:x.name)
        for entry in entries:
            item=p/entry.name
            rel=folder+'/'+item.name
            need(not linked_stat(entry.stat(follow_symlinks=False)),'索引目录存在链接或重解析点，需核查')
            if rel in (SYS,INDEX+'/读取进度',INDEX+'/异常记录'):
                continue
            if entry.is_dir(follow_symlinks=False):
                need(not exists(item/'.git') and not exists(item/'工作区索引'/ 'AWM'/'project.json'), '索引中存在嵌套项目，请确认目录')
                dirs.append(rel)
            elif item.name.startswith('续接规则') and folder==INDEX:
                continue
            elif item.suffix.lower() in ('.md','.txt','.json','.jsonl','.markdown'):
                yield rel
            elif item.name not in ('desktop.ini','.DS_Store','Thumbs.db') and item.suffix.lower()!='.lock':
                if re.match(r'(?i)^(?:H\d+|001|待核号|.*_记录\.)',item.name):
                    raise Stop('疑似历史记录格式异常 '+rel)
                if warnings is not None:
                    warnings.append('未分类文件，未读取 '+rel)

def order(rel):
    f=rel.rsplit('/',1)[-1]
    m=re.match(r'^H(\d+)(?:_|-|\.)',f)
    return (1,int(m[1]),rel) if m else (0,0,rel)

def receipt(r):
    return {k:r[k] for k in ('path','id','hash','n','project','prev','chain')}

def receipt_matches(proof,row):
    # Python equality alone accepts true and 1.0 for the first ordinal.
    return isinstance(proof,dict) and type(proof.get('n')) is int and proof==receipt(row)

def batches(root, relative_paths):
    # Keep memory bounded while overlapping disk reads in large folders.
    # Only fast-path canonical filenames in two fixed, checked directories.
    # Recheck every parent for links at each open. rawfile compares the opened
    # file's identity with lstat and rejects links and non-regular files.
    parents={}
    for folder in (HISTORY,PROOF):
        if len(relative_paths)>=24 and any(x.startswith(folder+'/') for x in relative_paths):
            checked=safe(root,folder)
            parents[folder]=(checked,tuple(root.joinpath(*folder.split('/')[:i])
                                           for i in range(1,len(folder.split('/'))+1)))
    def read(rel):
        folder,_,name=rel.rpartition('/')
        if folder in parents and ((folder==HISTORY and FILE.fullmatch(name)) or
                                  (folder==PROOF and re.fullmatch('[0-9a-f]{32}[.]json',name))):
            checked,parts=parents[folder]
            need(not any(linked(p) for p in parts),'历史路径出现链接')
            return rawfile(checked/name)
        return rawfile(safe(root,rel))
    if len(relative_paths)<24:
        for rel in relative_paths:
            yield rel,read(rel)
        return
    for rel,raw in zip(relative_paths,parallel_ordered(read,relative_paths,window=8)):
        yield rel,raw

def parallel_ordered(fn,items,window=4):
    """Bounded, ordered parallel reads without importing concurrent.futures.

    A fixed pool of at most ``window`` reusable worker threads consumes a
    shared queue, so large directories no longer create hundreds of short-lived
    OS threads. Results are yielded strictly in input order; an exception is
    re-raised at its head position. ``finally`` stops the pool, drops queued
    work and joins every worker so no thread outlives the call.
    """
    from collections import deque
    from threading import Condition, Event, Thread
    limit=max(1,window)
    iterator=iter(items)
    boxes=deque()
    queued=deque()
    threads=[]
    lock=Condition()
    state={'stop':False}
    class _Box:
        __slots__=('event','value','error')
        def __init__(self):
            self.event=Event()
            self.value=self.error=None
    def worker():
        while True:
            with lock:
                while not queued and not state['stop']:
                    lock.wait()
                if state['stop'] or not queued:
                    return
                box,item=queued.popleft()
            try: box.value=fn(item)
            except BaseException as exc: box.error=exc
            finally: box.event.set()
    def submit():
        try: item=next(iterator)
        except StopIteration: return False
        box=_Box()
        with lock:
            if state['stop']:
                return False
            boxes.append(box)
            queued.append((box,item))
            if len(threads)<limit:
                thread=Thread(target=worker,daemon=True)
                thread.start()
                threads.append(thread)
            lock.notify()
        return True
    try:
        while len(boxes)<limit and submit():
            pass
        while boxes:
            box=boxes.popleft()
            box.event.wait()
            if box.error is not None:
                raise box.error
            yield box.value
            submit()
    finally:
        with lock:
            state['stop']=True
            queued.clear()
            lock.notify_all()
        for thread in threads:
            thread.join(timeout=5)

def packed(root):
    meta=safe(root,META)
    enabled=exists(meta) and load(rawfile(meta)).get('format')==4
    if not enabled:
        need(not exists(safe(root,archive.INIT)),'分段初始化中断，请重试原 init 或 protect')
        need(not exists(safe(root,archive.SEAL)) and not exists(safe(root,archive.DIR)),
             '缺失分段项目清单或存在混合模式，请核对备份')
    return enabled

def scan(root,reuse=None):
    if reuse is not None and '_count' in reuse:
        return accelerator.recheck(root,reuse)
    if packed(root):
        return archive.scan(root,reuse)
    return archive.verify_tip(root,scan_loose(root))

def scan_loose(root,container=False,omit_proof=None,*,recovery=False):
    meta=safe(root,META)
    project=None
    if not container and exists(meta):
        m=load(rawfile(meta))
        need(type(m['format']) is int and m['format']==FORMAT and re.fullmatch('[a-f0-9]{32}',m['project']), '项目格式不兼容或项目标识损坏')
        project=m['project']
    old,entries,issues,seen,nums=[],[],[],set(),{}
    maximum=0
    refs={}
    by_id={}
    all_items=[]
    warnings=[]
    for rel,raw in batches(root, sorted(walk(root,warnings),key=order)):
        name=rel.rsplit('/',1)[-1]
        h=sha(raw)
        all_items.append((rel,h))
        match=FILE.fullmatch(name)
        num=order(rel)[1]
        if num:
            need(num<10**30, '编号异常')
            maximum=max(num,maximum)
            if num in nums:
                issues.append('重号需核对 '+rel+' '+nums[num])
            nums[num]=rel
        if raw.startswith(PREFIX.encode()) or (match and b'END_OF_INDEX_' not in raw):
            # Cache only exact byte/name matches in this command. Recheck chain and receipts.
            if recovery:
                d=parse_record(raw,match,recovery=True)
            elif len(raw)<=16384:
                from copy import deepcopy
                d=deepcopy(cached_record(raw,name))
            else:
                d=parse_record(raw,match)
            need(project and d['project']==project,'项目标识不匹配，请勿混用项目记录')
            need(d['id'] not in by_id and d['data']['request'] not in seen,'重复记录或请求 ID')
            seen.add(d['data']['request'])
            d.update(path=rel,hash=h)
            entries.append(d)
            by_id[d['id']]=d
        else:
            body=raw.decode('utf-8-sig')
            if not body.strip():
                issues.append('空旧档 '+rel)
            if name.startswith('待核号'):
                issues.append('待核号 '+rel)
            if re.match(r'H\d{6,}_\d{8}-\d{6}_',name):
                rid=name.split('_',3)[2]
                if not body.rstrip().endswith('END_OF_INDEX_'+rid):
                    issues.append('旧档结束标记需核验 '+rel)
            for n in re.findall(r'(?<![0-9A-Za-z])H([0-9]{3,})(?![0-9])',body):
                if len(n)>30:
                    issues.append('旧档引用编号超过上限 '+rel)
                else:
                    refs.setdefault(int(n),rel)
            old.append((rel,h))
    for n in sorted(refs):
        if not container and n>0 and n not in nums:
            issues.append('旧档提及但目录未核实 H'+str(n)+'，来源 '+refs[n])
    maximum=max([maximum]+list(refs))
    old_hash=sha(encode(old))
    prior=None
    chain='0'*64
    for d in entries:
        need(d['prev']==prior and d['chain']==chain, '前序断链、内容已变或分支异常，请核查原始记录')
        chain=sha(encode([chain,d['id'],d['hash']]))
        prior=d['id']
    receipts=safe(root,PROOF)
    receipt_hashes={}
    proven=set()
    if exists(receipts):
        paths=[PROOF+'/'+x.name for x in children(receipts) if not scratch(x.name) or linked(x)]
        for label,raw in batches(root,paths):
            if label==omit_proof:
                continue
            proof=load(raw)
            rid=proof['id']
            need(label==PROOF+'/'+rid+'.json' and rid in by_id and receipt_matches(proof,by_id[rid]), '发现缺失、损坏或被改写的存档，请核对原件和回执')
            receipt_hashes[label]=sha(raw)
            proven.add(rid)
    pending=[d for d in entries if d['id'] not in proven]
    base=sha(encode([str(root),project,all_items,sorted(proven)]))
    gaps=[]
    last=0
    for i in sorted(nums):
        if i>last+1:
            gaps.append([last+1,i-1])
        last=i
    return dict(receipt_hashes=receipt_hashes,project=project,records=entries,legacy=old,legacy_digest=old_hash,
                pending=pending,base=base,chain=chain,head=prior,issues=issues,legacy_refs=refs,
                max_number=maximum,gaps=gaps,items=all_items,warnings=warnings)

def checks(root,files,memo=None):
    changes={}
    seen={}
    for path,h in files.items():
        try:
            f=safe(root,path)
            st=native(f).lstat()
            identity=(st.st_dev,st.st_ino)
            if st.st_ino and identity in seen:
                changes[path]='与另一登记路径指向同一文件，请核对文件角色'
            seen[identity]=path
            # Only share stable reads within one evaluation, never across write phases.
            key=(path,identity,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
            if memo is None or not st.st_ino:
                actual=digest_file(f)
            else:
                need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and not linked_stat(st),'文件类型变化')
                if key not in memo:
                    memo[key]=digest_file(f)
                actual=memo[key]
            if actual!=h:
                changes[path]='内容变动，需重新核对'
        except (OSError,Stop):
            changes[path]='缺失或不可安全核对'
    return changes

def reviewed(s):
    old=s['legacy_digest']
    return (not s['legacy']) if not s['records'] else s['records'][-1]['legacy']==old

def summary(root,s,task=None,version=None):
    return wf.overview(root,s,task,version)

def protocol_copy(root):
    try:
        doc = resolved(Path(__file__)).parents[1] / 'references' / 'protocol.md'
        dest = INDEX+'/续接规则-'+SKILL+'.md'
        raw = native(doc).read_bytes()
        path = safe(root,dest)
        if not exists(path):
            create(root,dest,raw)
        if rawfile(path)==raw:
            return dest
        return '同名规则已存在且内容不同，原件已保留'
    except (OSError, Stop):
        return '未能核验规则副本，项目存档另行核对'

def confirm(root,d):
    make(root,PROOF)
    create(root,PROOF+'/'+d['id']+'.json',encode(receipt(d)))
    archive.pin(root,d)

def report(root,d,result,copy=None,post=None,verified=None):
    if verified is None:
        verified=scan(root)
    same=next((x for x in verified['records'] if x['id']==d['id']),None)
    need(same and same==d and d not in verified['pending'], '记录或回执未通过复查')
    changes=checks(root,d['files'])
    safe_prefix={r['id'] for r in wf.history(verified)}
    need(d['id'] in safe_prefix,'前序缺少回执，不能确认后续记录为有效记忆')
    if post is not None:
        post['verified']=verified
    return dict(result=result,protocol=copy,project=d['project'],id=d['id'],number=d['n'],
                request=d['data']['request'],path=d['path'],sha256=d['hash'],
                records=verified.get('_count',len(verified['records'])),legacy_count=len(verified['legacy']),
                item_count=verified.get('_count',len(verified['records']))+len(verified['legacy']),
                total=verified.get('_count',len(verified['items'])),base=verified['base'],verified_record=d['data'],
                changed_since=changes,semantic_check='需核对变动或缺失' if changes else '仅结构和文件校验',
                scope='正文逐字节回读、标识、前序、结束标记及回执。请核对需求语义。')

def find_request(s, request):
    return next((d for d in s['records'] if d['data']['request']==request),None)

def first_attempt(root,s):
    if s['project'] and not s['records'] and not s.get('packed') and not exists(safe(root,archive.TIP)):
        plan=load(rawfile(safe(root,META))).get('first')
        if plan and plan.get('base')==sha(encode([str(root),None,s['items'],[]])):
            return plan

def preflight(root,p,s,known=None,quick_hash=None,workspace=None):
    """Shared by dry runs and real writes. Never creates a directory or a lock."""
    validate(p,locate=True)
    if guard.active.get():
        guard.check_intent(guard.active.get(),p)
    prior=find_request(s,p['request'])
    if prior:
        need(encode(prior['data'])==encode(p),'请求 ID 已用于其他内容，请查原回执')
        if quick_hash and 'quick_hash' in prior:
            need(prior['quick_hash']==quick_hash,'同一请求 ID 的快速保存参数不一致')
        if prior not in s['pending']:
            need(prior in wf.history(s),'前序缺少回执，先核对记录')
            return prior,prior['files']
        files=evidence(root,p.get('artifacts',[]))
        need(prior['id']==s['head'] and prior['files']==files and len(s['pending'])==1
             and not s['issues'] and reviewed(s),'中断存档或成果有变化，需人工核对')
        return prior,files
    need(s['max_number']+1<10**30,'编号达到上限，请保留原档并核对')
    retry=first_attempt(root,s)
    if p['base']!=s['base'] or (retry and p['request']==retry['request']):
        need(retry and retry['request']==p['request'] and retry['digest']==sha(encode([p,quick_hash]))
             and retry['base']==p['base'],'项目发生并发变化，保留本轮内容并重新读取合并')
    need(not s['pending'],'存在待核验的写入，先检查原请求')
    need(not s['issues'],'存在重号、残缺或待核号历史，暂停自动分配，请先核实')
    need(('review' not in p and reviewed(s)) or p.get('review')==s['legacy_digest'],
         '请核查旧版原文，建立或更新基线后提供本轮 review')
    files=known if known is not None else evidence(root,p.get('artifacts',[]))
    if p['base']!=s['base'] or (retry and p['request']==retry['request']):
        need(retry['files']==files,'首次建档后成果已变，需重新核对')
    view=(wf.workspace_view(s,workspace) if workspace is not None
          else wf.workspace_view(s,wf.workspace_tag({'data':p})))
    need(not view.get('_workspace_ambiguous'),'工作区身份歧义冲突，暂停写入；只读核对候选记录和完整引用')
    wf.validate_new(root,p,view,files)
    return None,files

def fast_view(root,request=None,write=False,search=None,point=None):
    folder=cache_location.get()
    if folder and packed(root):
        try:
            return accelerator.optional_checkpoint(root,folder,request=request,write=write,search=search,point=point)
        except accelerator.Unsupported:
            pass
    return None

def initial_scan(root,write,request=None):
    # A second process may see a directory being created, a partial receipt
    # or a replacing manifest. Wait for the existing writer and revalidate once.
    try:
        state=guard.read_state(root) or fast_view(root,request,False) or scan(root)
    except (OSError,Stop,ValueError,KeyError):
        if not write or not exists(safe(root,SYS+'/writer.lock')):
            raise
        with lock(root):
            return scan(root)
    # An in-progress first loose commit can have a valid project identity
    # but no record yet. This intermediate state is not a new write basis.
    if (write and not state.get('packed') and state['project']
            and (not state['records'] or state['pending'])
            and exists(safe(root,SYS+'/writer.lock'))):
        with lock(root):
            return scan(root)
    return state

def _git_scope(root):
    identity=safe(root,SYS+'/v3-identity.json')
    if exists(identity) and load(rawfile(identity)).get('git',{}).get('available'):
        return True
    return (any(os.environ.get(k) for k in ('GIT_DIR','GIT_WORK_TREE','GIT_COMMON_DIR','GIT_NAMESPACE'))
            or any(exists(p/'.git') or (exists(p/'HEAD') and exists(p/'objects')) for p in (root,*root.parents)))


def _scope_write(root,p):
    """Do not let legacy writers inherit a Git task from an unscoped view."""
    import apm
    state=scan(root)
    ctx=apm.workspace_context(root,state,with_refs=True)
    ident=apm.require_identity(root,state)
    need(ctx.get('available') and not wf.workspace_conflicts(state,ctx),'工作区身份歧义冲突，暂停写入')
    prior=find_request(state,p.get('request'))
    if prior:
        need(wf.workspace_group(prior,ctx)==ctx["group"],'原请求不属于当前分支')
    raw=prior['data']['base'] if prior else state['base']
    need(p.get('base')==apm.public_base(ctx,raw),'分支或进度已变，请用 apm.py start 后保存')
    details=p.get('details',{})
    need(isinstance(details,dict),'details 应为对象')
    if 'v3_workspace' in details:
        need(wf.workspace_block_identity(details['v3_workspace'])==ctx['group'],'工作区标记冲突')
    block=wf.workspace_block(prior) if prior else apm.current_workspace(root,ctx)
    p=dict(p,base=raw,details=dict(details,v3_workspace=block))
    return p,ctx,apm.write_guard(root,ctx,ident,protected=bool(guard.active.get()))


def save(root,p,*,write=True,initial=None,known=None,quick_hash=None,post=None,
         workspace=None,workspace_check=None):
    if write and not guard.active.get():
        need(not guard.marker(root),'受保护项目需从配置保护库的入口保存')
    validate(p,locate=True)
    if workspace is None and _git_scope(root):
        p,workspace,workspace_check=_scope_write(root,p)
        initial=None
    initial=initial_scan(root,write,p.get('request')) if initial is None else initial
    prior,files=preflight(root,p,initial,known,quick_hash,workspace=workspace)
    if not write:
        return dict(dry_run=True,task=p['task'],request=p['request'],base=p['base'],status=p['status'],
                    artifacts=len(files),rules=len(p.get('rules',[])),
                    plan=('补回执' if prior in initial['pending'] else '复用已有回执') if prior else '追加记录')
    if prior and prior not in initial['pending'] and not archive.unfinished(root,initial,prior):
        checked=scan(root,initial) if '_count' in initial else None
        return report(root,prior,'原请求已核验，未重复写入',post=post,verified=checked)
    with lock(root):
        if '_count' in initial and archive.manifest(root)[1]!=initial['packed']:
            s=fast_view(root,p['request']) or scan(root)
        else:
            s=scan(root,initial if initial.get('packed') else None)
        if workspace_check is not None:
            workspace_check()
        current,bound=preflight(root,p,s,quick_hash=quick_hash,workspace=workspace)
        if current:
            if workspace_check:
                workspace_check()
            if current in s['pending'] or archive.unfinished(root,s,current):
                need(not guard.marker(root),'受保护项目需使用 reconcile 核对')
                if current in s['pending']:
                    confirm(root,current)
                elif s.get('packed'):
                    archive.atomic(root,archive.SEAL,encode(dict(current=s['packed'])))
                    archive.refresh(root,s)
                else:
                    archive.pin(root,current)
            return report(root,current,'原请求已核验，未重复写入',post=post)
        need(not prior and files==bound,'成果或历史在等待写锁时发生变化')
        if workspace_check is not None:
            workspace_check()
        project=s['project'] or new_id()
        if not s['project']:
            first=dict(base=p['base'],request=p['request'],digest=sha(encode([p,quick_hash])),files=bound)
            create(root,META,encode(dict(project=project,format=FORMAT,first=first)))
        now=datetime.now().astimezone()
        n=s['max_number']+1
        rid=new_id()
        d=dict(project=project,format=FORMAT,skill=SKILL,id=rid,n=n,prev=s['head'],chain=s['chain'],
               legacy=s['legacy_digest'],time=now.isoformat(timespec='seconds'),files=files,data=p)
        if quick_hash:
            d['quick_hash']=quick_hash
        rel=HISTORY+'/H%06d_%s_%s_记录.md'%(n,now.strftime('%Y%m%d-%H%M%S'),rid)
        raw=render(d)
        d.update(path=rel,hash=sha(raw))
        guard.before(root,s,d)
        if workspace_check:
            workspace_check()
        if s.get('packed'):
            verified=archive.append(root,s,d,commit_guard=workspace_check) if workspace_check else archive.append(root,s,d)
            need(not checks(root,d['files']),
                 '记录已写入但成果或依赖在提交期间发生变化，未确认成功；先核对原件、verify 和原请求')
            guard.after(root,verified)
            receipt=report(root,d,'已写入并核验',protocol_copy(root),post=post,verified=verified)
            # Legacy cache repair is a post-commit operation. Never publish while
            # inspecting an unvalidated request or before a successful readback.
            if initial.get('_cache_pending') and cache_location.get():
                fast_view(root,write=True)
            return receipt
        make(root,HISTORY)
        create(root,rel,raw)
        need(not checks(root,d['files']),
             '记录已写入但成果或依赖在写锁期间发生变化，未确认回执；先核对原件和原请求，勿直接重试')
        confirm(root,d)
        verified=scan(root)
        guard.after(root,verified)
        return report(root,d,'已写入并核验',protocol_copy(root),post=post,verified=verified)


HANDOFF=('change','done','remaining','checkpoint','next','verify')
def combine(target, additions):
    for k,v in additions.items():
        need(k not in target or encode(target[k])==encode(v),'重复参数值冲突 '+k)
        target[k]=v

def path_list(value,label):
    need(isinstance(value,list) and all(valid_text(x) for x in value),label+' 应为文件路径数组')
    need(len(value)==len(set(value)),label+' 存在重复路径')
    return value

def bindings(root,req,old,box,prior):
    if old and not prior and not wf.roles_known(old):
        need('inputs' in req and 'outputs' in req,'旧档角色不明，请明确核对 inputs 和 outputs')
    roles={}
    pins={}
    for role in ('inputs','outputs'):
        value=req.get(role,[])
        if isinstance(value,dict):
            pins.update(wf.textmap(value,role))
            value=list(value)
        roles[role]=path_list(value,role)
    ins,outs=map(set,(roles['inputs'],roles['outputs']))
    need(not ins & outs,'同一文件不能同时作为输入和输出')
    declared=roles['inputs']+roles['outputs']
    if 'artifacts' in req:
        arts=path_list(req['artifacts'],'artifacts')
        need((ins|outs)<=set(arts),'artifacts 缺少输入或输出文件')
        if 'inputs' in req and 'outputs' in req:
            need(set(arts)==ins|outs,'artifacts 与输入输出并集不一致')
    elif 'inputs' in req or 'outputs' in req:
        arts=declared
    else:
        removed=set(wf.textmap(box.get('missing',{}),'missing'))|set(wf.textmap(box.get('retired',{}),'retired'))
        arts=[k for k in (old['files'] if old else {}) if k not in removed]
    old_inputs=set(wf.opt(old).get('inputs',{}))
    if 'inputs' not in req:
        ins |= (old_inputs & set(arts))-outs
    if prior:
        need(set(arts)==set(prior['files']),'重试的文件清单与原记录不符')
        hashes=prior['files']
    else:
        hashes=evidence(root,arts)
    need(all(hashes[k]==v for k,v in pins.items()),'文件自核对后发生变化，请复核原始依据')
    box['inputs']={k:hashes[k] for k in arts if k in ins}
    box['outputs']={k:hashes[k] for k in arts if k not in ins}
    return arts,hashes

def delta_fields(req,old,focus):
    need(old and old['data']['status']=='进行中','增量仅限已有进行中任务')
    info=wf.opt(old)
    need({**info.get('inputs',{}),**info.get('outputs',{})}==old['files'],'资料角色不全，请完整保存')
    previous=old['data']
    for key in ('done','remaining','next','checkpoint'):
        req.setdefault(key,previous[key])
    req.update(inputs=info.get('inputs',{}),outputs=info.get('outputs',{}),
               focus=req['task']==focus)
    for key in ('basis','notes','level'):
        if key in info:
            req[key]=info[key]
    req['details'].update({k:v for k,v in previous.get('details',{}).items()
                           if k in ('采用版本','参数','历史缺口','定位信息','未决问题')})

def same_checkpoint(old,p,delta=False):
    # Never suppress an event that changes an earlier rule or stage.
    if (not old or p.get('rules') or 'review' in p or 'stages_v1' in p['details']
            or 'acceptance' in p['details'].get('awm13',{})):
        return False
    def stable(data):
        if delta and data is old['data']:
            # Delta never resends original quotes, acceptance events or stage patches.
            # Only compare fields expressible in the delta and the resulting file pins.
            data=dict(data,details={k:v for k,v in data.get('details',{}).items()
                                    if k in p['details']})
            data['rules']=[]
            data.pop('review',None)
            box=dict(data['details'].get('awm13',{}))
            for k in ('acceptance','rechecked','retired','decided_by'):
                box.pop(k,None)
            data['details']['awm13']=box
        return dict({k:v for k,v in data.items() if k not in ('base','request','focus')},
                    focus=data.get('focus',True))
    return encode(stable(p))==encode(stable(old['data']))

def quick_save(root,req,write=True,brief=True,verbose=False,*,delta=False,auto=False,generated=False,
               workspace=None,workspace_check=None):
    """Resolve the original request before consulting current focus or current files."""
    need(isinstance(req,dict) and all(valid_text(k) for k in req),'请求应为 JSON 对象')
    req=dict(req)
    need(all(valid_text(req[k]) for k in KEYS if k in req),'必填字段必须是非空文本')
    if workspace is None and _git_scope(root):
        req,workspace,workspace_check=_scope_write(root,req)
    if delta or auto:
        need({'task','base','request'}<=req.keys(),'增量或自动保存需 task、base、request')
    scoped_keys=set(req)
    if delta or req.get('rules_only'):
        # The unified entry supplies only a workspace tag in these narrow modes.
        meta=req.get('details')
        ws=meta.get('v3_workspace') if isinstance(meta,dict) else None
        if isinstance(ws,dict) and set(meta)=={'v3_workspace'} and wf.workspace_block_ok(ws):
            scoped_keys.discard('details')
    if delta:
        need(scoped_keys<={'task','base','request',*HANDOFF} and
             all(valid_text(req.get(k)) for k in ('change','verify')),
             '增量需本轮 change 和 verify，只可修改断点字段，其他变化用 quick-save')
    unknown=set(req)-set(KEYS+OPTIONAL)-wf.EXTRA-{'rules_only'}
    need(not unknown,'未知字段 '+', '.join(sorted(unknown)))
    if 'rules_only' in req:
        need(not guard.active.get() or not guard.active.get().doc['pending'],'待确认操作需要实际结果')
        need(req['rules_only'] is True and scoped_keys=={'rules_only','task','request','base','change','rules'}
             and isinstance(req['rules'],list) and req['rules'],
             '只改要求需提供 task、request、base、change 和非空 rules，进度变化请用完整保存')
    details=req.get('details',{})
    need(isinstance(details,dict),'details 应为对象')
    details=dict(details)
    nested=details.pop('awm13',{})
    need(isinstance(nested,dict) and set(nested)<=wf.EXTRA,'details.awm13 字段无效')
    combine(req,nested)
    if 'stages_v1' in details:
        need(not generated and all(k in req for k in ('request','base','task')),'阶段变更请提供 request、base 和 task')
    req['details']=details
    supplied='request' in req and not generated
    request=req.setdefault('request',new_id())
    need(valid_text(request) and ID.fullmatch(request),'请求 ID 格式不正确')
    signature=sha(encode(['delta',req] if delta else req))
    s=scan(root) if workspace is not None and workspace.get('available') else initial_scan(root,write,request)
    prior=find_request(s,request)
    retry=first_attempt(root,s)
    if retry and (not supplied or request==retry['request']):
        if not supplied:
            request=req['request']=retry['request']
            signature=sha(encode(req))
        req.setdefault('base',retry['base'])
    if not prior and (s['records'] or s['project'] or s['legacy']):
        need((supplied or (retry and request==retry['request'] and req.get('base')==retry['base'])) and 'base' in req,'已有项目需本次 resume 的 base 和唯一 request（用 id 生成）')
    task_state=(wf.workspace_view(s,workspace) if workspace is not None
                else wf.workspace_view(s,wf.workspace_tag({'data':req})))
    need(not task_state.get('_workspace_ambiguous'),'工作区身份歧义冲突，暂停写入；只读核对候选记录和完整引用')
    records=wf.history(task_state)
    if prior:
        if 'quick_hash' in prior:
            need(signature==prior['quick_hash'],'同一请求 ID 的快速保存参数不一致')
        records=[d for d in records if d['n']<prior['n']]
    focus=next((d['data']['task'] for d in reversed(records) if d['data'].get('focus',True)),None)
    need('task' in req or focus or not records,'已有记录但无焦点，先核对并指定 task')
    task=req.get('task',focus or 'T001')
    need(valid_text(task) and ID.fullmatch(task),'任务 ID 无效')
    old=next((d for d in reversed(records) if d['data']['task']==task),None)
    previous=old['data'] if old else {}
    if (not prior or supports(prior,(2,1,0))) and not delta and not req.get('rules_only'):
        for field in ('参数','采用版本'):
            if field in previous.get('details',{}):
                details.setdefault(field,previous['details'][field])
    modern=not prior or supports(prior,(2,2,1))
    if modern and not delta and not req.get('rules_only') and '未决问题' in previous.get('details',{}):
        details.setdefault('未决问题',previous['details']['未决问题'])
    if delta:
        if not prior:
            need(req['base']==s['base'],'历史已变，重新恢复后合并')
            view=wf.overview(root,task_state,task)
            need(not view['issues'] and not wf.stages.stalled(view['stages'])
                 and not wf.stages.closed(view['stages']),'状态或依据需复核，改用完整保存')
        delta_fields(req,old,focus)
    if req.get('rules_only'):
        need(old,'只改要求需已有任务，首次记录请写清真实断点')
        info=wf.opt(old)
        need({**info.get('inputs',{}),**info.get('outputs',{})}==old['files'],
             '旧档缺少文件角色或指纹，需完整核对')
        if not prior:
            need(req['base']==s['base'],'项目发生变化，先复核当前要求和进度')
        if not prior or prior in s['pending']:
            risks=wf.evaluate(root,wf.latest(task_state),[task],records=wf.history(task_state))[0]
            if risks:
                need(risks=={task:['规则冲突，需核对']},'依据需复核，请用完整保存')
                trial=dict(n=s['max_number']+1,id='trial',path='',data=dict(task=task,rules=req['rules']))
                need(not wf.build_rules(records+[trial],task,info.get('version'))[3],'本次修订未解除冲突')
        # Preserve the previously verified state and file pins, never refresh them.
        req.update({k:previous[k] for k in HANDOFF if k!='change'})
        req.update(inputs=info.get('inputs',{}),outputs=info.get('outputs',{}),
                   level='轻量',focus=(task==focus))
        for key in ('basis','decided_by','notes'):
            if key in info:
                req[key]=info[key]
        # Keep stable context. Do not replay an earlier quote, approval or handoff.
        details.update({k:v for k,v in previous.get('details',{}).items()
                        if k in ('采用版本','参数','历史缺口','定位信息','未决问题')})
    base=req.get('base',prior['data']['base'] if prior else s['base'])
    p=dict(request=request,base=base,task=task,rules=req.get('rules',[]))
    for key in ('title','goal','status'):
        p[key]=req.get(key,previous.get(key,'进行中' if key=='status' else ''))
        need(valid_text(p[key]),'新任务缺少 '+key)
    for key in ('focus','review'):
        if key in req:
            p[key]=req[key]
    if 'focus' not in req and old and (task!=focus if modern else previous.get('focus') is False):
        p['focus']=False
    for key in HANDOFF:
        need(valid_text(req.get(key)),'快速保存缺少 '+key)
        p[key]=req[key]
    # Do not carry over one-time acceptance events or previous rechecks.
    box={k:v for k,v in wf.opt(old).items() if k in
         ('aliases','tags','depends','version','expiry','deadline','criteria','waiting','missing')}
    if p['status']!='待验收':
        box.pop('waiting',None)
    box.update({k:req[k] for k in sorted(wf.EXTRA-{'inputs','outputs'}) if k in req})
    box.setdefault('level','标准')
    p['artifacts'],hashes=bindings(root,req,old,box,prior)
    details['awm13']=box
    p['details']=details
    switching=p.get('focus',True) and task!=focus
    if auto and not prior and not switching and same_checkpoint(old,p,delta):
        preflight(root,p,s,known=hashes,workspace=workspace)
        need(not wf.overview(root,task_state,task)['issues'],'依据或历史需核实')
        return dict(skipped=True,dry_run=not write,result='断点相同，未写入',
                    task=task,existing_id=old['id'],number=old['n'],base=s['base'])
    post={}
    res=save(root,p,write=write,initial=s,known=hashes,quick_hash=signature,post=post,
             workspace=workspace,workspace_check=workspace_check)
    if not write:
        return dict(res,fields=list(HANDOFF),inputs=len(box['inputs']),outputs=len(box['outputs']),
                    old=old['id'] if old else None)
    out=wf.receipt_summary(res) if brief else dict(res)
    out.update(task=task,status=p['status'])
    if verbose:
        out['record_fields']=dict(title=p['title'],goal=p['goal'],status=p['status'],focus=p.get('focus',True))
    try:
        quality_state=(wf.workspace_view(post['verified'],workspace) if workspace is not None
                       else wf.workspace_view(post['verified'],wf.workspace_tag({'data':p})))
        q=wf.quality(root,quality_state,task,receipt_only=True)
        out['check']=dict(findings=q['findings'],issues_found=q['issues'],privacy=q['privacy'])
    except Exception as exc:
        out['check']=dict(error=type(exc).__name__,message='记录已核验，附加检查未完成，请运行 check')
    return out


if __name__=='__main__':
    sys.modules['memory']=sys.modules[__name__]

class _LazyModule:
    """Transparent lazy module proxy for modules off the hot read path.

    The first attribute access replaces the module global with the real module,
    so loops in later calls pay no proxy overhead. Modules that captured the
    proxy earlier continue to delegate correctly through it.
    """
    def __init__(self,name):
        object.__setattr__(self,'_name',name)
        object.__setattr__(self,'_mod',None)
    def _target(self):
        mod=object.__getattribute__(self,'_mod')
        if mod is None:
            import importlib
            mod=importlib.import_module(object.__getattribute__(self,'_name'))
            object.__setattr__(self,'_mod',mod)
            globals()[object.__getattribute__(self,'_name')]=mod
        return mod
    def __getattr__(self,key):
        mod=self._target()
        return getattr(mod,key)
    def __setattr__(self,key,value):
        if key.startswith('_'):
            object.__setattr__(self,key,value)
        else:
            setattr(self._target(),key,value)
    def __delattr__(self,key):
        delattr(self._target(),key)

wf=_LazyModule('workflow')
archive=_LazyModule('archive')
accelerator=_LazyModule('accelerator')
guard=_LazyModule('guard')

def __getattr__(name):
    # Backwards-compatible lazy attributes used by existing scripts/tests.
    if name=='uuid':
        import uuid
        globals()['uuid']=uuid
        return uuid
    raise AttributeError('module memory has no attribute '+name)

from contextvars import ContextVar
cache_location=ContextVar('cache_location',default=None)

def main(argv=None):
    scope=cache_location.set(None)
    vault_scope=guard.active.set(None)
    try:
        return run(argv)
    finally:
        guard.active.reset(vault_scope)
        cache_location.reset(scope)
        cached_record.cache_clear()

def run(argv=None):
    import argparse
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    for key in ('--title','--goal','--status'):
        parser.add_argument(key)
    parser.add_argument('action',choices=['protect','begin','reconcile','recover','health','requirements','operations','cache-build','batch','status','save','quick-save','delta-save','audit','read','id','version']+wf.ACTIONS)
    parser.add_argument('--project')
    parser.add_argument('--vault',default=os.environ.get('AWM_VAULT_DIR'))
    parser.add_argument('--destination')
    parser.add_argument('--day')
    parser.add_argument('--cache-dir',default=os.environ.get('AWM_CACHE_DIR'))
    parser.add_argument('--task')
    parser.add_argument('--file')
    parser.add_argument('--start',type=int,default=1)
    parser.add_argument('--limit',type=int,default=80)
    parser.add_argument('--sha256')
    parser.add_argument('--req-json')
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--auto',action='store_true')
    parser.add_argument('--verbose',action='store_true')
    wf.arguments(parser)
    parser.set_defaults(level=None)
    a=parser.parse_args(argv)
    cache_location.set(a.cache_dir)
    need(a.task is None or ID.fullmatch(a.task),'显式 task 不能为空或无效，请指定准确编号')
    need(a.for_version is None or valid_text(a.for_version),'指定版本不能为空')
    if a.full:
        need(a.action in ('resume','status','save','quick-save','delta-save') and not a.query,
             '--full 用于完整状态或保存回执，按名称定位请先 resume 再指定 --task')
        if a.action=='resume':
            a.action='status'
    need(not a.minimal or a.action=='resume','--minimal 仅用于 resume')
    need(a.action=='context' or a.section is None,'--section 只用于 context')
    if a.for_version is not None:
        need(a.action in ('status','resume','brief','digest','context','snapshot','prepare','quick-save',
                          'pending','decisions','lessons','timeline','search','card','save'),
             '该命令不支持版本筛选，不能回退到当前版本')
    if a.action=='context':
        a.section=a.section or 'stages'
    need(a.action in ('search','resume','decisions','lessons') or a.query is None,'--query 仅用于 search、resume、lessons 或 decisions')
    need(not (a.action=='resume' and a.query is not None and a.task is not None),
         '恢复时用 --task 或 --query 其中一种定位任务')
    need(a.action=='recover' or not (a.day or a.destination),'目标和日期仅用于 recover')
    if a.action in ('protect','begin','reconcile','recover','health','requirements','operations'):
        need(not (a.dry_run or a.auto or a.write or a.template or a.verbose or a.brief or a.full or
                 a.input or a.depends or a.req_json or a.request or a.sha256 or a.title or a.goal or
                 a.status or a.agents or a.year or a.level),'长期保护命令收到不适用的参数，未执行')
        need((a.file is None or a.action=='begin') and (a.task is None or a.action=='requirements'),
             '保护命令参数不匹配')
    if a.action=='recover':
        need(a.project and not a.write,'请指定原路径和可信保护库')
        original=Path(a.project)
        need(original.is_absolute() and '..' not in original.parts,'原项目需绝对路径')
        if exists(original):
            original=root_for(str(original))
        return guard.restore(original,guard.configured(original,a.vault),a.destination,a.day)
    if a.action in ('id','version','doctor') or not a.project:
        need(a.action in ('id','version','doctor'),'缺少 --project')
        return execute(a)
    need(1<=a.limit<=500 and a.start>=1,'分页参数超出范围')
    need(not a.write or a.action in ('snapshot','card','batch'),'只有 snapshot、card 和 batch 支持 --write')
    need(not a.template or a.action=='save','只有 save 支持 --template')
    return guard.dispatch(root_for(a.project),a,execute)

def execute(a):
    quick=a.action in ('quick-save','delta-save')
    need(not a.auto or quick,'--auto 仅用于快速或增量保存')
    need(not a.dry_run or quick or a.action=='save','仅保存命令支持 --dry-run')
    if quick:
        need(a.project and a.req_json,'quick-save 需要 --project 和 --req-json 文件路径或 -')
        need(not (a.template or a.write or a.file or a.depends or a.sha256 or a.agents or a.year),
             '快速保存的依赖需在 JSON 中提供任务与记录 ID，请核对选项')
        root=root_for(a.project)
        raw=sys.stdin.buffer.read() if a.req_json=='-' else rawfile(Path(a.req_json))
        rq=load(raw.decode('utf-8-sig'))
        need(isinstance(rq,dict),'请求文件需为 JSON 对象')
        args=dict(task=a.task,title=a.title,goal=a.goal,status=a.status,level=a.level,
                  inputs=a.input,version=a.for_version,request=a.request)
        combine(rq,{k:v for k,v in args.items() if v is not None})
        if a.auto or a.action=='delta-save':
            need('request' in rq,'自动或增量保存需指定请求 ID')
        if 'rules_only' in rq:
            need('request' in rq,'只改要求请提供本次请求 ID')
        generated='request' not in rq
        request=rq.setdefault('request',new_id())
        if generated and exists(safe(root,META)) and not packed(root):
            first=load(rawfile(safe(root,META))).get('first')
            if first and not exists(safe(root,archive.TIP)):
                request=rq['request']=first['request']
        try:
            value=quick_save(root,rq,write=not a.dry_run,brief=a.brief,verbose=a.verbose,delta=a.action=='delta-save',auto=a.auto,generated=generated)
            if _git_scope(root):
                value.pop('base',None)  # Read again for the next branch-bound token.
            return value
        except Exception as exc:
            if valid_text(request) and ID.fullmatch(request):
                exc.request_id=request
            raise
    need(not (a.req_json or a.title or a.goal or a.status or a.verbose),'这些参数仅适用于 quick-save')
    need(not (a.action=='save' and a.template and a.dry_run),'请单独使用 --template 或 --dry-run')
    if a.action=='save' and not a.template:
        need(not any(v is not None for v in (a.task,a.level,a.input,a.depends,a.request,a.for_version)),
             '标准 save 请在正文中指定任务、层级、请求和文件')
    a.level=a.level or '标准'
    need(not a.write or a.action in ('snapshot','card','batch'),'只有 snapshot、card 和 batch 支持 --write')
    need(not a.template or a.action=='save','只有 save 支持 --template')
    if a.action=='id':
        return dict(request=new_id())
    if a.action=='version':
        return dict(skill=SKILL,format=FORMAT)
    if a.action=='doctor':
        return wf.doctor(a)
    need(a.project,'缺少 --project')
    root=root_for(a.project)
    need(1<=a.limit<=500 and a.start>=1, '分页参数超出范围')
    if a.action in ('cache-build','batch','peek') and _git_scope(root):
        raise Stop('Git 项目请使用 apm.py read-index、read-batch 或 start，避免旧接口跨分支读取')
    if a.action=='cache-build':
        need(a.cache_dir and packed(root),'需要 --cache-dir 和分段项目')
        with lock(root):
            return accelerator.checkpoint(root,a.cache_dir,build=True)
    if a.action=='batch':
        return accelerator.batch(root,a)
    if a.action=='save':
        if a.template:
            if _git_scope(root):
                raise Stop('Git 项目请使用 apm.py start 获取当前分支凭据')
            return wf.prepare(root,fast_view(root) or scan(root),a)
        raw=rawfile(safe(root,a.file)) if a.file else sys.stdin.buffer.read()
        payload=load(raw.decode('utf-8-sig'))
        try:
            result=save(root,payload,write=not a.dry_run)
        except Exception as exc:
            if isinstance(payload,dict) and valid_text(payload.get('request')) and ID.fullmatch(payload['request']):
                exc.request_id=payload['request']
            raise
        value=result if a.dry_run or not a.brief else wf.receipt_summary(result)
        if _git_scope(root):
            value.pop('base',None)
        return value
    if a.action=='read':
        if packed(root):
            found=fast_view(root,point=a)
            raw=found['raw'] if found is not None else archive.raw_record(root,a.file)
        else:
            need(a.file and a.file in set(walk(root)), '只读取已枚举的历史文件')
            raw=rawfile(safe(root,a.file))
        need(not a.sha256 or sha(raw)==a.sha256,'文件已变，请重新列清单')
        lines=raw.decode('utf-8-sig').splitlines()
        page=lines[a.start-1:a.start-1+a.limit]
        end=a.start+len(page)-1
        need(page,'行号越界或文件为空')
        return dict(file=a.file,sha256=sha(raw),start=a.start,end=end,total=len(lines),
                    lines=page,next=end+1 if end<len(lines) else None)
    if a.action=='peek':
        return archive.peek(root,a.task)
    if a.action=='diagnose':
        return wf.diagnose(root)
    if a.action not in ('audit','diagnose') and _git_scope(root):
        import apm
        whole=scan(root)
        ctx=apm.workspace_context(root,whole,with_refs=True)
        s=wf.workspace_view(whole,ctx)
        need(not s.get('_workspace_ambiguous'),'工作区身份歧义冲突，停止读取')
        s=dict(s,base=apm.public_base(ctx,whole['base']))
        need(a.action not in ('card','snapshot') or not a.write,'Git 项目请用 apm.py handoff 交接')
        out=summary(root,s,a.task,a.for_version) if a.action=='status' and not a.brief else wf.query(root,s,a)
        need(apm._workspace_same(root,ctx),'读取期间工作区发生变化')
        return wf.c.minimal(out) if a.minimal else out
    if a.action in ('search','lookup'):
        found=fast_view(root,search=a) if a.action=='search' else fast_view(root,point=a)
        if found is not None:
            found.pop('_hit',None)
            return found
    short=a.action in ('resume','status','brief','digest','context','pending','card','snapshot','prepare') and not a.for_version
    s=guard.read_state(root) or (fast_view(root) if short else None) or scan(root)
    if a.action=='audit':
        items=s['items']
        batch=items[a.start-1:a.start-1+a.limit]
        need(batch or (not items and a.start==1),'分页越界')
        end=a.start-1+len(batch)
        return dict(base=s['base'],legacy_digest=s['legacy_digest'],start=a.start,total=len(items),
                    files=batch,next=end+1 if end<len(items) else None,gaps=s['gaps'],issues=s['issues'],
                    pending=[d['path'] for d in s['pending']],note='目录与校验信息，不代表模型已阅读历史正文')
    if a.action=='status' and not a.brief:
        return summary(root,s,a.task,a.for_version)
    result=wf.query(root,s,a)
    return wf.c.minimal(result) if a.minimal else result

if __name__=='__main__':
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    try:
        result=main()
        print(json.dumps(result,ensure_ascii=False,separators=(',',':')))
        if isinstance(result,dict) and result.get('integrity')=='broken':
            sys.exit(2)
    except Exception as e:
        msg=str(e) if isinstance(e,Stop) else type(e).__name__+'，检查文件、编码、权限及字段'
        failure=dict(error=msg,action='暂停受影响操作，检查原文和回执。写入结果未知时先核对原请求。')
        if hasattr(e,"request_id"):
            failure["request"]=e.request_id
        if len(sys.argv)>1 and sys.argv[1] in ('resume','search','brief','status','audit','check','digest','pending') and '--project' in sys.argv:
            try:
                project=root_for(sys.argv[sys.argv.index('--project')+1])
                failure['diagnosis']=wf.diagnose(project,automatic=True)
            except Exception:
                pass
        print(json.dumps(failure,ensure_ascii=False))
        sys.exit(2)
