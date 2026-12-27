"""Regression tests for the 3.2.1 compatibility and identity repairs.

All repositories, projects, requests, receipts and caches are synthetic and
live below one TemporaryDirectory. No installed skill, real project or host
Git configuration is touched.
"""
from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

sys.dont_write_bytecode = True
for _key in ("AWM_CACHE_DIR", "AWM_VAULT_DIR", "AWM_PROTECTION_HOME"):
    os.environ.pop(_key, None)

import apm as ap
import fastread as fr
import memory as m
import workflow as wf

HERE = Path(__file__).resolve().parent


def payload(task="T001", request=None, goal="合成进度", **extra):
    data = dict(task=task, request=request or uuid.uuid4().hex,
                title="合成测试任务", goal=goal, status="进行中",
                change="推进合成验证", done="第一轮样本完成",
                remaining="核对第二轮", checkpoint="检查点甲",
                next="复核样本", verify="已核对合成编号")
    data.update(extra)
    return data


class Repair321Tests(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="apm-repair321-")
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name).resolve()
        self.env = os.environ.copy()
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE"):
            self.env.pop(key, None)
        self.env.update({
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0", "GIT_CEILING_DIRECTORIES": str(self.tmp),
            "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
            "HOME": str(self.tmp), "USERPROFILE": str(self.tmp),
            "LOCALAPPDATA": str(self.tmp), "APPDATA": str(self.tmp),
            "TEMP": str(self.tmp), "TMP": str(self.tmp),
            "PYTHONNOUSERSITE": "1",
        })

    def git(self, root, *args, check=True):
        if not shutil.which("git"):
            self.skipTest("git is required for this local test")
        cmd = ["git", "-C", str(root), "-c", "user.name=Synthetic",
               "-c", "user.email=synthetic@example.invalid",
               "-c", "core.hooksPath=" + str(self.tmp / "no-hooks"), *map(str, args)]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=60, env=self.env)
        if check and proc.returncode:
            self.fail(proc.stderr.decode("utf-8", "replace"))
        return proc.stdout.decode("utf-8", "replace").strip()

    def repo(self, name="repo", commit=True):
        if not shutil.which("git"):
            self.skipTest("git is required for this local test")
        root = self.tmp / name
        root.mkdir()
        self.git(root, "init", "-q", "-b", "main")
        if commit:
            self.git(root, "commit", "-q", "--allow-empty", "-m", "synthetic base")
        return root

    def switch(self, root, branch):
        self.git(root, "symbolic-ref", "HEAD", "refs/heads/" + branch)

    def cli(self, root, *args, body=None, cache=None, env=None, script="apm.py",
            timeout=90, stdin_save=False):
        cmd = [sys.executable, "-B", "-X", "utf8", str(HERE / script), *map(str, args)]
        if root is not None:
            cmd += ["--project", str(root)]
        if cache is not None:
            cmd += ["--cache-dir", str(cache)]
        if body is not None and not stdin_save:
            cmd += ["--req-json", "-"]
        proc = subprocess.run(cmd, input=(json.dumps(body, ensure_ascii=False).encode("utf-8")
                                          if body is not None else None),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout, env=env or self.env, cwd=str(self.tmp))
        try:
            out = json.loads(proc.stdout.decode("utf-8").splitlines()[-1])
        except Exception as exc:
            self.fail("non-JSON CLI output: %r / %r (%s)" % (proc.stdout[:800], proc.stderr[:800], exc))
        return proc.returncode, out

    def init(self, root):
        code, out = self.cli(root, "init")
        self.assertEqual(code, 0, out)
        return out

    def checkpoint(self, root, *, goal="合成进度", task="T001", **extra):
        code, out = self.cli(root, "checkpoint", body=payload(task=task, goal=goal, **extra))
        self.assertEqual(code, 0, out)
        return out

    def legacy_save(self, root, tag, goal, *, task="T001", kind="git-branch", **extra):
        s = m.scan(root)
        data = payload(task=task, goal=goal, **extra)
        data["base"] = s["base"]
        data["details"] = {"v3_workspace": {"v": 1, "tag": tag, "kind": kind}}
        # Create an old-format fixture. New CLI writers cannot provide a v1 label.
        return m.quick_save(root, data, auto=True, workspace=ap.workspace_context(root,s))

    def memory_files(self, root):
        result = {}
        for path in sorted((root / m.INDEX).rglob("*")):
            if path.is_file() and path.name != "writer.lock" and not path.name.startswith(".awm-"):
                result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        return result

    def batch(self, root, queries, *, cache=None, env=None):
        raw = json.dumps(queries, ensure_ascii=False).encode("utf-8")
        cmd = [sys.executable, "-B", "-X", "utf8", str(HERE / "apm.py"), "read-batch",
               "--project", str(root)]
        if cache is not None:
            cmd += ["--cache-dir", str(cache)]
        proc = subprocess.run(cmd, input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=90, env=env or self.env, cwd=str(self.tmp))
        return proc.returncode, json.loads(proc.stdout.decode("utf-8"))

    def test_p0_same_name_tag_branch_conflict_is_closed_for_every_operation(self):
        repo = self.repo()
        self.git(repo, "tag", "main")
        self.init(repo)
        saved = self.legacy_save(repo, "branch:heads/main", "主线业务甲")
        self.assertTrue(saved["id"])
        self.assertEqual(self.git(repo, "symbolic-ref", "--short", "HEAD"), "heads/main")
        cache = self.tmp / "private"
        code, built = self.cli(repo, "read-index", cache=cache)
        # 3.3.0 requires explicit attribution even if only one possible ref remains.
        self.assertEqual((code,built["status"],built["changed"]),(2,"conflict",False),built)
        self.assertFalse(cache.exists())
        code, old = self.cli(repo, "resume", "--explain", cache=cache)
        self.assertEqual((code,old["status"]),(2,"conflict"))
        self.assertNotIn("主线业务甲", json.dumps(old,ensure_ascii=False))
        self.assertNotIn("current",old["data"])

        self.git(repo, "update-ref", "refs/heads/heads/main", "HEAD")
        for branch in ("main", "heads/main"):
            self.switch(repo, branch)
            before = self.memory_files(repo)
            code, out = self.cli(repo, "resume")
            self.assertEqual((code, out["status"], out["ok"]), (2, "conflict", False), out)
            self.assertNotIn("主线业务甲", json.dumps(out, ensure_ascii=False))
            conflicts = out["data"]["workspace_conflicts"]
            self.assertTrue(conflicts and conflicts[0]["record"] == "H000001")
            self.assertEqual(set(conflicts[0]["candidate_refs"]),
                             {"refs/heads/main", "refs/heads/heads/main"})
            self.assertNotIn("current", out["data"])

            code, out = self.cli(repo, "status")
            self.assertEqual((code, out["status"]), (2, "conflict"))
            self.assertNotIn("主线业务甲", json.dumps(out, ensure_ascii=False))

            code, out = self.cli(repo, "search", "--query", "主线业务甲")
            self.assertEqual((code, out["status"]), (2, "conflict"))
            self.assertNotIn("主线业务甲", json.dumps(out, ensure_ascii=False))
            self.assertNotIn("items", out.get("data", {}))

            outfile = self.tmp / ("should-not-exist-" + branch.replace("/", "-") + ".md")
            code, out = self.cli(repo, "handoff", "--output", outfile)
            self.assertEqual((code, out["status"]), (2, "conflict"))
            self.assertFalse(outfile.exists())
            self.assertNotIn("主线业务甲", json.dumps(out, ensure_ascii=False))

            code, out = self.cli(repo, "verify")
            self.assertEqual((code, out["status"]), (2, "conflict"))
            self.assertIn("workspace_conflicts", out["data"]["project"])
            code, out = self.cli(repo, "doctor")
            self.assertEqual((code, out["status"], out["data"]["healthy"]), (0, "conflict", False))
            self.assertTrue(out["data"]["workspace_conflicts"])

            for op in ("checkpoint", "delta-save"):
                code, out = self.cli(repo, op, body=payload(goal="不应写入"))
                self.assertEqual((code, out["status"], out["changed"]), (2, "conflict", False), out)
            rules_payload = payload(goal="不应写入")
            rules_payload.update(rules_only=True, rules=[{
                "scope": "project", "key": "临时约束", "value": "不要写入",
                "source": "合成测试", "reason": "验证冲突拦截"}])
            code, out = self.cli(repo, "checkpoint", body=rules_payload)
            self.assertEqual((code, out["status"], out["changed"]), (2, "conflict", False), out)
            self.assertEqual(self.memory_files(repo), before)

            queries = [{"op": "resume"}, {"op": "status"},
                       {"op": "search", "query": "主线业务甲"}]
            code, out = self.batch(repo, queries)
            self.assertEqual((code, out["status"], out["ok"]), (2, "conflict", False), out)
            self.assertNotIn("items", out.get("data", {}))
            self.assertNotIn("主线业务甲", json.dumps(out, ensure_ascii=False))

            code, out = self.cli(repo, "read-index", cache=cache)
            self.assertEqual((code,out["status"],out["changed"]),(2,"conflict",False),out)
            self.assertFalse(cache.exists())
            self.assertEqual(self.memory_files(repo), before)
            code, out = self.cli(repo, "resume", cache=cache)
            self.assertEqual((code, out["status"]), (2, "conflict"), out)
            self.assertNotIn("主线业务甲", json.dumps(out, ensure_ascii=False))

        # The source bytes did not change merely because a conflicting branch appeared.
        self.assertEqual(self.memory_files(repo), before)

    def test_p0_tag_add_delete_and_verified_index_reuse(self):
        repo = self.repo()
        self.init(repo)
        self.legacy_save(repo, "branch:main", "无标签保存的进度")
        cache = self.tmp / "private"
        code, built = self.cli(repo, "read-index", cache=cache)
        self.assertEqual(code, 0, built)
        code, out = self.cli(repo, "resume", "--explain", cache=cache)
        self.assertEqual((code, out["performance"]["route"]), (0, "verified-index"), out)
        self.assertEqual(out["data"]["current"]["goal"], "无标签保存的进度")

        self.git(repo, "tag", "main")
        code, out = self.cli(repo, "resume", "--explain", cache=cache)
        self.assertEqual((code, out["status"], out["performance"]["route"]), (0, "loaded", "verified-index"), out)
        self.assertEqual(out["data"]["current"]["goal"], "无标签保存的进度")
        self.assertEqual(out["data"]["workspace"]["tag"], "branch:heads/main")
        code, out = self.cli(repo, "checkpoint", body=payload(goal="标签存在时保存"))
        self.assertEqual(code, 0, out)
        records = m.scan(repo)["records"]
        newest = records[-1]["data"]["details"]["v3_workspace"]
        self.assertEqual(newest, {"v": 2, "tag": "branch:heads/main", "kind": "git-branch",
                                  "ref": "refs/heads/main"})
        code, out = self.cli(repo, "read-index", cache=cache)
        self.assertEqual(code, 0, out)
        code, out = self.cli(repo, "resume", "--explain", cache=cache)
        self.assertEqual((code, out["performance"]["route"]), (0, "verified-index"), out)
        self.assertEqual(out["data"]["current"]["goal"], "标签存在时保存")

        self.git(repo, "tag", "-d", "main")
        code, out = self.cli(repo, "resume", "--explain")
        self.assertEqual((code, out["status"]), (0, "loaded"), out)
        self.assertEqual(out["data"]["current"]["goal"], "标签存在时保存")
        self.assertEqual(out["data"]["workspace"]["tag"], "branch:main")
        code, out = self.cli(repo, "resume", "--explain", cache=cache)
        self.assertEqual((code, out["performance"]["route"]), (0, "verified-index"), out)
        self.assertEqual(out["data"]["current"]["goal"], "标签存在时保存")
        code, out = self.cli(repo, "checkpoint", body=payload(goal="标签删除后保存"))
        self.assertEqual(code, 0, out)
        newest = m.scan(repo)["records"][-1]["data"]["details"]["v3_workspace"]
        self.assertEqual(newest["tag"], "branch:main")
        self.assertEqual(newest["ref"], "refs/heads/main")

    def test_p0_real_heads_branches_are_distinct_with_full_ref_identity(self):
        repo = self.repo()
        self.git(repo, "tag", "main")
        for branch in ("heads/main", "heads/heads/main"):
            self.git(repo, "update-ref", "refs/heads/" + branch, "HEAD")
        goals = {"main": "主线目标甲", "heads/main": "二层目标乙",
                 "heads/heads/main": "三层目标丙"}
        for branch, goal in goals.items():
            self.switch(repo, branch)
            if branch == "main":
                self.init(repo)
            self.checkpoint(repo, goal=goal)
        self.git(repo, "tag", "layer-tag")  # a real existing tag makes shortening exercise its rules
        cache = self.tmp / "private"
        for branch, goal in goals.items():
            self.switch(repo, branch)
            code, out = self.cli(repo, "resume")
            self.assertEqual((code, out["status"], out["data"]["current"]["goal"]), (0, "loaded", goal), out)
            code, out = self.cli(repo, "search", "--query", goal)
            self.assertEqual((code, out["data"]["total"]), (0, 1), out)
            code, out = self.cli(repo, "handoff")
            self.assertEqual(code, 0, out)
            self.assertIn(goal, out["data"]["markdown"])
            code, out = self.cli(repo, "verify")
            self.assertEqual((code, out["status"]), (0, "loaded"), out)
        self.switch(repo, "main")
        code, out = self.cli(repo, "read-index", cache=cache)
        self.assertEqual(code, 0, out)
        code, out = self.cli(repo, "resume", "--explain", cache=cache)
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "主线目标甲"), out)
        self.assertNotEqual(out["performance"]["route"], "verified-index")
        self.switch(repo, "heads/main")
        code, out = self.cli(repo, "resume", "--explain", cache=cache)
        self.assertEqual((code, out["status"], out["data"]["current"]["goal"]),
                         (0, "loaded", "二层目标乙"), out)
        self.assertNotIn("主线目标甲", json.dumps(out, ensure_ascii=False))
        self.assertNotEqual(out["performance"]["route"], "verified-index")

    def test_p0_unborn_detached_slash_and_packed_refs(self):
        repo = self.repo(commit=False)
        self.init(repo)
        self.checkpoint(repo, goal="未提交仓库目标")
        code, out = self.cli(repo, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "未提交仓库目标"), out)
        self.git(repo, "commit", "-q", "--allow-empty", "-m", "first commit")

        self.git(repo, "update-ref", "refs/heads/feature/x", "HEAD")
        self.switch(repo, "feature/x")
        code, out = self.cli(repo, "resume")
        self.assertEqual((code, out["status"]), (2, "missing"), out)
        self.checkpoint(repo, goal="斜杠分支目标")
        code, out = self.cli(repo, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "斜杠分支目标"), out)
        self.switch(repo, "main")
        code, out = self.cli(repo, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "未提交仓库目标"), out)
        code, out = self.cli(repo, "search", "--query", "斜杠分支目标")
        self.assertEqual((code, out["data"]["total"]), (0, 0), out)

        self.git(repo, "checkout", "-q", "--detach", "HEAD")
        code, out = self.cli(repo, "resume")
        self.assertEqual((code, out["status"]), (2, "missing"), out)
        self.checkpoint(repo, goal="分离头指针目标")
        code, out = self.cli(repo, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"], out["data"]["workspace"]["kind"]),
                         (0, "分离头指针目标", "git-detached"), out)
        self.switch(repo, "main")
        code, out = self.cli(repo, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "未提交仓库目标"), out)
        self.git(repo, "checkout", "-q", "--detach", "HEAD")
        code, out = self.cli(repo, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "分离头指针目标"), out)

        self.switch(repo, "main")
        self.git(repo, "tag", "main")
        self.git(repo, "update-ref", "refs/heads/heads/main", "HEAD")
        self.git(repo, "pack-refs", "--all", "--prune")
        code, out = self.cli(repo, "resume", "--explain")
        self.assertEqual((code, out["status"], out["data"]["current"]["goal"]),
                         (0, "loaded", "未提交仓库目标"), out)
        self.assertEqual(out["data"]["workspace"]["tag"],
                         "branch:" + self.git(repo, "symbolic-ref", "--short", "HEAD"))
        self.assertEqual(out["data"]["workspace"]["branch"], "main")

    def test_p0_worktree_and_submodule_are_isolated_workspaces(self):
        main = self.repo("mainrepo")
        self.init(main)
        self.checkpoint(main, goal="主工作树目标")
        wt = self.tmp / "linked-worktree"
        self.git(main, "worktree", "add", "-q", "-b", "wtbranch", str(wt), "HEAD")
        self.addCleanup(lambda: self.git(main, "worktree", "remove", "--force", str(wt), check=False))
        shutil.copytree(main / m.INDEX, wt / m.INDEX)
        self.git(wt, "update-ref", "refs/heads/wtbranch2", "HEAD")
        self.switch(wt, "wtbranch")
        code, out = self.cli(wt, "resume")
        self.assertEqual((code, out["status"]), (2, "missing"), out)
        self.checkpoint(wt, goal="工作树分支目标")
        self.switch(wt, "wtbranch2")
        code, out = self.cli(wt, "resume")
        self.assertEqual((code, out["status"]), (2, "missing"), out)
        self.checkpoint(wt, goal="第二工作树分支目标")
        self.switch(wt, "wtbranch")
        code, out = self.cli(wt, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "工作树分支目标"), out)
        code, out = self.cli(main, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "主工作树目标"), out)

        subsrc = self.repo("subsource")
        self.git(subsrc, "commit", "-q", "--allow-empty", "-m", "sub source commit")
        self.git(main, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(subsrc), "sub")
        self.git(main, "commit", "-q", "-m", "add synthetic submodule")
        sub = main / "sub"
        self.assertTrue((sub / ".git").is_file())
        self.init(sub)
        self.checkpoint(sub, goal="子模块目标")
        code, out = self.cli(sub, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "子模块目标"), out)
        code, out = self.cli(main, "resume")
        self.assertEqual((code, out["data"]["current"]["goal"]), (0, "主工作树目标"), out)
        code, out = self.cli(main, "search", "--query", "子模块目标")
        self.assertEqual((code, out["data"]["total"]), (0, 0), out)

    def test_p0_git_unavailable_is_fail_closed_before_writes_or_cache(self):
        repo = self.repo()
        self.init(repo)
        self.checkpoint(repo, goal="可用时保存的进度")
        emptybin = self.tmp / "empty-bin"
        emptybin.mkdir()
        env = self.env.copy()
        env["PATH"] = str(emptybin)
        before = self.memory_files(repo)
        cache = self.tmp / "must-not-create"
        for args, body in [
            (("resume",), None), (("status",), None), (("search", "--query", "进度"), None),
            (("handoff",), None), (("checkpoint",), payload(goal="不可用时不写")),
            (("delta-save",), payload(goal="不可用时不写")),
            (("read-index",), None), (("verify",), None), (("doctor",), None),
        ]:
            kwargs = {"body": body, "env": env}
            if args[0] == "read-index":
                kwargs["cache"] = cache
            code, out = self.cli(repo, *args, **kwargs)
            if args[0] == "doctor":
                self.assertEqual((code, out["status"], out["data"]["healthy"]), (0, "conflict", False), out)
                self.assertIn("workspace_error", out["data"])
            else:
                self.assertEqual((out["ok"], code), (False, 2), out)
                self.assertNotEqual(out["status"], "loaded")
            self.assertNotIn("可用时保存的进度", json.dumps(out, ensure_ascii=False)[:2000])
        queries = [{"op": "resume"}, {"op": "search", "query": "进度"}]
        code, out = self.batch(repo, queries, cache=cache, env=env)
        self.assertEqual((code, out["ok"]), (2, False), out)
        self.assertNotIn("items", out.get("data", {}))
        self.assertFalse(cache.exists())
        self.assertEqual(self.memory_files(repo), before)

    def test_p0_git_timeout_is_fail_closed(self):
        repo = self.repo()
        self.init(repo)
        self.checkpoint(repo, goal="超时前进度")
        with patch.object(ap, "_git", return_value=None):
            with self.assertRaises(ap.ApmError) as caught:
                ap.read_git(repo)
            self.assertEqual(caught.exception.code, "GIT_UNAVAILABLE")
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b'{"x":1}'))):
                rc = ap.main(["resume", "--project", str(repo)])
            parsed = json.loads(out.getvalue())
            self.assertEqual((rc, parsed["status"]), (2, "recovery_required"))
            self.assertNotIn("超时前进度", json.dumps(parsed, ensure_ascii=False))

    def test_p0_branch_switch_during_save_read_and_index_build_is_detected(self):
        repo = self.repo()
        self.init(repo)
        self.checkpoint(repo, goal="并发前主线")
        self.git(repo, "update-ref", "refs/heads/other", "HEAD")

        original = ap.read_git
        state = {"calls": 0, "switched": False}
        def switching_read(path):
            ctx = original(path)
            state["calls"] += 1
            if state["calls"] == 2 and not state["switched"]:
                state["switched"] = True
                self.switch(repo, "other")
                return original(path)
            return ctx
        body_bytes = json.dumps(payload(goal="不应落盘"), ensure_ascii=False).encode("utf-8")
        before = self.memory_files(repo)
        out = io.StringIO()
        with patch.object(ap, "read_git", side_effect=switching_read), \
             patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(body_bytes))), \
             contextlib.redirect_stdout(out):
            rc = ap.main(["checkpoint", "--project", str(repo), "--req-json", "-"])
        parsed = json.loads(out.getvalue())
        self.assertTrue(state["switched"])
        self.assertEqual((rc, parsed["status"], parsed["changed"]), (2, "conflict", False), parsed)
        self.assertEqual(self.memory_files(repo), before)
        self.switch(repo, "main")

        switched = {"done": False}
        original_summary = ap.operations_summary
        def during_read(*args, **kwargs):
            if not switched["done"]:
                switched["done"] = True
                self.switch(repo, "other")
            return original_summary(*args, **kwargs)
        out = io.StringIO()
        with patch.object(ap, "operations_summary", side_effect=during_read), \
             contextlib.redirect_stdout(out):
            rc = ap.main(["resume", "--project", str(repo)])
        parsed = json.loads(out.getvalue())
        self.assertTrue(switched["done"])
        self.assertEqual((rc, parsed["status"]), (2, "conflict"), parsed)
        self.assertNotIn("并发前主线", json.dumps(parsed, ensure_ascii=False))
        self.switch(repo, "main")

        cache = self.tmp / "race-cache"
        switched["done"] = False
        original_build = fr.build
        def during_build(*args, **kwargs):
            result = original_build(*args, **kwargs)
            if not switched["done"]:
                switched["done"] = True
                self.switch(repo, "other")
            return result
        out = io.StringIO()
        with patch.object(fr, "build", side_effect=during_build), \
             contextlib.redirect_stdout(out):
            rc = ap.main(["read-index", "--project", str(repo), "--cache-dir", str(cache)])
        parsed = json.loads(out.getvalue())
        self.assertTrue(switched["done"])
        self.assertEqual((rc, parsed["status"]), (2, "conflict"), parsed)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = ap.main(["resume", "--project", str(repo), "--cache-dir", str(cache)])
        parsed = json.loads(out.getvalue())
        self.assertEqual((rc, parsed["status"]), (2, "missing"), parsed)
        self.assertNotIn("并发前主线", json.dumps(parsed, ensure_ascii=False))

    def test_p1_required_text_matrix_blocks_nul_at_every_entry(self):
        free_fields = ("title", "goal", "change", "done", "remaining", "checkpoint", "next", "verify")
        constrained = ("task", "request", "status", "base")
        valid = {"task": "T001", "request": "a" * 32, "status": "进行中", "base": "b" * 64,
                 "title": "合成标题", "goal": "合成目标", "change": "推进", "done": "已做",
                 "remaining": "复核", "checkpoint": "行1", "next": "下一步", "verify": "已核验"}
        m.validate(valid)
        normal_values = {
            "task": "T001", "request": "valid_request-1", "status": "已完成", "base": "a" * 64,
            "title": "中文 English 混合", "goal": "第一行\n第二行中文", "change": "Hello 世界",
            "done": "已完成 😀 表情", "remaining": "复核中文 / English",
            "checkpoint": "检查点　全角空格", "next": "下一步\n继续核对", "verify": "已核验 ✅",
        }
        for field, value in normal_values.items():
            p = dict(valid); p[field] = value
            m.validate(p)
        # Every required field rejects NUL at start/middle/end/multiplicity,
        # and rejects the JSON-escaped spelling after strict JSON decoding.
        nul_cases = ["\x00前", "中\x00间", "后\x00", "\x00a\x00b\x00", "\x00"]
        for field in m.KEYS:
            for value in nul_cases:
                p = dict(valid); p[field] = value
                with self.assertRaises(m.Stop, msg=(field, repr(value))):
                    m.validate(p)
            decoded = json.loads('"甲\\u0000乙"')
            p = dict(valid); p[field] = decoded
            with self.assertRaises(m.Stop):
                m.validate(p)
            for value in ("", "   ", "\t\n", 7, None, ["x"], {"x": 1}):
                p = dict(valid); p[field] = value
                with self.assertRaises(m.Stop):
                    m.validate(p)
        long_text = "长文本" * 1500
        for field in free_fields:
            for value in ("中文与English混排", "多行\n中文内容", "表情😀🚀", long_text):
                p = dict(valid); p[field] = value
                m.validate(p)

        root = self.tmp / "nul-paths"
        root.mkdir()
        self.init(root)
        base = m.scan(root)["base"]
        before = self.memory_files(root)
        for i, field in enumerate(m.KEYS):
            data = {"base": base, "task": "T001", "request": "nul-%02d" % i,
                    "title": "合成样本", "goal": "检查边界", "status": "进行中",
                    "change": "推进交接", "done": "第一批完成", "remaining": "复核尾项",
                    "checkpoint": "行7", "next": "核对第二批", "verify": "已核对内部样品",
                    "artifacts": [], "rules": [],
                    "details": {"awm13": {"inputs": {}, "outputs": {}, "level": "标准"}}}
            data[field] = "合成\x00示例"
            code, out = self.cli(root, "save", body=data, script="memory.py", stdin_save=True)
            self.assertEqual(code, 2, (field, out))
            self.assertFalse(out.get("ok", False), field)
            self.assertIn("必填字段", json.dumps(out, ensure_ascii=False), field)
            self.assertEqual(self.memory_files(root), before, field)
        # A valid advanced save still works after all refusals.
        good = {"base": base, "task": "T001", "request": "nul-valid",
                "title": "中文 English 😀", "goal": "第一行\n第二行中文",
                "status": "进行中", "change": "含表情 🚀", "done": "多行\n合法完成",
                "remaining": "复核", "checkpoint": "检查点甲", "next": "核对下一步",
                "verify": "已核验 ✅", "artifacts": [], "rules": [],
                "details": {"awm13": {"inputs": {}, "outputs": {}, "level": "标准"}}}
        code, out = self.cli(root, "save", body=good, script="memory.py", stdin_save=True)
        self.assertEqual(code, 0, out)
        code, out = self.cli(root, "resume")
        self.assertEqual((code, out["status"], out["data"]["current"]["goal"]),
                         (0, "loaded", "第一行\n第二行中文"), out)

    def test_p1_legacy_nul_record_has_readonly_diagnostic_export_and_recovery(self):
        root = self.tmp / "bad-legacy"
        root.mkdir()
        self.init(root)
        state = m.scan(root)
        bad = {"base": state["base"], "task": "T001", "request": "legacy-nul",
               "title": "旧异常样本", "goal": "保留原始样本", "status": "进行中",
               "change": "旧版异常写入", "done": "第一批\x00完成", "remaining": "复核尾项",
               "checkpoint": "行7", "next": "核对第二批", "verify": "已核对内部样品",
               "artifacts": [], "rules": [],
               "details": {"awm13": {"inputs": {}, "outputs": {}, "level": "标准"}}}
        real_validate = m.validate
        def legacy_validate(value, legacy_mask=False, **kw):
            trial = copy.deepcopy(value)
            def clean(x):
                if isinstance(x, str):
                    return x.replace("\x00", "X")
                if isinstance(x, list):
                    return [clean(v) for v in x]
                if isinstance(x, dict):
                    return {k: clean(v) for k, v in x.items()}
                return x
            return real_validate(clean(trial), legacy_mask=legacy_mask, **kw)
        # Simulate a record written by an older release: bypass both write-time
        # validators (the new NUL write guard lives in workflow.validate_new).
        with patch.object(m, "validate", legacy_validate), \
             patch.object(wf, "validate_new", lambda *a, **k: None):
            result = m.save(root, bad)
        self.assertTrue(result["id"])
        before = self.memory_files(root)
        code, out = self.cli(root, "resume")
        self.assertEqual((code, out["status"]), (2, "recovery_required"), out)

        raw_backup = self.tmp / "raw-backup"
        code, out = self.cli(root, "backup", "--destination", raw_backup, "--allow-issues")
        self.assertEqual(code, 2, out)
        self.assertTrue(out["changed"])
        self.assertEqual(out["status"], "incomplete")
        code, out = self.cli(None, "verify", "--backup", raw_backup)
        self.assertEqual(code, 0, out)

        code, out = self.cli(root, "inspect-legacy")
        self.assertEqual((code, out["status"]), (2, "recovery_required"), out)
        anomaly = out["data"]["anomalies"][0]
        self.assertEqual(anomaly["record"], "H000001")
        self.assertEqual(anomaly["nul_fields"], [{"field": "data.done", "count": 1}])
        self.assertNotIn("第一批", json.dumps(out, ensure_ascii=False))
        self.assertEqual(self.memory_files(root), before)

        fixed = self.tmp / "recovered-copy"
        code, out = self.cli(root, "recover-legacy", "--dry-run")
        self.assertEqual((code, out["status"], out["changed"]), (0, "recovery_required", False), out)
        self.assertTrue(out["data"]["plan"]["would_recover"])
        code, out = self.cli(root, "recover-legacy", "--destination", fixed, "--apply")
        self.assertEqual((code, out["status"], out["changed"]), (0, "loaded", True), out)
        self.assertEqual(self.memory_files(root), before)
        self.assertTrue((fixed / m.SYS / "project.json").is_file())
        code, out = self.cli(fixed, "resume")
        self.assertEqual((code, out["status"], out["data"]["current"]["goal"]),
                         (0, "loaded", "保留原始样本"), out)
        parsed = m.scan(fixed)
        self.assertNotIn("\x00", parsed["records"][0]["data"]["done"])
        self.assertIn("␀", parsed["records"][0]["data"]["done"])
        # The recovered copy accepts a new strict save on top of its re-signed chain.
        code, out = self.cli(fixed, "checkpoint", body=payload(goal="恢复后继续"))
        self.assertEqual(code, 0, out)
        code, out = self.cli(fixed, "verify")
        self.assertEqual((code, out["status"]), (0, "loaded"), out)

    def test_p2_fast_parser_differential_and_safe_fallbacks(self):
        fast = ap._fast_parse
        for argv in (["search", "--query", "-h", "--project", "x"],
                     ["search", "--query", "--help", "--project", "x"],
                     ["resume", "--project", "x", "--unknown"],
                     ["search", "--query"],
                     ["resume", "--project=x"], ["resume", "--help"],
                     ["unknown", "--project", "x"]):
            self.assertIsNone(fast(argv), argv)
        negative = ["search", "--project", "x", "--start", "-1", "--query", "词"]
        for key, value in vars(ap.build_parser().parse_args(negative)).items():
            self.assertEqual(getattr(fast(negative), key), value)
        # Fast path remains active for the ordinary, unambiguous shape.
        ns = fast(["search", "--query", "多关键词 中文", "--project", "带 空格 的路径",
                   "--task", "T001", "--start", "2", "--limit", "5", "--all-branches"])
        self.assertIsNotNone(ns)
        parsed = ap.build_parser().parse_args(["search", "--query", "多关键词 中文", "--project",
                                               "带 空格 的路径", "--task", "T001", "--start", "2",
                                               "--limit", "5", "--all-branches"])
        for key, value in vars(parsed).items():
            self.assertEqual(getattr(ns, key), value)
        ns = fast(["search", "--query", "-", "--project", "x"])
        self.assertIsNotNone(ns)
        self.assertEqual(ns.query, "-")
        ns = fast(["search", "--query", "first", "--query", "second", "--project", "x"])
        parsed = ap.build_parser().parse_args(["search", "--query", "first", "--query", "second",
                                               "--project", "x"])
        for key, value in vars(parsed).items():
            self.assertEqual(getattr(ns, key), value)

        root = self.tmp / "CLI 空格 中文 😀"
        root.mkdir()
        self.init(root)
        self.checkpoint(root, goal="参数兼容目标")
        for args, expected in [
            (("search", "--query", "-h"), (2, "invalid")),
            (("search", "--query", "--unknown-option"), (2, "invalid")),
            (("search", "--query", "词", "--start", "-1"), (2, "invalid")),
            (("search", "--query", "词", "--unknown"), (2, "invalid")),
            (("search", "--query"), (2, "invalid")),
            (("search", "--query=-h"), (0, "missing")),
            (("search", "--query", "参数兼容目标", "--start", "1"), (0, "loaded")),
            (("search", "--query", "参数", "--start", "1", "--limit", "2"), (0, "loaded")),
        ]:
            code, out = self.cli(root, *args)
            self.assertEqual((code, out["status"]), expected, (args, out))
        # A lone dash remains a literal query, not help/option handling.
        code, out = self.cli(root, "search", "--query", "-")
        self.assertEqual((code, out["status"]), (0, "missing"), out)
        # --req-json - remains the fast stdin path.
        out = self.checkpoint(root, goal="标准输入仍然可用")
        self.assertTrue(out["changed"])

    def test_p1_popcount_fallback_is_equivalent(self):
        for value in (0, 1, 2, 3, 7, 255, (1 << 4096) + 12345):
            self.assertEqual(fr.popcount(value), bin(value).count("1"))
        with patch.object(fr, "popcount", new=lambda value: bin(value).count("1")):
            self.assertEqual(fr.popcount((1 << 500) + 7), 4)


class Repair340Tests(unittest.TestCase):
    """3.4.0 regressions: interrupted init, compact sidecars, handoff output guard."""

    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="apm-repair340-")
        self.addCleanup(self._temp.cleanup)
        self.tmp = Path(self._temp.name).resolve()
        self.env = os.environ.copy()
        for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE"):
            self.env.pop(key, None)
        self.env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})

    def cli(self, root, *args, body=None, script="apm.py"):
        cmd = [sys.executable, "-B", "-X", "utf8", str(HERE / script), *map(str, args)]
        if root is not None:
            cmd += ["--project", str(root)]
        if body is not None:
            cmd += ["--req-json", "-"]
        proc = subprocess.run(cmd, input=(json.dumps(body, ensure_ascii=False).encode("utf-8")
                                          if body is not None else None),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90,
                              env=self.env, cwd=str(self.tmp))
        out = json.loads(proc.stdout.decode("utf-8").splitlines()[-1])
        return proc.returncode, out

    def test_init_recovers_interrupted_initialization_with_initializing_json(self):
        root = self.tmp / "interrupted"
        root.mkdir()
        # Simulate a crash between commit.json and project.json writes (same
        # process, because the failure is injected by patching the engine).
        def run_inproc(*args):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = ap.main([str(x) for x in args] + ["--project", str(root)])
            return rc, json.loads(buf.getvalue())
        with patch.object(m.archive, "initialize", side_effect=RuntimeError("crash")):
            rc, out = run_inproc("init")
        self.assertEqual(rc, 2, out)
        self.assertTrue(m.exists(m.safe(root, m.archive.INIT)))
        self.assertFalse(m.exists(m.safe(root, m.META)))
        # dry-run only previews
        rc, out = self.cli(root, "init", "--dry-run")
        self.assertEqual((rc, out["data"].get("would_finish_initialization")), (0, True), out)
        self.assertFalse(m.exists(m.safe(root, m.META)))
        # Non-init operation in initializing.json is refused even on --dry-run.
        init_file = m.safe(root, m.archive.INIT)
        orig_init = init_file.read_bytes()
        init_file.write_bytes(m.encode({"operation": "protect", "project": "a" * 32}))
        rc, bad = self.cli(root, "init", "--dry-run")
        self.assertEqual((rc, bad["ok"]), (2, False), bad)
        init_file.write_bytes(orig_init)
        # retry completes initialization and writes identity + protocol copy
        rc, out = self.cli(root, "init")
        self.assertEqual((rc, out["ok"], out["changed"]), (0, True, True), out)
        self.assertTrue(m.exists(m.safe(root, m.META)))
        self.assertTrue(m.exists(m.safe(root, ap.IDENTITY_REL)))
        self.assertFalse(m.exists(m.safe(root, m.archive.INIT)))
        state = m.scan(root)
        self.assertEqual(len(state["records"]), 0)
        # NUL in dict key names is also caught by _nul_fields.
        self.assertTrue(m._nul_fields({"details": {"bad\x00key": "v"}}))

    def test_compact_apply_preserves_identity_and_confirmed_branches(self):
        root = self.tmp / "compact-src"
        root.mkdir()
        rc, out = self.cli(root, "init")
        self.assertEqual(rc, 0, out)
        state = m.scan(root)
        body = payload(base=state["base"])
        rc, out = self.cli(root, "checkpoint", body=body)
        self.assertEqual(rc, 0, out)
        # Seed a confirmed branch binding file to verify it travels.
        m.make(root, ap.BRANCH_MAP)
        fake_hash = "a" * 64
        m.create(root, ap.BRANCH_MAP + "/" + fake_hash + ".json",
                 m.encode({"record": "H000001", "hash": fake_hash, "ref": "refs/heads/main"}))
        dest = self.tmp / "compact-dest"
        rc, out = self.cli(root, "compact", "--apply", "--destination", str(dest))
        self.assertEqual((rc, out["ok"]), (0, True), out)
        self.assertTrue((dest / ap.IDENTITY_REL).exists())
        self.assertTrue((dest / ap.BRANCH_MAP / (fake_hash + ".json")).exists())
        ident = m.load((dest / ap.IDENTITY_REL).read_bytes())
        self.assertEqual(ident["root_id"], ap.sha(ap.normalize_key(str(dest)).encode("utf-8")))
        rc, verify = self.cli(dest, "verify")
        self.assertEqual((rc, verify["status"]), (0, "loaded"), verify)

    def test_compact_apply_in_real_git_repo_with_confirmed_branches(self):
        if not shutil.which("git"):
            self.skipTest("git is required")
        repo = self.tmp / "git-compact-src"
        repo.mkdir()
        git_env = dict(self.env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=str(self.tmp))
        def run_git(*args):
            p = subprocess.run(["git", "-C", str(repo), *args], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, env=git_env, timeout=30)
            self.assertEqual(p.returncode, 0, p.stderr)
        run_git("init", "-b", "main")
        run_git("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
                "commit", "--allow-empty", "-m", "initial")
        rc, out = self.cli(repo, "init")
        self.assertEqual((rc, out["ok"]), (0, True), out)
        rc, st = self.cli(repo, "start")
        self.assertEqual((rc, st["ok"]), (0, True), st)
        rc, saved = self.cli(repo, "checkpoint", body=payload(base=st["data"]["save"]["base"]))
        self.assertEqual((rc, saved["ok"]), (0, True), saved)
        m.make(repo, ap.BRANCH_MAP)
        binding_hash = "b" * 64
        binding_raw = m.encode({"record": "H000001", "hash": binding_hash, "ref": "refs/heads/main"})
        m.create(repo, ap.BRANCH_MAP + "/" + binding_hash + ".json", binding_raw)
        dest = self.tmp / "git-compact-dest"
        rc, out = self.cli(repo, "compact", "--apply", "--destination", str(dest))
        self.assertEqual((rc, out["ok"], out["changed"]), (0, True, True), out)
        self.assertTrue(out["data"].get("compacted_from_git"), out)
        self.assertIn("Git", out["next_action"])
        self.assertTrue((dest / ap.IDENTITY_REL).exists())
        self.assertEqual((dest / ap.BRANCH_MAP / (binding_hash + ".json")).read_bytes(), binding_raw)
        # Red line intact: workspace_context(dest) outside Git still raises WORKSPACE_UNAVAILABLE.
        with self.assertRaises(ap.ApmError) as ctx:
            ap.workspace_context(dest)
        self.assertEqual(ctx.exception.code, "WORKSPACE_UNAVAILABLE")

    def test_backup_entries_handles_windows_long_path(self):
        # Deep nested path (>250 chars on Windows) exercises \\?\ extended paths in os.walk.
        deep = self.tmp
        top_long = None
        for i in range(6):
            deep = deep / ("long_segment_%d_" % i + "a" * 35)
            if top_long is None:
                top_long = deep
        self.addCleanup(lambda: shutil.rmtree(m.native(top_long, force=True), ignore_errors=True))
        m.native(deep, force=True).mkdir(parents=True, exist_ok=True)
        rc, out = self.cli(deep, "init")
        self.assertEqual((rc, out["ok"]), (0, True), out)
        rc, st = self.cli(deep, "start")
        self.assertEqual((rc, st["ok"]), (0, True), st)
        rc, saved = self.cli(deep, "checkpoint", body=payload(base=st["data"]["save"]["base"]))
        self.assertEqual((rc, saved["ok"]), (0, True), saved)
        entries = ap.backup_entries(deep)
        self.assertIn(m.META, entries)
        dest = self.tmp / "long-backup"
        rc, bak = self.cli(deep, "backup", "--destination", str(dest))
        self.assertEqual((rc, bak["ok"]), (0, True), bak)

    def test_handoff_output_refuses_index_subdirectory_and_marks_status(self):
        root = self.tmp / "handoff-src"
        root.mkdir()
        self.cli(root, "init")
        state = m.scan(root)
        body = dict(payload(base=state["base"]), next="等用户指示：确认方向")
        rc, out = self.cli(root, "checkpoint", body=body)
        self.assertEqual(rc, 0, out)
        inside = root / m.INDEX / "交接.md"
        rc, out = self.cli(root, "handoff", "--output", str(inside))
        self.assertEqual((rc, out["status"], out["error"]["code"]), (2, "invalid", "OUTPUT_INSIDE_INDEX"))
        self.assertFalse(inside.exists())
        outside = self.tmp / "handoff.md"
        rc, out = self.cli(root, "handoff", "--output", str(outside))
        self.assertEqual((rc, out["ok"], out["changed"]), (0, True, True), out)
        text = outside.read_text(encoding="utf-8")
        self.assertIn("任务状态：进行中", text)
        self.assertIn("等待用户指示：是", text)
        self.assertIn("工作区", text)
        self.assertIn("记录写明下一步在等用户指示", text)
        # Non-active task: next becomes a status-restricted clue, not an executable step.
        state2 = m.scan(root)
        body2 = dict(payload(base=state2["base"], task="T002", status="已完成"), change="收尾完成",
                     done="全部完成并核验", remaining="无剩余", checkpoint="已完成", next="历史下一步",
                     verify="已核验十项")
        rc, out = self.cli(root, "checkpoint", body=body2)
        self.assertEqual(rc, 0, out)
        rc, out = self.cli(root, "handoff", "--task", "T002")
        self.assertEqual(rc, 0, out)
        md2 = out["data"]["markdown"]
        self.assertIn("任务状态：已完成（非活跃", md2)
        self.assertIn("历史 next 仅作线索", md2)

    def test_private_windows_mocked_owner_aliases_and_np_rejection(self):
        if os.name != "nt":
            self.skipTest("Windows ACL semantics")
        import private_windows as win
        # Sanity: real private directory/file still accepted after the rewrite.
        d = self.tmp / "acl-dir"
        win.mkdir(str(d))
        self.assertTrue(win.private(str(d), True))
        f = d / "key.bin"
        f.write_bytes(b"x" * 32)
        self.assertTrue(win.private(str(f), False))

        def fake_desc(text):
            return lambda path: text

        # Explicit mock for a regular non-admin user SID so the test passes even
        # when executed under built-in Administrator (LA) or SYSTEM (SY).
        user_sid = "S-1-5-21-1111111111-2222222222-3333333333-1001"
        user_bytes = win._sid_bytes(user_sid)
        self.assertIsNotNone(user_bytes)
        with patch.object(win, "_user_bytes", lambda: user_bytes), \
             patch.object(win, "user", lambda: user_sid):
            # O:LA and O:SY owned by another SID -> refused for ordinary user.
            with patch.object(win, "descriptor", fake_desc("O:LA" + "D:P(A;OICI;FA;;;" + user_sid + ")")):
                self.assertFalse(win.private("x", True))
            with patch.object(win, "descriptor", fake_desc("O:SY" + "D:P(A;OICI;FA;;;" + user_sid + ")")):
                self.assertFalse(win.private("x", True))
            # O:BA files accepted only when token owner really is BA (elevated).
            file_acl = "D:(A;;FA;;;" + user_sid + ")(A;;FA;;;BA)"
            with patch.object(win, "token_owner", lambda: "S-1-5-32-544"), \
                 patch.object(win, "descriptor", fake_desc("O:BA" + file_acl)):
                self.assertTrue(win.private("f", False))
                self.assertFalse(win.private("d", True))
            # Non-elevated: O:BA is refused.
            with patch.object(win, "token_owner", lambda: user_sid), \
                 patch.object(win, "descriptor", fake_desc("O:BA" + file_acl)):
                self.assertFalse(win.private("f", False))
            # NP flag on current user's ACE blocks child inheritance -> rejected.
            with patch.object(win, "descriptor", fake_desc("O:" + user_sid + "D:P(A;OICINP;FA;;;" + user_sid + ")")):
                self.assertFalse(win.private("d", True))
            # Only OW (Owner Rights) is not an explicit grant to the current user.
            with patch.object(win, "descriptor", fake_desc("O:" + user_sid + "D:P(A;OICI;FA;;;OW)")):
                self.assertFalse(win.private("d", True))
            # Explicit user ACE + OW -> accepted.
            with patch.object(win, "descriptor", fake_desc("O:" + user_sid + "D:P(A;OICI;FA;;;" + user_sid + ")(A;OICI;FA;;;OW)")):
                self.assertTrue(win.private("d", True))
            # Non-full-control ACE for current user is rejected; unauthorized trustee (WD) rejected.
            with patch.object(win, "descriptor", fake_desc("O:" + user_sid + "D:P(A;OICI;FR;;;" + user_sid + ")")):
                self.assertFalse(win.private("d", True))
            with patch.object(win, "descriptor", fake_desc("O:" + user_sid + "D:P(A;OICI;FA;;;" + user_sid + ")(A;OICI;FR;;;WD)")):
                self.assertFalse(win.private("d", True))
            # Read-only SY / NP BA ACEs and hex GENERIC_ALL (0x10000000) for current user are accepted.
            with patch.object(win, "descriptor", fake_desc(
                    "O:" + user_sid + "D:P(A;OICI;0x10000000;;;" + user_sid + ")(A;OICI;FR;;;SY)(A;OICINP;FR;;;BA)")):
                self.assertTrue(win.private("d", True))
        # Positive tests when the process itself runs as LA (builtin Admin) or SY (SYSTEM).
        la_bytes = win._sid_bytes("LA")
        if la_bytes:
            with patch.object(win, "_user_bytes", lambda: la_bytes), \
                 patch.object(win, "user", lambda: "LA"), \
                 patch.object(win, "token_owner", lambda: "S-1-5-32-544"), \
                 patch.object(win, "descriptor", fake_desc("O:LAD:P(A;OICI;FA;;;LA)")):
                self.assertTrue(win.private("la-dir", True))
        sy_bytes = win._sid_bytes("SY")
        self.assertIsNotNone(sy_bytes)
        with patch.object(win, "_user_bytes", lambda: sy_bytes), \
             patch.object(win, "user", lambda: "S-1-5-18"), \
             patch.object(win, "token_owner", lambda: "S-1-5-18"), \
             patch.object(win, "descriptor", fake_desc("O:SYD:P(A;OICI;FA;;;SY)")):
            self.assertTrue(win.private("sy-dir", True))
        # descriptor() refuses reparse points before querying.
        link = self.tmp / "acl-link"
        try:
            os.symlink(str(d), str(link), target_is_directory=True)
        except (OSError, NotImplementedError):
            link = None
        if link is not None:
            with self.assertRaises(OSError):
                win.descriptor(str(link))

if __name__ == "__main__":
    unittest.main(verbosity=2)
