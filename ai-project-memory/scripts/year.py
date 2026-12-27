"""Accelerated calendar simulation. No real project arguments accepted."""
from datetime import date,datetime,timedelta,timezone
import argparse
import io
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch
import os
for _key in ('AWM_CACHE_DIR','AWM_VAULT_DIR','AWM_PROTECTION_HOME'):
    os.environ.pop(_key,None)
import memory as m
import stress
import guard

def audit_year(root,count,tasks,years=1):
    """Compare every synthetic request and checkpoint against an independent counter."""
    from collections import Counter
    from random import Random
    rng=Random(200)
    doc,_=m.archive.manifest(root)
    start=date(2026-years,1,1)
    days=(date(2026,1,1)-start).days
    counts=Counter()
    previous=None
    for i,row in enumerate(m.archive.frames(root,doc),1):
        if i>count:
            break
        d=m.load(row[1].split('~~~json\n')[1].rsplit('\n~~~\n',1)[0])
        p=d['data']
        expected='A' if tasks==1 else 'T'+str(i-1 if i<=tasks else rng.randrange(tasks))
        when=datetime.fromisoformat(d['time'])
        stress.require(d['n']==i and p['task']==expected and p['request']=='req'+str(i)
                       and p['checkpoint']=='行%d'%i and p['change']=='历史批次-%06d'%i
                       and d['prev']==previous and start<=when.date()<date(2026,1,1) and
                       (when.date()-start).days==(i-1)*days//count,'calendar mismatch')
        previous=d['id']
        counts[when.date()]+=1
    stress.require(len(counts)==days and sum(counts.values())==count,'lost calendar rows')
    print('PASS volume',sum(counts.values()),len(counts),min(counts.values()),max(counts.values()),flush=True)

def simulate(home,days,per_day):
    root=home/'source'
    root.mkdir()
    vault=home/'vault'
    cache=home/'private'
    start=time.perf_counter()
    day=date(2025,1,1)
    seq=0
    interrupted=0
    repeated=0
    def run(action,*args,payload=None):
        with patch.object(sys,'stdin',io.TextIOWrapper(io.BytesIO(m.encode(payload)))):
            return m.main([action,'--project',str(root),'--vault',str(vault),'--cache-dir',str(cache),*args])
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return datetime.combine(day,datetime.min.time(),tzinfo=timezone.utc)+timedelta(hours=9,seconds=seq%per_day)
    with patch.object(guard,'today',lambda:day.isoformat()),patch.object(m,'datetime',Clock):
        base=run('protect')['base']
        run('cache-build')
        for j in range(days):
            day=date(2025,1,1)+timedelta(days=j)
            for k in range(per_day):
                seq+=1
                task='T%d'%(seq%9)
                p=stress.request(base,seq,task)
                if k==0:
                    p['details']={'原始需求':'第%d天原始工作范围'%j}
                    p['rules']=[dict(scope='task',key='范围',value='批次%d'%seq,source='用户',reason='已确认范围')]
                intent=dict(task=task,request=p['request'],base=base,intent='核对批次%d'%seq)
                run('begin','--file','-',payload=intent)
                if seq%17==0:
                    r=run('resume','--minimal')
                    stress.require(r['protection']['pending']==intent and 'next' not in (r.get('current') or {}),'lost intent')
                    stress.require(run('begin','--file','-',payload=intent)['reused'],'duplicate intent')
                    interrupted+=1
                if seq%61==0:
                    with patch.object(guard.Vault,'commit',side_effect=OSError('simulated interruption')):
                        try:
                            run('quick-save','--req-json','-','--brief',payload=p)
                        except OSError:
                            pass
                        else:
                            raise AssertionError('fault not triggered')
                    r=run('reconcile')
                    stress.require(r['committed'] and r['request']==p['request'],'repair')
                    interrupted+=1
                else:
                    r=run('quick-save','--req-json','-','--brief',payload=p)
                    stress.require(r['number']==seq and not r['protection']['pending'],'receipt')
                base=r['base']
                if seq%31==0:
                    again=run('quick-save','--req-json','-','--brief',payload=p)
                    stress.require(again['id']==r['id'] and again['base']==base,'duplicate save')
                    repeated+=1
            h=run('health')
            stress.require(h['backup_verified'] and not h['issues'] and h['records']==seq and h['base']==base,'health')
            if j%30==0:
                print(day,seq,round(time.perf_counter()-start,2),flush=True)
        restored=home/'restored'
        run('recover','--destination',str(restored))
        x=m.scan(root)
        y=m.scan(restored)
        stress.require(x['records']==y['records'] and x['chain']==y['chain'],'restore')
        for n,d in enumerate(y['records'],1):
            p=d['data']
            stress.require(d['n']==n and p['request']=='req'+str(n) and p['checkpoint']=='行%d'%n and
                           p['task']=='T%d'%(n%9),'independent oracle')
        from collections import Counter
        dates=Counter(datetime.fromisoformat(d['time']).astimezone(timezone.utc).date() for d in y['records'])
        stress.require(dates==Counter({date(2025,1,1)+timedelta(days=j):per_day for j in range(days)}),'daily coverage')
        stress.require(len(y['records'])==seq and run('requirements')['total']==days*2,'requirements')
        print('PASS',days,seq,'interruptions',interrupted,'retries',repeated,'daily',len(list(vault.glob('day-*'))),
              'monthly',len(list(vault.glob('full-*'))),'seconds',round(time.perf_counter()-start,2),flush=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--days',type=int,default=365)
    parser.add_argument('--per-day',type=int,default=2)
    parser.add_argument('--bulk',action='store_true',help='one million dated rows, 1000 tasks in a fresh project')
    parser.add_argument('--years',type=int,choices=(1,2,3),help='calendar span for --bulk, ending in 2025')
    args=parser.parse_args()
    if args.years and not args.bulk:
        parser.error('--years requires --bulk')
    stress.require(args.days>0 and args.per_day>0,'positive counts required')
    with tempfile.TemporaryDirectory() as tmp:
        if args.bulk:
            stress.cached(Path(tmp).resolve(),1000000,1000,True,args.years or 1)
        else:
            simulate(Path(tmp).resolve(),args.days,args.per_day)
