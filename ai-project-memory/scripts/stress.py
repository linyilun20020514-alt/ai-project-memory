"""Opt-in disk and state-machine tests. Only operate in new temporary directories."""
import argparse
import random
import tempfile
import time
from pathlib import Path
import os
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m

def require(ok,why):
    if not ok:
        raise AssertionError(why)

def request(base,n,t='A'):
    return dict(base=base,request='req'+str(n),task=t,title='核对'+t,goal='核实清单',
                change='第%d次复核'%n,done='已检查',remaining='复核尾项',checkpoint='行%d'%n,
                next='对照清单',verify='已核实编号',status='进行中',inputs=[],outputs=[])

def fixture(root,count):
    # Bulk materialize format-3 history to avoid quadratic setup. IDs, links,
    # file hashes and receipts are real. This is not timing count API writes.
    initial=m.scan(root)
    m.quick_save(root,request(initial['base'],1))
    s=m.scan(root)
    first=s['records'][0]
    chain=s['chain']
    prev=first['id']
    for i in range(2,count+1):
        rid=m.uuid.uuid4().hex
        rel=m.HISTORY+'/H%06d_20260101-000000_%s_记录.md'%(i,rid)
        p=dict(first['data'],request='req'+str(i),change='历史批次-%06d'%i,checkpoint='行%d'%i)
        d=dict(project=s['project'],format=m.FORMAT,skill=m.SKILL,id=rid,n=i,prev=prev,
               chain=chain,legacy=s['legacy_digest'],time='2026-01-01T00:00:00+00:00',files={},data=p)
        raw=m.render(d)
        with (root/rel).open('xb') as f:
            f.write(raw)
        h=m.sha(raw)
        d.update(path=rel,hash=h)
        with (root/m.PROOF/(rid+'.json')).open('xb') as f:
            f.write(m.encode(m.receipt(d)))
        chain=m.sha(m.encode([chain,rid,h]))
        prev=rid
    return prev

def timed(label,fn,*args):
    start=time.perf_counter()
    result=fn(*args)
    print(label,round(time.perf_counter()-start,3),'s',flush=True)
    return result

def disk(root,count):
    last=timed('materialize',fixture,root,count)
    def read(action,*args):
        return m.main([action,'--project',str(root),*args])
    v=timed('resume',read,'resume')
    require(v['records']==count and not v['issues'] and v['current']['checkpoint']=='行%d'%count,v)
    hit=timed('search',read,'search','--query','历史批次-%06d'%(count//2))
    require(hit['total']==1 and hit['items'][0]['record']=='H%06d'%(count//2),hit)
    p=request(v['base'],count+1)
    out=timed('append',m.quick_save,root,p)
    require(out['number']==count+1 and not out['check']['issues_found'],out)
    end=timed('status',read,'status')
    require(end['records']==count+1 and end['selected_record']['prev']==last and not end['issues'],'tail')
    # Check a middle receipt and then a corrupted history in the disposable fixture.
    path=root/hit['items'][0]['path']
    receipt=root/m.PROOF/(m.FILE.fullmatch(path.name)[3]+'.json')
    raw=receipt.read_bytes()
    receipt.unlink()
    pending=timed('missing receipt',read,'resume')
    require(pending['records']==count//2-1 and pending['unconfirmed']==1 and pending['withheld_count']==count+2-count//2 and
            'next' not in pending['current'],pending)
    receipt.write_bytes(raw)
    path.write_bytes(path.read_bytes().replace('历史批次'.encode(),'改动批次'.encode()))
    try:
        read('status')
    except m.Stop as exc:
        print('tamper rejected',str(exc),flush=True)
    else:
        raise AssertionError('tampering accepted')
    print('PASS disk',count,flush=True)

def sequence(root,seed,steps):
    rng=random.Random(seed)
    tasks={}
    focus=None
    history=[]
    count=0
    base=m.scan(root)['base']
    for i in range(1,steps+1):
        task=rng.choice(['A','B','C'])
        prev=tasks.get(task)
        action=rng.choice(['advance','pause','resume','rule','revoke','focus','retry','stale','read','delta'])
        if not prev:
            action='advance'
        p=request(base,i,task)
        expected_error=False
        skip=False
        flags={}
        status,point,rule=prev or ('进行中',None,None)
        if action=='retry':
            old,result,opts=rng.choice(history)
            got=m.quick_save(root,old,**opts)
            require(got['id']==result,('retry',seed,i))
        elif action!='read':
            if action=='stale':
                p['base']='0'*64
                expected_error=True
            elif action in ('rule','revoke'):
                rule='条件'+str(i) if action=='rule' else None
                p=dict(task=task,request=p['request'],base=base,rules_only=True,change='更改要求',
                       rules=[dict(scope='task',key='要求',value=rule,source='用户',reason='核对')])
            elif action=='delta':
                p={k:p[k] for k in ('task','request','base','change','verify','checkpoint')}
                flags={'delta':True}
                expected_error=status!='进行中'
                if not expected_error:
                    point=p['checkpoint']
            else:
                if action=='pause':
                    status='暂停'
                elif action!='focus':
                    status='进行中'
                p['status']=status
                p['focus']=True
                if action=='focus':
                    p.update(checkpoint=point,focus=True)
                    flags={'auto':True}
                else:
                    point=p['checkpoint']
            try:
                out=m.quick_save(root,p,**flags)
            except m.Stop:
                if not expected_error:
                    raise
            else:
                require(not expected_error,('unexpected save',seed,i,action))
                skip=out.get('skipped',False)
                require(not skip or task==focus,('focus lost',seed,i))
                if not skip:
                    history.append((p,out['id'],flags))
                    count+=1
                    tasks[task]=(status,point,rule)
                    if action not in ('rule','revoke','delta'):
                        focus=task
                    base=out['base']
        s=m.scan(root)
        require(len(s['records'])==count and not s['pending'] and s['base']==base,('chain',seed,i))
        for t,(expected,pt,val) in tasks.items():
            v=m.wf.overview(root,s,t)
            row=v['selected_record']['data']
            require(v['focus']==focus and row['status']==expected and row['checkpoint']==pt and
                    [x['value'] for x in v['current_rules']]==([val] if val else []) and not v['issues'],
                    ('model mismatch',seed,i,action,t,expected,pt,val,focus))
    return count

def segmented_rows(project,count,tasks=1,calendar=False,years=1):
    from datetime import datetime,timedelta,timezone
    # Synthetic format-3 corpus using the same payload size as the loose test.
    chain='0'*64
    previous=None
    rng=random.Random(200)
    start=datetime(2026-years,1,1,tzinfo=timezone.utc)
    seconds=(datetime(2026,1,1,tzinfo=timezone.utc)-start).days*86400
    for i in range(1,count+1):
        rid=m.uuid.uuid4().hex
        task='A' if tasks==1 else 'T'+str((i-1) if i<=tasks else rng.randrange(tasks))
        p=request('0'*64,i,task)
        p.pop('inputs')
        p.pop('outputs')
        p.update(change='历史批次-%06d'%i,rules=[],artifacts=[],
                 details={'awm13':dict(inputs={},outputs={},level='标准')})
        when=(start+timedelta(seconds=(i-1)*seconds//count)
              if calendar else datetime(2026,1,1,tzinfo=timezone.utc))
        d=dict(project=project,format=3,skill='2.1.1' if calendar else '1.9.2',id=rid,n=i,prev=previous,chain=chain,
               legacy=m.sha(m.encode([])),time=when.isoformat(),files={},data=p)
        raw=m.render(d)
        rel=m.HISTORY+'/H%06d_%s_%s_记录.md'%(i,when.strftime('%Y%m%d-%H%M%S'),rid)
        h=m.sha(raw)
        d.update(path=rel,hash=h)
        yield [rel,raw.decode(),m.encode(m.receipt(d)).decode()]
        chain=m.sha(m.encode([chain,rid,h]))
        previous=rid

def segmented(root,count,tasks=1):
    import archive
    project=m.uuid.uuid4().hex
    built=timed('build',archive.initialize,root,project,segmented_rows(project,count,tasks))
    require(len(built['records'])==count,'construction failed')
    del built
    def read(action,*args):
        return m.main([action,'--project',str(root),*args])
    v=timed('resume',read,'resume')
    require(v['records']==count and not v['issues'] and v['current']['checkpoint']=='行%d'%count,v)
    preview=timed('peek',read,'peek')
    require(preview['checkpoint']==v['current']['checkpoint'] and 'base' not in preview,preview)
    hit=timed('search',read,'search','--query','历史批次-%06d'%(count//2))
    require(hit['total']==1 and hit['items'][0]['record']=='H%06d'%(count//2),hit)
    v=timed('warm',read,'resume')
    if tasks>1:
        result=timed('pending',read,'pending')
        require(result['total']==tasks,'task count')
    p=request(v['base'],count+1,v['selected'])
    out=timed('append',m.quick_save,root,p)
    require(out['number']==count+1 and not out['check']['issues_found'],out)
    end=timed('reread',read,'resume')
    require(end['records']==count+1 and end['current']['checkpoint']=='行%d'%(count+1) and not end['issues'],end)
    (root/archive.DB).write_bytes(b'broken')
    state=timed('rebuild scan',m.scan,root)
    require(timed('rebuild index',archive.refresh,root,state),'index')
    del state
    require(read('peek')['indexed'],'rebuilt index missing')
    doc,_=archive.manifest(root)
    path=root/archive.part_path(doc['segments'][len(doc['segments'])//2])
    data=path.read_bytes()
    path.write_bytes(data[:-1]+b'!')
    for action in ('resume','peek'):
        try:
            read(action)
        except m.Stop:
            continue
        raise AssertionError('damaged segment accepted')
    print('PASS segments',count,'tasks',tasks,flush=True)

def cached(home,count,tasks=1,calendar=False,years=1):
    """Stream the fixture to disk; each measured command starts a fresh interpreter."""
    import subprocess
    import sys
    import archive
    project=m.uuid.uuid4().hex
    root=home/'project'
    root.mkdir()
    private=home/'private'
    m.make(root,archive.DIR)
    doc=dict(format=4,storage=archive.MAGIC,project=project,segments=[],tail=[],latest={},focus=None,
             count=0,head=None,chain='0'*64)
    start=time.perf_counter()
    for row in segmented_rows(project,count,tasks,calendar,years):
        header=m.load(row[2])
        header['data']=dict(task=m.load(row[1].split('~~~json\n')[1].split('\n~~~\n')[0])['data']['task'])
        require(header['chain']==doc['chain'] and header['prev']==doc['head'],'fixture chain')
        archive.push(root,doc,row,header)
        doc.update(head=header['id'],chain=m.sha(m.encode([doc['chain'],header['id'],header['hash']])))
    archive.publish(root,doc)
    print('fixture',count,round(time.perf_counter()-start,3),'s',flush=True)
    def run(action,*args,payload=None,fail=False):
        cmd=[sys.executable,'-B','-X','utf8',str(m.__file__),action,'--project',str(root),
             '--cache-dir',str(private),*args]
        t=time.perf_counter()
        sub=subprocess.run(cmd,input=m.encode(payload) if payload else None,capture_output=True,timeout=7200)
        print(action,round(time.perf_counter()-t,3),'s',flush=True)
        require(sub.returncode==(2 if fail else 0),sub.stdout[:500])
        return m.load(sub.stdout)
    info=run('cache-build')
    require(info['records']==count and info['head']==doc['head'],'index')
    v=run('resume')
    require(v['records']==count and v['current']['checkpoint']=='行%d'%count and not v['issues'],'resume')
    require(run('resume')==v,'cross-process read')
    hit=run('search','--query','历史批次-%06d'%(count//2))
    require(hit['total']==1 and hit['items'][0]['record']=='H%06d'%(count//2),'search')
    p=request(v['base'],count+1,v['selected'])
    out=run('quick-save','--req-json','-','--brief',payload=p)
    require(out['number']==count+1 and not out['check']['issues_found'],'append')
    end=run('resume')
    require(end['records']==count+1 and end['base']==out['base'] and not end['issues'],'tail')
    if calendar:
        from year import audit_year
        audit_year(root,count,tasks,years)
    seg=root/archive.part_path(doc['segments'][len(doc['segments'])//2])
    data=seg.read_bytes()
    seg.write_bytes(data[:-1]+b'!')
    require('指纹' in run('search','--query','xxxyyyzzz',fail=True)['error'],'integrity')
    print('PASS cached',count,tasks,flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--records',type=int,default=10000)
    parser.add_argument('--mode',choices=['random','disk','both','segments','cached'],default='both')
    parser.add_argument('--seeds',type=int,default=10)
    parser.add_argument('--steps',type=int,default=30)
    parser.add_argument('--tasks',type=int,default=1)
    a=parser.parse_args()
    require(a.records>=6,'minimum 6')
    if a.mode=='cached':
        require(a.records>=500 and 1<=a.tasks<=a.records,'minimum 500 rows, tasks within records')
        with tempfile.TemporaryDirectory() as tmp:
            cached(Path(tmp).resolve(),a.records,a.tasks)
        raise SystemExit(0)
    if a.mode=='segments':
        require(a.records>=500 and 1<=a.tasks<=a.records,'minimum 500 rows, tasks within records')
        with tempfile.TemporaryDirectory() as tmp:
            segmented(Path(tmp).resolve(),a.records,a.tasks)
        raise SystemExit(0)
    if a.mode!='random':
        with tempfile.TemporaryDirectory() as tmp:
            disk(Path(tmp).resolve(),a.records)
    if a.mode!='disk':
        require(a.seeds>0 and a.steps>0,'positive counts required')
        total=0
        for seed in range(192,192+a.seeds):
            with tempfile.TemporaryDirectory() as tmp:
                total+=sequence(Path(tmp).resolve(),seed,a.steps)
        print('PASS random',a.steps*a.seeds,'operations',total,'commits',flush=True)
