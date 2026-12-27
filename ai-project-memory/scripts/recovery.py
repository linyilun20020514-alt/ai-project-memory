"""Verified index copies and read-only fork comparison. No in-place recovery."""
import argparse
import json
import os
from pathlib import Path
import memory as m

def verified(root):
    s=m.scan(root)
    m.need(s['project'] and s['records'] and not s['issues'] and not s['pending']
           and not s['gaps'] and not s['warnings'], '索引不完整，保留双方原件并运行 diagnose')
    return s

def compare(left,right):
    a,b=verified(left),verified(right)
    m.need(a['project']==b['project'],'项目 ID 不同，不能合并')
    common=0
    for x,y in zip(a['records'],b['records']):
        if x['hash']!=y['hash']:
            break
        common+=1
    la,lb=len(a['records']),len(b['records'])
    state=('分叉' if common<min(la,lb) else '相同' if la==lb else '左侧较新' if la>lb else '右侧较新')
    m.need(a['base']==m.scan(left)['base'] and b['base']==m.scan(right)['base'],'比较时历史变化，请重新核对')
    return dict(history=state,common=common,left=la,right=lb,left_head=a['head'],right_head=b['head'],
                legacy_equal=a['legacy_digest']==b['legacy_digest'],scope='只比较索引，不合并、不核验业务文件')

def copy_index(source,destination):
    if m.packed(source):
        return m.archive.convert(source,destination)
    with m.lock(source):
        m.guard.check_copy(source,None,destination)
        return copy_loose(source,destination)

def copy_loose(source,destination):
    parent=m.parent_for(str(destination.parent))
    m.need(destination.is_absolute() and destination.name not in ('','.','..') and
           parent!=source and source not in parent.parents,'目标必须在项目外新建')
    dest=m.safe(parent,destination.name)
    m.need(not m.exists(dest),'目标已存在，保留原件')
    before=verified(source)
    paths=[m.META]+[rel for rel,_ in before['items']]+[
        m.PROOF+'/'+d['id']+'.json' for d in before['records']]
    final=dest
    dest=m.staging(final.parent)
    for rel in paths:
        raw=m.rawfile(m.safe(source,rel))
        if '/' in rel:
            m.make(dest,rel.rsplit('/',1)[0])
        m.create(dest,rel,raw)
    m.archive.pin(dest,before['records'][-1])
    copied=verified(dest)
    after=verified(source)
    m.need(before['base']==after['base'] and copied['project']==before['project'] and
           before['receipt_hashes']==copied['receipt_hashes']==after['receipt_hashes'] and
           copied['items']==before['items'] and copied['chain']==before['chain'],'复制时有变化，目标待核对')
    m.need(m.archive.check_target(source,destination)==final,'目标已变化')
    m.native(dest).rename(m.native(final))
    m.sync_dir(final.parent)
    return dict(project=copied['project'],head=copied['head'],records=len(copied['records']),
                files=len(paths),location=str(final),scope='仅历史、身份、回执和识别的旧档，不含业务原件、卡片和项目指引')

def main():
    p=argparse.ArgumentParser(allow_abbrev=False)
    p.add_argument('action',choices=['backup','restore','compare'])
    p.add_argument('--project',required=True)
    p.add_argument('--other')
    p.add_argument('--destination')
    a=p.parse_args()
    root=m.root_for(a.project)
    if a.action=='compare':
        m.need(a.other and not a.destination,'compare 仅需 --other')
        return compare(root,m.root_for(a.other))
    m.need(a.destination and not a.other,'请选择不存在的 --destination 绝对路径')
    scope=m.cache_location.set(os.environ.get('AWM_CACHE_DIR'))
    try:
        return copy_index(root,Path(a.destination))
    finally:
        m.cache_location.reset(scope)

if __name__=='__main__':
    try:
        print(json.dumps(main(),ensure_ascii=False))
    except Exception as exc:
        print(json.dumps(dict(error=str(exc) if isinstance(exc,m.Stop) else type(exc).__name__,
                              note='未确认完成，保留原件，不使用中断副本'),ensure_ascii=False))
        raise SystemExit(2)
