"""Build/verify a trusted skill release and recover to a new sibling, never overwrite active skills."""
# The standalone verifier must not import an adjacent json.py before inventory.
import sys
if __name__=='__main__' and not sys.flags.isolated and not getattr(sys.flags,'safe_path',False) and sys.path:
    del sys.path[0]
import os
from pathlib import Path
import hashlib
import json
import re
import stat

# Shared with the runtime. Keep the standalone verifier independent of sibling imports.
_EXT='\\\\?\\'

def native(path,*,force=False):
    """Use extended local names only at I/O boundaries, never as project IDs."""
    if os.name!='nt':
        return path
    value=str(path)
    # CreateDirectory has less headroom than opening a file. Count UTF-16 units.
    if not force and len(value)<240 and (len(value)<120 or value.isascii()
            or len(value.encode('utf-16-le','surrogatepass'))<480):
        return path
    if not path.is_absolute():
        path=path.absolute()
    if not re.fullmatch('[A-Za-z]:',path.drive) or not path.root:
        raise ValueError('长路径需本机盘符绝对路径')
    for part in path.parts[1:]:
        if part.endswith((' ','.')) or ':' in part or '\0' in part:
            raise ValueError('长路径含不安全的名称或向上跳转')
    return Path(_EXT+str(path))

def logical(path):
    if os.name=='nt' and str(path).startswith(_EXT):
        value=str(path)[len(_EXT):]
        if not re.match(r'^[A-Za-z]:\\',value):
            raise ValueError('仅支持本机盘符路径')
        return Path(value)
    return path

def resolved(path,strict=False):
    return logical(native(path).resolve(strict=strict))

def children(path):
    return (path/name for name in os.listdir(native(path)))

ROOT = resolved(Path(__file__)).parents[1]
NAME = 'ai-project-memory'
META = 'assets/release.json'
WHITELIST = ('SKILL.md','agents/openai.yaml','assets/record.json','references/protocol.md',
             'scripts/memory.py','scripts/release.py','scripts/selftest.py','scripts/workflow.py')
WHITELIST+=('scripts/continuity.py','references/automatic.md','references/save.md','references/resume.md','references/history.md',
            'assets/quick-request.json')
PREVIOUS=WHITELIST
WHITELIST+=('scripts/stages.py','references/long.md','references/portable.md','scripts/test_stages.py')
V191=WHITELIST
WHITELIST+=('scripts/stress.py','scripts/recovery.py')
V192=WHITELIST
WHITELIST+=('scripts/archive.py','scripts/test_archive.py','references/storage.md')
V200=WHITELIST
WHITELIST+=('scripts/accelerator.py','scripts/test_cache.py','references/cache.md')
V211=WHITELIST
WHITELIST+=('scripts/guard.py','scripts/test_guard.py','scripts/year.py','references/protection.md')
V221=WHITELIST
WHITELIST+=('scripts/private_windows.py','scripts/test_resilience.py')
V227=WHITELIST
WHITELIST+=('scripts/apm.py','scripts/test_v3.py','references/apm-v3.md')
V301=WHITELIST
WHITELIST+=('scripts/fastread.py','references/speed.md')
V310=WHITELIST
WHITELIST+=('scripts/test_optimized.py',)
V320=WHITELIST
WHITELIST+=('scripts/test_repair321.py',)
V321=WHITELIST
WHITELIST+=('scripts/session.py','scripts/test_session330.py','references/session.md')
V330=WHITELIST
V331=WHITELIST
def manifest(version):
    if version in ('3.4.1','3.4.0','3.3.2','3.3.1'):
        return WHITELIST
    if version=='3.3.0':
        return V330
    if version=='3.2.1':
        return V321
    if version=='3.2.0':
        return V320
    if version=='3.1.0':
        return V310
    if version in ('3.0.0','3.0.1'):
        return V301
    if version in ('2.2.2','2.2.3','2.2.4','2.2.5','2.2.6','2.2.7'):
        return V227
    if version in ('2.2.0','2.2.1'):
        return V221
    if version in ('2.1.0','2.1.1'):
        return V211
    if version=='2.0.0':
        return V200
    if version=='1.9.2':
        return V192
    if version in ('1.6.0','1.7.0'):
        return PREVIOUS
    if version in ('1.8.0','1.9.0','1.9.1'):
        return V191
    raise ValueError('该版本无可核对的安装清单，仅按数据格式判断旧档兼容性')

def check(ok,reason):
    if not ok:
        raise ValueError(reason)

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def regular(path):
    s=native(path).lstat()
    check(stat.S_ISREG(s.st_mode) and not getattr(s,'st_file_attributes',0)&1024 and s.st_nlink==1,'非独立普通文件')
    return native(path).read_bytes()

class BytecodeCacheError(ValueError):
    pass

def exact_tree(root,names):
    cache=None
    expected=set(names)|{META}
    folders={str(Path(n).parent) for n in expected if '/' in n}
    def visit(folder):
        nonlocal cache
        for child in children(folder):
            rel=child.relative_to(root).as_posix()
            st=native(child).lstat()
            check(not stat.S_ISLNK(st.st_mode) and not getattr(st,'st_file_attributes',0)&1024,'存在链接 '+rel)
            if stat.S_ISDIR(st.st_mode):
                if rel=='scripts/__pycache__':
                    for item in children(child):
                        info=native(item).lstat()
                        check(item.suffix=='.pyc' and stat.S_ISREG(info.st_mode) and info.st_nlink==1
                              and not getattr(info,'st_file_attributes',0)&1024,
                              '未登记或异常文件 '+item.relative_to(root).as_posix())
                    cache=rel
                    continue
                check(rel in folders,'未登记目录 '+rel)
                visit(child)
            else:
                check(rel in expected and stat.S_ISREG(st.st_mode) and st.st_nlink==1,'未登记或异常文件 '+rel)
    visit(root)
    if cache:
        raise BytecodeCacheError('未登记目录 '+cache+'。请核实来源后将该目录移出技能目录，使用 python -B -X utf8 scripts/release.py verify 复核')

def content():
    exact_tree(ROOT,WHITELIST)
    return {n:regular(ROOT/n) for n in WHITELIST}

def validate(files,meta):
    import posixpath
    check(meta['name']==NAME and re.fullmatch(r'\d+\.\d+\.\d+',meta['version']),'版本字段错误')
    check(meta['hashes']=={k:digest(v) for k,v in files.items()},'文件清单或指纹不一致')
    check(set(files)==set(manifest(meta['version'])) and meta['record_format']==3,'清单或格式异常')
    main=files['SKILL.md'].decode('utf8')
    check(main.startswith('---\nname: '+NAME+'\ndescription: ') and len(main.splitlines())<500,'入口格式异常')
    check('统一版本 '+meta['version'] in main,'入口版本不符')
    if meta['version'] in ('2.2.3','2.2.4','2.2.5','2.2.6','2.2.7','3.0.0','3.0.1','3.1.0','3.2.0','3.2.1','3.3.0','3.3.1','3.3.2','3.4.0','3.4.1'):
        check('  version: "'+meta['version']+'"' in main.split('\n---\n',1)[0],'入口元数据版本不符')
        for ref in ('save','cache','storage'):
            check(any(meta['version'] in line for line in files['references/'+ref+'.md'].decode().splitlines()[:6]),'指南版本不符 '+ref)
    module=files['scripts/memory.py'].decode('utf8')
    check("SKILL = '"+meta['version']+"'" in module and 'FORMAT = '+str(meta['record_format']) in module,'程序版本不符')
    if 'scripts/apm.py' in files:
        check('VERSION = "'+meta['version']+'"' in files['scripts/apm.py'].decode('utf8'),'apm.py VERSION 与发布版本不一致')
    for target in re.findall(r'\]\(([^)]+)\)',main):
        check(target in files,'入口引用缺失 '+target)
    if 'scripts/workflow.py' in files:
        doc=files['references/protocol.md'].decode()
        check('适用版本 '+meta['version'] in doc and '续接规则-'+meta['version']+'.md' in doc,'协议版本不同步')
    for name,data in files.items():
        if name.endswith('.py'):
            compile(data,name,'exec')
        if name.endswith('.json'):
            json.loads(data)
        if name.endswith('.md') and meta['version'] in ('2.2.2','2.2.3','2.2.4','2.2.5','2.2.6','2.2.7','3.0.0','3.0.1','3.1.0','3.2.0','3.2.1','3.3.0','3.3.1','3.3.2','3.4.0','3.4.1'):
            text=data.decode('utf8')
            for dest in re.findall(r'\]\(([^)]+)\)',text):
                if not dest.startswith(('https://','http://','#')):
                    rel=posixpath.normpath(posixpath.join(posixpath.dirname(name),dest.split('#')[0]))
                    check(rel in files,'文档引用缺失 '+rel)
            for _,body in re.findall(r'(?ms)^([~\x60]{3})json[ \t]*\n(.*?)^\1[ \t]*$',text):
                json.loads(body)

def freeze(a):
    check(a.version and a.reason,'需要版本和变更理由')
    target=ROOT/META
    files=content()
    old=None
    if native(target).exists():
        old=json.loads(regular(target))
        check(old['version']==a.previous and old['version']!=a.version,'请只在候选副本中明确前一版本，禁止同版覆盖')

    meta=dict(name=NAME,version=a.version,previous=a.previous,reason=a.reason,record_format=a.record_format,
               compatible_legacy=['ai-project-memory 3.4.0 / format 3 and container 4','ai-project-memory 3.3.2 / format 3 and container 4','ai-project-memory 3.3.1 / format 3 and container 4','ai-project-memory 3.3.0 / format 3 and container 4','ai-project-memory 3.2.1 / format 3 and container 4','ai-project-memory 3.2.0 / format 3 and container 4','ai-project-memory 3.1.0 / format 3 and container 4','ai-project-memory 3.0.1 / format 3 and container 4','ai-project-memory 3.0.0 / format 3 and container 4','ai-project-memory 2.2.7 / format 3 and container 4','ai-project-memory 2.2.6 / format 3 and container 4','ai-project-memory 2.2.5 / format 3 and container 4','ai-project-memory 2.2.4 / format 3 and container 4','ai-project-memory 2.2.3 / format 3 and container 4','ai-project-memory 2.2.2 / format 3 and container 4','ai-project-memory 2.2.1 / format 3 and container 4','ai-project-memory 2.2.0 / format 3 and container 4','ai-project-memory 2.1.1 / format 3 and container 4','ai-project-memory 2.1.0 / format 3 and container 4','ai-project-memory 2.0.0 / format 3 and container 4','ai-project-memory 1.9.2 / format 3','ai-project-memory 1.9.1 / format 3','ai-project-memory 1.9.0 / format 3','ai-project-memory 1.8.0 / format 3','ai-project-memory 1.7.0 / format 3','ai-project-memory 1.6.0 / format 3','ai-project-memory 1.5.0 / format 3','ai-workflow-memory 1.4.4 / format 3','V2.0','001','H'],hashes={n:digest(b) for n,b in files.items()})
    validate(files,meta)
    raw=(json.dumps(meta,ensure_ascii=False,sort_keys=True,indent=2)+'\n').encode()
    if old:
        check(native(target).read_bytes()==json.dumps(old,ensure_ascii=False,sort_keys=True,indent=2).encode()+b'\n','原清单发生变化')
        tmp=target.with_suffix('.new')
        with native(tmp).open('xb') as f:
            f.write(raw)
        native(tmp).replace(native(target))
    else:
        with native(target).open('xb') as f:
            f.write(raw)
    check(regular(target)==raw,'发布清单回读失败')

def permitted(name):
    return name in WHITELIST or name==META

def unpack(raw):
    import io
    import zipfile
    files={}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        check(len(z.infolist()) in {len(v)+1 for v in (WHITELIST,V331,V330,V321,V320,V310,V301,V227,V221,V211,V200,V192,V191,PREVIOUS)},'文件数量不一致')
        for info in z.infolist():
            name=info.filename
            path=name[len(NAME)+1:]
            check(name.startswith(NAME+'/') and permitted(path) and path not in files,'压缩包路径不合规')
            check(info.file_size<=4*1024*1024,'文件过大')
            files[path]=z.read(info)
    meta=json.loads(files.pop(META))
    validate(files,meta)
    return meta,files

def bundle(files):
    import io
    import zipfile
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=9) as z:
        for n,b in sorted(files.items()):
            check(permitted(n),'存在未允许文件')
            info=zipfile.ZipInfo(NAME+'/'+n,date_time=(2026,1,1,0,0,0))
            info.external_attr=0o100644<<16
            z.writestr(info,b,compress_type=zipfile.ZIP_DEFLATED,compresslevel=9)
    return buffer.getvalue()

def inventory(paths,version):
    """Check named local copies without running any of their code."""
    groups={}
    bad=[]
    for label in paths:
        try:
            p=Path(label).expanduser()
            check(p.is_absolute() and '..' not in p.parts and p.parent!=p and not str(p).startswith('\\\\'),'需本机绝对目录')
            real=resolved(p,strict=True)
            check(native(real).is_dir() and real.parent!=real and not str(real).startswith('\\\\'),'目录无效')
            groups.setdefault(real,[]).append(str(p))
        except (OSError,ValueError,RuntimeError):
            bad.append(label)
    result=[]
    for p,aliases in groups.items():
        row=dict(directory=str(p),aliases=sorted(set(aliases)))
        try:
            raw=regular(p/META)
            info=json.loads(raw)
            check(info['name']==NAME and re.fullmatch(r'\d+\.\d+\.\d+',info['version']),'不是受支持的技能')
            check(set(manifest(info['version']))==set(info['hashes']),'清单不完整')
            check(len(info['hashes'])<=50 and all(permitted(x) and x!=META for x in info['hashes']),'清单范围异常')
            exact_tree(p,info['hashes'])
            for part,h in info['hashes'].items():
                f=p/part
                check(resolved(f,strict=True)==f and digest(regular(f))==h,'文件指纹异常')
            row.update(version=info['version'],format=info['record_format'],manifest_sha256=digest(raw),
                  match=info['version']==version,integrity='与该目录清单一致')
        except BytecodeCacheError as exc:
            row.update(integrity=str(exc),match=False)
        except Exception:
            row.update(integrity='缺少文件或本地清单不符',match=False)
        result.append(row)
    return dict(expected=version,entries=len(paths),unique=len(groups),installs=result,unresolved=bad,
                scope='仅本机清单与文件。请在新会话核对实际加载的版本，勿以路径数量推断运行数量。')

def main():
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('action',choices=['freeze','verify','pack','inspect','restore'])
    for s in ('version','previous','reason','archive','sha256','destination'):
        p.add_argument('--'+s)
    p.add_argument('--record-format',type=int,default=3)
    a=p.parse_args()
    if a.action in ('inspect','restore'):
        check(a.archive,'需指定稳定包')
        raw=regular(Path(a.archive))
        if a.action=='restore' or a.sha256:
            check(digest(raw)==a.sha256,'请核对可信来源记录的外部 SHA256')
        meta,files=unpack(raw)
        if a.action=='restore':
            import io
            import tempfile
            import zipfile
            check(a.destination,'指定不存在的新目录')
            base=Path(a.destination)
            check(base.is_absolute() and '..' not in base.parts and resolved(base.parent,strict=True)==base.parent and ROOT not in base.parents,'目标必须是技能目录外的真实绝对路径')
            check(not native(base).exists(),'目标已存在')
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                files[META]=z.read(NAME+'/'+META)
            with tempfile.TemporaryDirectory(dir=native(base.parent,force=True),prefix='.awm-restore-') as tmp:
                stage=logical(Path(tmp))/'new'
                for n,data in files.items():
                    target=stage/NAME/n
                    native(target.parent).mkdir(exist_ok=True,parents=True)
                    with native(target).open('xb') as dst:
                        dst.write(data)
                    check(regular(target)==data,'还原文件校验失败')
                exact_tree(stage/NAME,files)
                check(not native(base).exists(),'目标已出现')
                native(stage).rename(native(base))
            print(str(base/NAME))
        print(meta['version'],digest(raw))
        return
    if a.action=='freeze':
        freeze(a)
    files=content()
    header=regular(ROOT/META)
    meta=json.loads(header)
    validate(files,meta)
    print('verified',meta['version'],len(files)+1)
    if a.action=='pack':
        check(a.archive,'请指定新的输出 ZIP 路径')
        out=Path(a.archive)
        check(out.suffix.lower()=='.zip' and ROOT not in resolved(out).parents,'请在本技能目录之外新建 ZIP')
        raw=bundle(dict(files,**{META:header}))
        check(unpack(raw)==(meta,files),'包内文件与发布基线不一致')
        with native(out).open('xb') as f:
            f.write(raw)
        check(regular(out)==raw,'压缩包回读失败')
        print('SHA256',digest(raw))

if __name__=='__main__':
    try:
        main()
    except Exception as e:
        print('FAILED',type(e).__name__,str(e))
        sys.exit(2)
