"""Offline 3.3 regression suite using isolated synthetic projects and fresh CLI processes."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import apm as ap
import archive as ar
import fastread
import memory as m
import stress
import test_repair321 as previous
import workflow as wf


def snapshot(root):
    return {str(p.relative_to(root)):m.sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}


def invoke(root,op,*args,body=None):
    raw=json.dumps(body,ensure_ascii=False).encode()
    result=io.StringIO()
    with patch.object(sys,'stdin',io.TextIOWrapper(io.BytesIO(raw))),contextlib.redirect_stdout(result):
        code=ap.main([op,"--project",str(root),*map(str,args)] +
                     (["--req-json","-"] if body is not None and op!="read-batch" else []))
    return code,json.loads(result.getvalue())


class SessionTests(unittest.TestCase):
    setUp=previous.Repair321Tests.setUp
    git=previous.Repair321Tests.git
    repo=previous.Repair321Tests.repo
    switch=previous.Repair321Tests.switch
    cli=previous.Repair321Tests.cli
    init=previous.Repair321Tests.init
    checkpoint=previous.Repair321Tests.checkpoint
    legacy_save=previous.Repair321Tests.legacy_save

    def plain(self):
        p=self.tmp/"交接 A"
        p.mkdir()
        return p

    def success(self,r,*args,**kwargs):
        rc,obj=self.cli(r,*args,**kwargs)
        self.assertEqual((rc,obj.get("ok")),(0,True),obj)
        return obj

    def test_two_agents_one_file_and_concurrent_edit(self):
        r=self.plain()
        guide=r/"AGENTS.md"
        guide.write_bytes(b"# Existing rules\r\n")
        self.assertFalse(self.success(r,"enable","--dry-run")["changed"])
        self.assertEqual(guide.read_bytes(),b"# Existing rules\r\n")
        self.assertTrue(self.success(r,"enable")["changed"])
        self.assertFalse(self.success(r,"enable")["changed"])
        self.assertTrue(guide.read_bytes().startswith(b"# Existing rules\r\n"))
        self.assertEqual(guide.read_bytes().count(b"ai-project-memory:start"),1)
        f=r/"data"/"结果.txt"
        f.parent.mkdir()
        f.write_bytes(b"synthetic result")
        initial=self.success(r,"start")["data"]
        self.assertFalse(initial["can_continue"])
        body=dict(initial["save"],goal="核对退货清单",done="核对前七条",remaining="第八条待核验",
                  checkpoint="清单第七行",next="核对第八行",verify="逐项对照七条记录",
                  outputs=["data/结果.txt"],rules=[dict(scope="project",key="抽查",
                  value="每批复核",source="用户",reason="避免遗漏")])
        one=self.success(r,"note",body=body)
        retry=self.success(r,"note",body=body)
        self.assertFalse(retry["changed"])
        self.assertEqual(one["data"]["id"],retry["data"]["id"])
        before=snapshot(r)
        two=self.success(f,"start")["data"]
        self.assertEqual(before,snapshot(r))
        self.assertTrue(two["can_continue"])
        self.assertEqual(two["current"]["checkpoint"],"清单第七行")
        self.assertEqual(two["files"],[dict(path="data/结果.txt",role="output")])
        self.assertEqual(two["rules"][0]["value"],"每批复核")
        draft=self.success(r,"start")["data"]["save"]
        save=dict(two["save"],done="核对第八条",next="核对第九条",remaining="第九条待复核",verify="第八条已匹配")
        self.assertTrue(self.success(r,"note",body=save)["changed"])
        stale=dict(save,**draft)
        stale["done"]="过时记录"
        rc,err=self.cli(r,"note",body=stale)
        self.assertEqual((rc,err["status"],err["changed"]),(2,"conflict",False))
        new=self.success(r,"start")["data"]
        self.assertEqual((new["records"],new["current"]["next"]),(2,"核对第九条"))
        self.assertEqual(new["rules"][0]["value"],"每批复核")
        f.write_bytes(b"changed elsewhere")
        rc,err=self.cli(f,"start")
        self.assertEqual((rc,err["status"],err["data"]["can_continue"]),(2,"incomplete",False))
        self.assertNotIn("save",err["data"])
        self.assertNotIn("next",err["data"]["current"])

    def test_brief_view_and_awaiting_user_gate(self):
        r=self.plain()
        self.init(r)
        self.checkpoint(r,task="T001",goal="等待型任务",next="等用户指示：从 A/B 两个方向选一个")
        code,full=self.cli(r,"start")
        self.assertEqual((code,full["data"]["can_continue"],full["data"]["awaiting_user"]),(0,True,True))
        # brief: same handoff fields, no file list, rule keys only, explicit waiting flag
        code,b=self.cli(r,"start","--brief")
        self.assertEqual(code,0,b)
        d=b["data"]
        self.assertTrue(d["brief"] and d["awaiting_user"] and d["can_continue"])
        self.assertNotIn("files",d)
        self.assertNotIn("rules",d)
        self.assertIn("rule_keys",d)
        self.assertIn("save",d)
        self.assertEqual(d["current"]["next"],"等用户指示：从 A/B 两个方向选一个")
        self.assertIn("等用户指示",b["next_action"])
        self.assertLess(len(json.dumps(b,ensure_ascii=False)),len(json.dumps(full,ensure_ascii=False)))
        # status/resume brief share the same shape and flag
        for op in ("status","resume"):
            rc,o=self.cli(r,op,"--brief")
            self.assertEqual((rc,o["data"]["brief"],o["data"]["awaiting_user"]),(0,True,True),o)
        # non-waiting next: awaiting_user False and action stays the normal continue hint
        self.checkpoint(r,task="T001",goal="推进型任务",next="核对第2批样本")
        code,b=self.cli(r,"start","--brief")
        self.assertEqual((code,b["data"]["awaiting_user"]),(0,False),b)
        self.assertNotIn("等用户指示",b["next_action"])
        # batch accepts brief for status/resume
        stream=io.TextIOWrapper(io.BytesIO('[{"op":"status","brief":true}]'.encode()))
        with patch.object(sys,"stdin",stream),contextlib.redirect_stdout(io.StringIO()) as out:
            rc=ap.main(["read-batch","--project",str(r)])
        self.assertEqual(rc,0)
        self.assertTrue(json.loads(out.getvalue())["data"]["items"][0]["data"]["brief"])

    def test_sensitive_rejection_locates_field(self):
        r=self.plain()
        self.init(r)
        st=self.success(r,"start")["data"]["save"]
        body=dict(st,goal="定位测试",done="完成",remaining="无",checkpoint="c",next="核对",
                  verify="合计 38,061.48 元与 ROI 3.44")
        rc,err=self.cli(r,"note",body=body)
        self.assertEqual((rc,err["status"],err["error"]["code"]),(2,"invalid","SENSITIVE_CONTENT_REJECTED"))
        msg=err["error"]["message"]
        self.assertIn("经营数值",msg)
        self.assertIn("定位：字段 verify",msg)
        self.assertIn("ROI 3.44",msg)
        # only the flagged field needs to change; same request, rest untouched
        body2=dict(body,verify="合计与 ROI 见工作簿 01 表合计行")
        out=self.success(r,"note",body=body2)
        self.assertEqual(out["data"]["number"],1)

    def test_332_sensitive_detail_spend_and_pii_masking(self):
        r=self.plain()
        self.init(r)
        st=self.success(r,"start")["data"]["save"]
        base_body=dict(st,goal="定位修正",done="完成",remaining="无",checkpoint="c",next="核对")
        rc,err=self.cli(r,"note",body=dict(base_body,verify="花费 500"))
        self.assertEqual((rc,err["status"],err["error"]["code"]),(2,"invalid","SENSITIVE_CONTENT_REJECTED"))
        self.assertIn("定位：字段 verify 命中「花费 500」",err["error"]["message"])
        rc,err=self.cli(r,"note",body=dict(base_body,verify="花费 3 小时，另外 GMV 1000"))
        self.assertEqual((rc,err["status"]),(2,"invalid"))
        self.assertIn("GMV 1000",err["error"]["message"])
        self.assertNotIn("花费 3 小时",err["error"]["message"])
        rc,err=self.cli(r,"note",body=dict(base_body,verify="联系 alice@example.com"))
        self.assertEqual((rc,err["status"]),(2,"invalid"))
        self.assertIn("定位：字段 verify",err["error"]["message"])
        self.assertNotIn("alice@example.com",err["error"]["message"])
        self.assertNotIn("alice",err["error"]["message"])
        rc,err=self.cli(r,"note",body=dict(base_body,verify="客户名称是张三"))
        self.assertEqual((rc,err["status"]),(2,"invalid"))
        self.assertIn("客户名称是***",err["error"]["message"])
        self.assertNotIn("张三",err["error"]["message"])
        ok=self.success(r,"note",body=dict(base_body,verify="花费 3 小时完成核对"))
        self.assertEqual(ok["data"]["number"],1)

    def test_332_brief_status_resume_and_migrate_in_parent_git(self):
        r=self.plain()
        self.init(r)
        for name in ("a.txt","b.txt"):
            (r/name).write_text(name,encoding="utf8")
        self.checkpoint(r,task="T001",goal="精简视图验证",outputs=["a.txt","b.txt"])
        sb=self.success(r,"start","--brief")["data"]
        self.assertEqual(sb["files_omitted"],2)
        self.assertIn("save",sb)
        for op in ("status","resume"):
            full_base=self.success(r,op)["data"]["base"]
            b=self.success(r,op,"--brief")["data"]
            self.assertEqual((b["files_omitted"],b.get("base")),(2,full_base),b)
        parent_git=self.repo()
        dest=parent_git/"migrated_copy"
        before=snapshot(r)
        out=self.success(r,"migrate","--apply","--destination",dest)
        self.assertTrue(out["changed"])
        self.assertEqual(before,snapshot(r))
        self.assertEqual(self.success(dest,"verify")["status"],"loaded")
        self.assertTrue(self.success(dest,"doctor")["data"]["healthy"])

    def test_332_fast_parse_session_commands_and_release_whitelists(self):
        import release
        for argv in (["start","--project","p","--brief","--task","T001"],
                     ["note","--project","p","--req-json","-","--dry-run","--task","T001"],
                     ["enable","--project","p","--guide","CLAUDE.md","--dry-run"]):
            ns=ap._fast_parse(argv)
            self.assertIsNotNone(ns,argv)
            parsed=ap.build_parser().parse_args(argv)
            for key,val in vars(parsed).items():
                self.assertEqual(getattr(ns,key),val,(argv,key))
        for bad in (["start"],["note","--project","p"],["enable","--project","p","--guide","OTHER.md"],
                    ["start","--project","p","--help"],["note","--project","p","--req-json","-","--unknown"]):
            self.assertIsNone(ap._fast_parse(bad),bad)
        # Ensure release.unpack whitelist lengths cover every declared historical manifest.
        src=release.ROOT/"scripts"/"release.py"
        for ver in ("2.2.7","3.0.1","3.1.0","3.2.0","3.2.1","3.3.0","3.3.1","3.3.2"):
            self.assertTrue(release.manifest(ver),ver)
        self.assertIn("V321",src.read_text(encoding="utf8"))

    def test_file_selects_its_task_and_refuses_two_matches(self):
        r=self.plain()
        self.init(r)
        f=r/"item.txt"
        f.write_bytes(b"example")
        self.checkpoint(r,task="T001",goal="first",outputs=["item.txt"])
        self.checkpoint(r,task="T002",goal="second")
        self.assertEqual(self.success(r,"start")["data"]["current"]["goal"],"second")
        self.assertEqual(self.success(f,"start")["data"]["current"]["goal"],"first")
        self.checkpoint(r,task="T002",goal="second",outputs=["item.txt"])
        rc,o=self.cli(f,"start")
        self.assertEqual((rc,o["error"]["code"]),(2,"FILE_TASK_CONFLICT"))
        self.assertNotIn("current",o["data"])
        self.assertEqual(self.success(f,"start","--task","T002")["data"]["current"]["goal"],"second")

    def test_conflicting_guide_and_protected_marker_preserved(self):
        r=self.plain()
        guide=r/"AGENTS.md"
        guide.write_text("<!-- ai-project-memory:start --> edited",encoding="utf8")
        before=snapshot(r)
        rc,o=invoke(r,"enable")
        self.assertEqual((rc,o["error"]["code"]),(2,"GUIDE_CONFLICT"))
        self.assertEqual(before,snapshot(r))
        self.init(r)
        (r/m.guard.MARK).write_bytes(b'{}')
        before=snapshot(r)
        for op in ("start","enable","note"):
            rc,o=invoke(r,op,body={} if op=="note" else None)
            self.assertEqual((rc,o["status"]),(2,"unsupported"))
        self.assertEqual(before,snapshot(r))

    def test_deleted_original_branch_and_500_sealed_rows(self):
        r=self.repo()
        self.git(r,"tag","main")
        pid=m.new_id()
        rows=list(stress.segmented_rows(pid,500))
        d=ar.decode(rows[-1])
        d["skill"]="3.1.0"
        d["data"]["goal"]="ONLY_MAIN"
        d["data"]["details"]["v3_workspace"]=dict(v=1,tag="branch:heads/main",kind="git-branch")
        d["hash"]=m.sha(m.render({k:v for k,v in d.items() if k not in ("path","hash")}))
        rows[-1]=ar.frame(d)
        ar.initialize(r,pid,rows)
        self.git(r,"update-ref","refs/heads/heads/main","HEAD")
        self.switch(r,"heads/main")
        self.git(r,"update-ref","-d","refs/heads/main")
        before=snapshot(r/m.INDEX)
        cache=self.tmp/"cache"
        self.assertEqual(len(ap.workspace_context(r,with_refs=True)["branch_refs"]),1)
        for op in ("resume","start","status","verify","handoff","search","read-index","delta-save"):
            extra=["--query","ONLY_MAIN"] if op=="search" else ["--cache-dir",cache] if op=="read-index" else []
            body=dict(task="A",change="测试推进",verify="核对一行") if op=="delta-save" else None
            rc,o=invoke(r,op,*extra,body=body)
            self.assertEqual((rc,o["status"],o["changed"]),(2,"conflict",False),o)
            self.assertNotIn("ONLY_MAIN",json.dumps(o))
        self.assertFalse(cache.exists())
        self.assertEqual(before,snapshot(r/m.INDEX))

    def test_manual_binding_preserves_original_and_excludes_wrong_ref(self):
        r=self.repo()
        self.git(r,"tag","main")
        self.init(r)
        self.legacy_save(r,"branch:heads/main","ONLY_MAIN")
        before=snapshot(r/m.INDEX)
        cmd=["confirm-branch","--record","H000001","--ref","refs/heads/main"]
        self.assertFalse(self.success(r,*cmd)["changed"])
        self.assertEqual(before,snapshot(r/m.INDEX))
        self.assertTrue(self.success(r,*cmd,"--apply")["changed"])
        after=snapshot(r/m.INDEX)
        self.assertTrue(all(after[k]==v for k,v in before.items()))
        cache=self.tmp/"cache"
        self.success(r,"read-index",cache=cache)
        hit=self.success(r,"resume","--explain",cache=cache)
        self.assertEqual((hit["performance"]["route"],hit["data"]["current"]["goal"]),("verified-index","ONLY_MAIN"))
        self.git(r,"update-ref","refs/heads/heads/main","HEAD")
        self.switch(r,"heads/main")
        rc,o=self.cli(r,"resume",cache=cache)
        self.assertEqual((rc,o["status"]),(2,"missing"))
        self.assertNotIn("ONLY_MAIN",json.dumps(o))
        rc,o=self.cli(r,"confirm-branch","--record","H000001","--ref","refs/heads/heads/main","--apply")
        self.assertEqual((rc,o["status"]),(2,"conflict"))

    def test_detached_all_and_doctor_do_not_leak(self):
        r=self.repo()
        self.init(r)
        (r/"source").write_text("before",encoding="utf8")
        self.legacy_save(r,"branch:heads/main","ONLY_MAIN",task="PRIVATE_TASK",inputs=["source"])
        (r/"source").write_text("after",encoding="utf8")
        rc,o=invoke(r,"doctor")
        self.assertEqual((rc,o["status"],o["data"]["healthy"]),(0,"conflict",False))
        self.assertNotIn("PRIVATE_TASK",json.dumps(o))
        self.git(r,"checkout","-q","--detach","HEAD")
        for op in ("resume","search","handoff","read-batch"):
            extra=[] if op=="read-batch" else ["--all-branches"]
            if op=="search":extra+=["--query","ONLY_MAIN"]
            rc,o=invoke(r,op,*extra,body=[dict(op="resume",all_branches=True)] if op=="read-batch" else None)
            self.assertEqual((rc,o["status"]),(2,"conflict"),o)
            self.assertNotIn("ONLY_MAIN",json.dumps(o))
            self.assertNotIn("items",o["data"])

    def test_unborn_and_detached_delta(self):
        r=self.repo(commit=False)
        self.init(r)
        self.checkpoint(r)
        self.success(r,"read-index",cache=self.tmp/"c")
        self.assertEqual(invoke(r,"read-batch",body=[{"op":"resume"}])[0],0)
        self.git(r,"commit","--allow-empty","-qm","first")
        self.git(r,"checkout","-q","--detach","HEAD")
        self.checkpoint(r,goal="分离测试")
        d=self.success(r,"start")["data"]
        q=dict(d["save"],change="推进一步",verify="核实第八条",done="完成下一步")
        self.success(r,"delta-save",body=q)
        self.assertEqual(self.success(r,"start")["data"]["current"]["goal"],"分离测试")
        self.assertTrue(wf.full_commit("a"*40) and wf.full_commit("a"*64))
        self.assertFalse(wf.full_commit("a"*41))

    def test_tag_retry_switch_base_and_legacy_writer(self):
        r=self.repo()
        self.init(r)
        q=previous.payload(goal="ONLY_MAIN",base=self.success(r,"start")["data"]["save"]["base"])
        self.success(r,"checkpoint",body=q)
        self.git(r,"tag","main")
        self.assertFalse(self.success(r,"checkpoint",body=q)["changed"])
        prior=self.success(r,"resume")["data"]["base"]
        self.git(r,"update-ref","refs/heads/other","HEAD")
        self.switch(r,"other")
        before=snapshot(r/m.INDEX)
        rc,o=self.cli(r,"checkpoint",body=previous.payload(base=prior))
        self.assertEqual((rc,o["error"]["code"]),(2,"STALE_WORKSPACE"))
        rc,o=self.cli(r,"delta-save",script="memory.py",body=dict(task="T001",base=m.scan(r)["base"],
                    request="old-client",change="错误继承",verify="不允许写入"))
        self.assertEqual(rc,2)
        self.assertIn("分支",o["error"])
        self.assertEqual(before,snapshot(r/m.INDEX))
        self.assertNotIn("ONLY_MAIN",json.dumps(self.success(r,"start")))
        self.assertTrue(self.success(r,"doctor")["data"]["healthy"])

    def test_real_lock_ref_creation(self):
        r=self.repo()
        self.init(r)
        self.checkpoint(r)
        before=snapshot(r/m.INDEX)
        data=self.success(r,"start")["data"]
        q=dict(data["save"],change="并发尝试",verify="复核引用",done="不应落盘")
        with ThreadPoolExecutor(1) as pool:
            with m.lock(r):
                pending=pool.submit(self.cli,r,"delta-save",body=q)
                time.sleep(2.5)
                self.assertFalse(pending.done())
                self.git(r,"update-ref","refs/heads/heads/main","HEAD")
            rc,o=pending.result(timeout=60)
        self.assertEqual((rc,o["status"],o["changed"]),(2,"conflict",False),o)
        self.assertEqual(before,snapshot(r/m.INDEX))

    def test_partial_directory_failure_rechecks_git(self):
        r=self.repo()
        self.git(r,"update-ref","refs/heads/heads/main","HEAD")
        orig=os.scandir
        def denied(path):
            if str(path).replace("\\","/").endswith("/refs/heads/heads"):
                raise PermissionError("synthetic")
            return orig(path)
        with patch.object(os,"scandir",side_effect=denied):
            self.assertEqual(len(ap.workspace_context(r,with_refs=True)["branch_refs"]),2)

    def test_handoff_batch_and_index_last_check(self):
        r=self.repo()
        self.init(r)
        self.checkpoint(r,goal="ONLY_MAIN")
        self.git(r,"update-ref","refs/heads/other","HEAD")
        output=self.tmp/"handoff.md"
        cache=self.tmp/"cache"
        for owner,key,op,opts in ((ap,"handoff_markdown","handoff",["--output",output]),
                                  (ar,"verify_parts","read-batch",[]),
                                  (fastread,"_publish","read-index",["--cache-dir",cache])):
            self.switch(r,"main")
            orig=getattr(owner,key)
            def switch(*a,**kw):
                self.switch(r,"other")
                return orig(*a,**kw)
            with patch.object(owner,key,side_effect=switch):
                rc,o=invoke(r,op,*opts,body=[dict(op="resume")] if op=="read-batch" else None)
            self.assertEqual((rc,o["status"]),(2,"conflict"),o)
            self.assertNotIn("ONLY_MAIN",json.dumps(o))
            self.assertNotIn("items",o["data"])
            self.assertFalse(output.exists())
            self.assertFalse(list(cache.glob("*.cache")))

    def test_git_failure_commit_receipt_and_init(self):
        r=self.repo()
        with patch.object(ap,"identity_document",side_effect=ap._git_unavailable()):
            rc,o=invoke(r,"init")
        self.assertEqual((rc,o["changed"]),(2,False))
        self.assertFalse((r/m.INDEX).exists())
        self.init(r)
        old=ap.read_git
        def late(path):
            if m.scan(path)["records"]:
                raise ap._git_unavailable()
            return old(path)
        with patch.object(ap,"read_git",side_effect=late):
            rc,o=invoke(r,"checkpoint",body=previous.payload())
        self.assertEqual((rc,o["changed"],o["data"]["write_state"]),(2,True,"committed"))
        self.assertEqual(o["data"]["id"],m.scan(r)["records"][0]["id"])

    def test_recovery_rejects_invalid_proof_chain_and_nonrequired(self):
        for mode in ("proof","genesis","optional","missing","orphan","mixed"):
            r=self.tmp/mode
            r.mkdir()
            m.quick_save(r,previous.payload(base=m.scan(r)["base"]),auto=True)
            if mode=="mixed":
                m.quick_save(r,previous.payload(base=m.scan(r)["base"],goal="second"),auto=True)
            d=m.scan(r)["records"][-1]
            if mode=="optional":
                d["data"]["details"]["vendor"]="a\0b"
            else:
                d["data"]["done"]="a\0b"
            if mode in ("genesis","mixed"):
                d.update(chain="e"*64,prev="1"*32)
            body=m.render({k:v for k,v in d.items() if k not in ("path","hash")})
            (r/d["path"]).write_bytes(body)
            d["hash"]=m.sha(body)
            proof=r/m.PROOF/(d["id"]+".json")
            if mode!="proof":
                proof.write_bytes(m.encode(m.receipt(d)))
            ar.pin(r,d)
            if mode=="missing":
                proof.rename(self.tmp/"extra.json")
            if mode=="orphan":
                (proof.parent/("c"*32+".json")).write_bytes(m.encode(m.receipt(d)))
            before=snapshot(r)
            dest=self.tmp/("fixed-"+mode)
            rc,o=invoke(r,"recover-legacy","--apply","--destination",dest)
            self.assertEqual((rc,o["status"],o["changed"]),(2,"unsupported",False),mode)
            self.assertFalse(dest.exists())
            self.assertEqual(snapshot(r),before)

    def test_noncanonical_negative_pagination(self):
        for flag in ("--start","--limit"):
            argv=["search","--query","词",flag,"-1_0",flag,"1"]
            self.assertIsNone(ap._fast_parse(argv))
            with self.assertRaises(ap.ApmError) as caught:
                ap.build_parser().parse_args(argv)
            self.assertIn("expected one argument",str(caught.exception))

    def test_bad_input_never_publishes_cache(self):
        r=self.plain()
        self.init(r)
        self.checkpoint(r)
        cache=self.tmp/"private"
        self.success(r,"read-index",cache=cache)
        before=snapshot(self.tmp)
        base=m.scan(r)["base"]
        for mode in ("save","quick-save","delta-save","batch"):
            q=previous.payload(done="a\0b",base=base)
            if mode=="delta-save":
                q={k:q[k] for k in ("task","base","request","change","done","verify")}
            opts=[]
            if mode=="batch":
                opts=["--file","-","--write"]
                q={"read":[{"action":"resume"}],"save":q}
            rc,o=self.cli(r,mode,*opts,script="memory.py",cache=cache,body=q,stdin_save=mode in ("save","batch"))
            self.assertEqual(rc,2)
            self.assertIn("必填字段",o["error"])
            self.assertEqual(before,snapshot(self.tmp))
        for k in m.KEYS:
            q=previous.payload(base=base)
            q[k]+="\0test"
            rc,o=invoke(r,"checkpoint",body=q)
            self.assertEqual((rc,o["ok"],o["changed"]),(2,False,False),k)
            self.assertEqual(before,snapshot(self.tmp))


class DisableAndSession340Tests(unittest.TestCase):
    """3.4.0 regressions: disable symmetry, note --task, awaiting_user gating."""

    def setUp(self):
        previous.Repair321Tests.setUp(self)
        self._names=iter(range(1,500))
    cli=previous.Repair321Tests.cli
    init=previous.Repair321Tests.init
    checkpoint=previous.Repair321Tests.checkpoint

    def fresh(self):
        p=self.tmp/("交接 "+str(next(self._names)))
        p.mkdir()
        return p

    def success(self,r,*args,**kwargs):
        rc,obj=self.cli(r,*args,**kwargs)
        self.assertEqual((rc,obj.get("ok")),(0,True),obj)
        return obj

    def test_disable_removes_only_managed_block_and_is_idempotent(self):
        for original in (b"# Existing rules\r\n\r\nKeep me\r\n",
                         b"# Only LF\nline\n",
                         b"",
                         b"\xef\xbb\xbf# Existing BOM Guide\r\n",
                         b"\xef\xbb\xbf# BOM LF\n"):
            r = self.fresh()
            guide = r/"AGENTS.md"
            if original:
                guide.write_bytes(original)
            enabled = self.success(r, "enable")
            self.assertTrue(enabled["changed"])
            stamped = guide.read_bytes()
            self.assertIn(b"ai-project-memory:start", stamped)
            # dry-run reports the removal without writing
            dry = self.success(r, "disable", "--dry-run")
            self.assertFalse(dry["changed"])
            self.assertTrue(dry["data"]["would_remove"])
            self.assertEqual(guide.read_bytes(), stamped)
            # real removal restores the original bytes exactly
            removed = self.success(r, "disable")
            self.assertTrue(removed["changed"])
            self.assertTrue(removed["data"]["removed"])
            self.assertEqual(guide.read_bytes(), original)
            # second run is a clean no-op
            again = self.success(r, "disable")
            self.assertFalse(again["changed"])
            self.assertFalse(again["data"]["removed"])
            self.assertEqual(guide.read_bytes(), original)
            # history/records are never touched by disable
            self.assertTrue((r/m.INDEX/"AWM"/"project.json").exists())
        # UTF-8 BOM immediately followed by managed block must not eat '<' or raise GUIDE_CONFLICT.
        r_bom = self.fresh()
        self.init(r_bom)
        g_bom = r_bom/"AGENTS.md"
        g_bom.write_bytes(b"\xef\xbb\xbf" + session_block() + b"\n")
        rem = self.success(r_bom, "disable")
        self.assertTrue(rem["changed"] and rem["data"]["removed"])
        self.assertEqual(g_bom.read_bytes(), b"\xef\xbb\xbf")

    def test_disable_on_corrupted_memory_tail_join_and_concurrent_change(self):
        # Corrupted project memory must not block safely disabling the guide block.
        r = self.fresh()
        guide = r/"AGENTS.md"
        guide.write_bytes(b"# Rules\n")
        self.success(r, "enable")
        (r/m.META).write_bytes(b"{corrupted")
        rem = self.success(r, "disable")
        self.assertTrue(rem["changed"] and rem["data"]["removed"])
        self.assertEqual(guide.read_bytes(), b"# Rules\n")
        # Non-empty head without trailing LF + non-empty tail must not glue lines together.
        r2 = self.fresh()
        self.init(r2)
        g2 = r2/"AGENTS.md"
        g2.write_bytes(b"# Rules\n\n" + session_block() + b"\n## More\n")
        rem2 = self.success(r2, "disable")
        self.assertTrue(rem2["changed"])
        self.assertEqual(g2.read_bytes(), b"# Rules\n## More\n")
        # Concurrent edit before write reports changed=False (never None).
        r3 = self.fresh()
        g3 = r3/"AGENTS.md"
        g3.write_bytes(b"# Base\n")
        self.success(r3, "enable")
        orig_lock = m.lock
        @contextlib.contextmanager
        def mutate_in_lock(root):
            with orig_lock(root):
                g3.write_bytes(g3.read_bytes() + b"\n# Edited concurrently\n")
                yield
        with patch.object(m, "lock", mutate_in_lock):
            rc, out = invoke(r3, "disable")
        self.assertEqual((rc, out["status"], out["error"]["code"], out["changed"]),
                         (2, "conflict", "CONCURRENT_CHANGE", False), out)

    def test_disable_reports_conflict_for_edited_or_partial_block(self):
        r = self.fresh()
        self.success(r, "enable")
        guide = r/"AGENTS.md"
        raw = guide.read_bytes()
        # Edit the managed block body: markers exist but content differs.
        edited = raw.replace("项目已启用".encode("utf-8"), "项目已被改写".encode("utf-8"))
        self.assertNotEqual(edited, raw)
        guide.write_bytes(edited)
        rc, out = self.cli(r, "disable")
        self.assertEqual((rc, out["status"], out["error"]["code"]), (2, "conflict", "GUIDE_CONFLICT"))
        self.assertEqual(guide.read_bytes(), edited)
        # Duplicate block is also refused, never force-deleted.
        guide.write_bytes(raw + b"\n" + session_block())
        rc, out = self.cli(r, "disable")
        self.assertEqual((rc, out["error"]["code"]), (2, "GUIDE_CONFLICT"))
        # No block at all -> ok, unchanged
        guide.write_bytes(b"# Just rules\n")
        rc, out = self.cli(r, "disable")
        self.assertEqual((rc, out["changed"], out["ok"]), (0, False, True))

    def test_disable_and_enable_share_guide_whitelist(self):
        r = self.fresh()
        guide = r/"GEMINI.md"
        guide.write_text("# Gemini\n", encoding="utf-8")
        self.assertTrue(self.success(r, "enable", "--guide", "GEMINI.md")["changed"])
        self.assertEqual(guide.read_text(encoding="utf-8"), "# Gemini\n\n\n" + __import__("session").GUIDE + "\n")
        self.assertTrue(self.success(r, "disable", "--guide", "GEMINI.md")["data"]["removed"])
        self.assertEqual(guide.read_text(encoding="utf-8"), "# Gemini\n")
        ns = ap._fast_parse(["disable", "--project", str(r), "--guide", "GEMINI.md", "--dry-run"])
        self.assertEqual((ns.operation, ns.guide, ns.dry_run), ("disable", "GEMINI.md", True))
        self.assertIsNone(ap._fast_parse(["disable", "--project", str(r), "--guide", "OTHER.md"]))

    def test_note_task_option_and_non_focus_branch_line(self):
        r = self.fresh()
        self.init(r)
        st = self.success(r, "start")["data"]["save"]
        # --task supplies the task when JSON omits it
        body = {k: v for k, v in st.items() if k != "task"}
        body.update(title="命令行任务", goal="命令行任务目标", done="完成第一步内容",
                    remaining="剩余第二步", checkpoint="断点甲", next="下一步乙", verify="已核验数据")
        rc, out = self.cli(r, "note", "--task", "T009", body=body)
        self.assertEqual((rc, out["ok"]), (0, True), out)
        self.assertEqual(out["data"]["task"], "T009")
        # conflicting CLI --task and JSON task is refused
        rc, out = self.cli(r, "note", "--task", "T010", body=dict(body, task="T009"))
        self.assertEqual((rc, out["status"], out["error"]["code"]), (2, "conflict", "TASK_MISMATCH"))
        # A side-line task explicitly saved with focus=False keeps focus=False when updated.
        self.checkpoint(r, task="T002", goal="主线任务", focus=True)
        st2 = self.success(r, "start")["data"]["save"]
        side = {"task": "T003", "title": "支线任务", "goal": "支线目标", "status": "进行中",
                "change": "支线建立", "done": "支线第一步", "remaining": "支线剩余",
                "checkpoint": "支线断点", "next": "支线下一步", "verify": "支线已核"}
        rc, saved = self.cli(r, "checkpoint", body=dict(side, request="side-1", base=st2["base"], focus=False))
        self.assertEqual(rc, 0, saved)
        self.assertEqual(self.success(r, "start")["data"]["current"]["task"], "T002")
        started = self.success(r, "start")["data"]
        update = dict(started["save"], task="T003", done="支线第二步已完成", next="支线再下一步",
                      remaining="支线余项", checkpoint="支线新断点", verify="支线再次已核")
        rc, out = self.cli(r, "note", body=update)
        self.assertEqual((rc, out["ok"]), (0, True), out)
        self.assertEqual(self.success(r, "start")["data"]["current"]["task"], "T002")
        # And the side-line record really got focus=False (did not steal focus)
        recs = [x for x in m.scan(r)["records"] if x["data"]["task"] == "T003"]
        self.assertFalse(recs[-1]["data"].get("focus", True))

    def test_awaiting_user_variants_and_no_leak_on_changed_file(self):
        r = self.fresh()
        self.init(r)
        f = r/"result.txt"
        f.write_bytes(b"v1")
        self.checkpoint(r, task="T001", goal="等待型任务", outputs=["result.txt"],
                        next="1. 等待用户确认 A 还是 B")
        d = self.success(r, "start")["data"]
        self.assertTrue(d["awaiting_user"] and d["can_continue"])
        self.checkpoint(r, task="T001", goal="等待型任务", outputs=["result.txt"],
                        next="- 等下一步指示：选方向")
        self.assertTrue(self.success(r, "start")["data"]["awaiting_user"])
        self.checkpoint(r, task="T001", goal="等待型任务", outputs=["result.txt"],
                        next="Waiting for user to choose")
        self.assertTrue(self.success(r, "start")["data"]["awaiting_user"])
        self.checkpoint(r, task="T001", goal="等待型任务", outputs=["result.txt"],
                        next="请用户确认是否继续")
        self.assertTrue(self.success(r, "start")["data"]["awaiting_user"])
        self.checkpoint(r, task="T001", goal="等待型任务", outputs=["result.txt"],
                        next="核对下一批样本")
        self.assertFalse(self.success(r, "start")["data"]["awaiting_user"])
        # File changed after recording -> incomplete; awaiting_user must not leak True.
        self.checkpoint(r, task="T001", goal="等待型任务", outputs=["result.txt"],
                        next="等用户指示：选 A 或 B")
        before = self.success(r, "start")["data"]
        self.assertTrue(before["awaiting_user"])
        f.write_bytes(b"v2")
        rc, changed = self.cli(r, "start")
        self.assertEqual((rc, changed["status"], changed["data"]["can_continue"]), (2, "incomplete", False))
        self.assertFalse(changed["data"]["awaiting_user"])
        self.assertNotIn("等用户指示", changed["next_action"])

    def test_legacy_only_start_breaks_init_loop(self):
        r = self.fresh()
        (r/"001_旧档.md").write_text("旧版说明文字", encoding="utf-8")
        rc, out = self.cli(r, "start")
        self.assertEqual((rc, out["status"]), (2, "incomplete"), out)
        self.assertFalse(out["data"]["needs_init"])
        self.assertTrue(out["data"]["legacy_only"])
        self.assertEqual(out["data"]["legacy_digest"], m.scan(r)["legacy_digest"])
        self.assertIn("legacy_digest", out["next_action"])
        self.assertIn("checkpoint", out["next_action"])
        # Plain missing directory still asks for init.
        empty = self.fresh()
        rc, missing = self.cli(empty, "start")
        self.assertEqual((rc, missing["data"]["needs_init"]), (0, True))
        # And after review=legacy_digest the first baseline is accepted.
        state = m.scan(r)
        body = dict(task="T001", request="legacy-first", base=state["base"], title="旧档基线",
                    goal="核对旧档", change="建立基线", done="已逐条核对旧档",
                    remaining="无剩余", checkpoint="旧档第1段", next="按用户要求推进",
                    verify="已核对旧档原文", review=state["legacy_digest"])
        rc, saved = self.cli(r, "checkpoint", body=body)
        self.assertEqual(rc, 0, saved)

    def test_forty_char_sha1_and_scp_remote_are_not_false_positives(self):
        commit = ("138" + "0123456789" * 3 + "abcdef01")[:40]
        self.assertEqual(wf.sensitive({"done": "核对提交 " + commit + " 的差异"}), [])
        a = ap.sanitized_remote_hash("user@github.com:org/repo")
        b = ap.sanitized_remote_hash("ssh://github.com/org/repo")
        self.assertEqual(a, b)
        self.assertNotEqual(a, ap.sha(b"local-remote:user@github.com:org/repo"))
        self.assertEqual(ap.sanitized_remote_hash("https://token@github.com/org/repo"),
                         ap.sanitized_remote_hash("https://github.com/org/repo"))

    def test_write_path_secret_rejection_reports_field_location_end_to_end(self):
        r = self.fresh()
        self.init(r)
        st = self.success(r, "start")["data"]["save"]
        samples = [
            ("api_key=abcdefghijklmnop", "abcdefghijklmnop"),
            ("password=hunter2", "hunter2"),
            ("Bearer abcdefghijklmnop", "abcdefghijklmnop"),
            ("sk-0123456789abcdef0123456789abcdef", "0123456789abcdef0123456789abcdef"),
            ("cookie: session_secret_xyz", "session_secret_xyz"),
            ("authorization: mysecretvalue", "mysecretvalue"),
            ("验证码：123456", "123456"),
        ]
        for bad_verify, secret_val in samples:
            body = dict(st, goal="核对凭证定位", title="凭证定位", done="完成检查",
                        remaining="无剩余", checkpoint="第1行", next="核对第2行",
                        verify=bad_verify)
            rc, out = self.cli(r, "note", body=body)
            self.assertEqual((rc, out["status"], out["error"]["code"]),
                             (2, "invalid", "SENSITIVE_CONTENT_REJECTED"), (bad_verify, out))
            self.assertIn("定位：字段 verify", out["error"]["message"], (bad_verify, out))
            self.assertNotIn(secret_val, out["error"]["message"], (bad_verify, out))
        # Also verify checkpoint CLI and direct memory.save() include field location.
        ckpt = dict(previous.payload(base=m.scan(r)["base"]), verify="api_key=abcdefghijklmnop")
        rc, out = self.cli(r, "checkpoint", body=ckpt)
        self.assertEqual((rc, out["error"]["code"]), (2, "SENSITIVE_CONTENT_REJECTED"), out)
        self.assertIn("定位：字段 verify", out["error"]["message"], out)
        self.assertNotIn("abcdefghijklmnop", out["error"]["message"], out)
        p = dict(request="direct-sec-1", base=m.scan(r)["base"], task="T001", title="直写",
                 goal="核对直写", status="进行中", change="测试", done="完成", remaining="剩余",
                 checkpoint="行1", next="行2", verify="api_key=abcdefghijklmnop")
        with self.assertRaises(m.Stop) as ctx:
            m.save(r, p)
        self.assertIn("定位：字段 verify", str(ctx.exception))
        self.assertNotIn("abcdefghijklmnop", str(ctx.exception))

    def test_start_status_resume_counts_and_note_empty_task_rejected(self):
        r = self.fresh()
        self.init(r)
        self.checkpoint(r, task="T001", goal="主任务",
                        rules=[dict(scope="project", key="格式", value="UTF-8", source="用户", reason="统一")])
        self.checkpoint(r, task="T002", goal="副任务", focus=False)
        s_full = self.success(r, "start")["data"]
        s_brief = self.success(r, "start", "--brief")["data"]
        st_brief = self.success(r, "status", "--brief")["data"]
        rs_brief = self.success(r, "resume", "--brief")["data"]
        self.assertEqual((s_full["rule_count"], s_full["task_count"]), (1, 2))
        self.assertEqual((s_brief["rule_count"], s_brief["task_count"]), (1, 2))
        self.assertEqual(st_brief["task_count"], 2)
        self.assertEqual(rs_brief["task_count"], 2)
        # --task "" must not be silently ignored in note.
        body = dict(s_full["save"], done="完成", remaining="无", checkpoint="第1行", next="继续", verify="已核")
        rc, out = self.cli(r, "note", "--task", "", body=body)
        self.assertEqual((rc, out["error"]["code"]), (2, "INVALID_TASK"), out)


def session_block():
    import session
    return session.GUIDE.encode("utf-8")


if __name__=="__main__":
    unittest.main(verbosity=2)
