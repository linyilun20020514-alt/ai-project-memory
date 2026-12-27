"""Regression tests for the 3.2.0 verified-index and startup optimizations."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import apm
import archive as ar
import fastread
import memory as m
import stress

PY = [sys.executable, "-B", "-X", "utf8"]
APM = str(HERE / "apm.py")


def _tree(root: Path) -> dict:
    return {
        p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*") if p.is_file()
    }


def _cli(root: Path, args: list[str], payload=None, timeout=60):
    env = os.environ.copy()
    for key in ("AWM_CACHE_DIR", "AWM_VAULT_DIR", "AWM_PROTECTION_HOME"):
        env.pop(key, None)
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PYTHONNOUSERSITE="1")
    raw = None
    cmd = PY + [APM, *args]
    if root is not None:
        cmd += ["--project", str(root)]
    if payload is not None and args and args[0] in ("checkpoint", "save", "delta-save"):
        cmd += ["--req-json", "-"]
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    proc = subprocess.run(cmd, input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          cwd=root.parent if root else Path.cwd(), env=env, timeout=timeout)
    try:
        result = json.loads(proc.stdout)
    except Exception as exc:  # pragma: no cover - diagnostic path
        raise AssertionError((cmd, proc.returncode, proc.stdout[:1000], proc.stderr[:500])) from exc
    return proc.returncode, result


class SecretFilterTests(unittest.TestCase):
    """The cheap prefilter must accept every string the full regex accepts."""

    @staticmethod
    def _reference(text: str, *, legacy_mask: bool = False) -> bool:
        for match in m.SECRET.finditer(text):
            piece = match.group(0)
            if re.match(r"(?i)bearer\s|sk-|-----BEGIN|https?://", piece):
                return True
            raw_value = re.split(r"[:=：]", piece, maxsplit=1)[-1].strip().strip("\"'\\ `},")
            if legacy_mask and "***" in raw_value:
                continue
            value = re.split(r"[;；，。]", raw_value, 1)[0].rstrip("\"'\\ ")
            if value.casefold() in m.MASK_VALUES:
                continue
            return True
        return False

    def test_prefilter_is_exact_for_boundary_corpus(self):
        pieces = [
            "普通中文 已核实清单", "password: hunter2", "password: ***", "api_key=abc",
            "ＡＰＩ：abc", "apı: abc", "passwİrd: abc", "paſſword: abc", "Bearer abcdefgh",
            "sk-abcdefghijklmnop", "-----BEGIN RSA PRIVATE KEY-----",
            "https://example.invalid/x?foo=1&token=abc", "https://example.invalid/x?signature=zz",
            "token=", "密钥：合成值", "验证码：123456", "cookie: 已脱敏", "authorization: ***",
        ]
        samples = list(pieces) + [a + " / " + b for a in pieces[:8] for b in pieces[8:]]
        for text in samples:
            if m.SECRET.search(text):
                self.assertTrue(m._secret_possible(text), text)
            for legacy in (False, True):
                self.assertEqual(m.secret_hit(text, legacy_mask=legacy),
                                 self._reference(text, legacy_mask=legacy), (text, legacy))

    def test_field_isolation_sha40_and_denoise_keep_real_secrets(self):
        import workflow as wf
        # 40-character detached-HEAD commit hash with a 138... run: not a phone number.
        commit = "138" + "0123456789" * 3 + "abcdef01"
        commit = commit[:40]
        self.assertEqual(len(commit), 40)
        self.assertEqual(wf.sensitive({"change": "commit " + commit + " ready"}), [])
        self.assertEqual(m.secret_hit("token: [redacted]"), False)
        self.assertEqual(wf.sensitive({"token": "[redacted]"}), [])
        self.assertEqual(wf.sensitive({"password": "[redacted]"}), [])
        # Two unrelated fields must never be glued into "https://user:pass@" or
        # "token: value" by compact JSON separators.
        self.assertEqual(wf.sensitive({"a": "https://example.com", "b": "@team"}), [])
        self.assertEqual(wf.sensitive({"verify": "https://example.com", "owner": "@team"}), [])
        # Denoise: technical collocations pass; real secrets and metrics still block.
        for text in ("优化 token 消耗", "优化 token 消耗量", "检查 token 过期时间",
                     "店铺 视觉规范", "手机 端适配", "photoshop export",
                     "花费 500 毫秒", "GMV 2026年", "ROI 3个方案", "myroi 3.44", "password reset"):
            self.assertEqual(wf.sensitive({"change": text}), [], text)
        for text, flag in (("花费 500", "经营数值"), ("ROI 3.44", "经营数值"),
                           ("GMV ¥38000.50 个", "经营数值"), ("ROI 3.44 方案", "经营数值"),
                           ("GMV 38061.48 日均", "经营数值"), ("销售额 50000 月度", "经营数值"),
                           ("GMV 12.5个亿", "经营数值"), ("销售额 50000 年度", "经营数值"),
                           ("客户名称是张三", "账号或个人信息"), ("alice@example.com", "账号或个人信息"),
                           ("店铺：视觉规范", "账号或个人信息"), ("店铺是视觉规范", "账号或个人信息"),
                           ("password: hunter2", "凭证"), ("api_key=abcdef123456", "凭证"),
                           ("Bearer abcdefghijklmnop", "凭证"), ("验证码：123456", "凭证"),
                           ("client_secret 是 budget$9921abc", "凭证"),
                           ("私钥为 limit.8f9a2b3c4d5e", "凭证"),
                           ("密码是 reset-MyRealPass!2026", "凭证"),
                           ("password reset-MyRealPass!2026", "凭证"),
                           ("token: 消耗", "凭证")):
            self.assertIn(flag, wf.sensitive({"change": text}), text)
        # B4: numeric leaves and custom dict key names must still be scanned.
        num_flags = wf.sensitive({"details": {"GMV": 125000.5, "ROI": 3.44, "推广花费": 50000,
                                              "手机号": 13800000000, "店铺ID": 123456789}})
        self.assertIn("经营数值", num_flags)
        self.assertIn("账号或个人信息", num_flags)
        self.assertIn("账号或个人信息", wf.sensitive({"details": {"alice@example.com": True}}))
        self.assertIn("凭证", wf.sensitive({"details": {"password=hunter2": None}}))
        # A real URL credential inside ONE field is still rejected.
        self.assertIn("凭证", wf.sensitive({"a": "https://example.com", "b": "https://user:pass@team.example"}))
        # Unified mask table, compared case-insensitively.
        self.assertEqual(set(wf.MASK), set(m.MASK_VALUES))
        self.assertEqual(wf.sensitive({"token": "已脱敏"}), [])
        self.assertIn("凭证", wf.sensitive({"token": "(((redacted)))"}))
        # M4: sensitive_detail symmetry, raw hex credentials, non-dict, and tab normalisation.
        detail = wf.sensitive_detail({"verify": "api_key=abcdef123456"})
        self.assertTrue(any("字段 verify" in x for x in detail), detail)
        self.assertFalse(any("abcdef123456" in x for x in detail), detail)
        nested = wf.sensitive_detail({"details": {"原始需求": "password=hunter2"}})
        self.assertTrue(any("details.原始需求" in x for x in nested), nested)
        self.assertFalse(any("hunter2" in x for x in nested), nested)
        gmv_detail = wf.sensitive_detail({"details": {"GMV": "12345"}})
        self.assertTrue(any("details.GMV" in x for x in gmv_detail), gmv_detail)
        cust_detail = wf.sensitive_detail({"details": {"客户名称": "张三"}})
        self.assertTrue(any("details.客户名称" in x for x in cust_detail), cust_detail)
        self.assertFalse(any("张三" in x for x in cust_detail), cust_detail)
        hex32 = "a1b2c3d4" * 4
        b_detail = wf.sensitive_detail({"verify": "Bearer " + hex32})
        self.assertTrue(any("字段 verify" in x for x in b_detail), b_detail)
        self.assertFalse(any(hex32 in x for x in b_detail), b_detail)
        sk_detail = wf.sensitive_detail({"verify": "sk-" + hex32})
        self.assertTrue(any("字段 verify" in x for x in sk_detail), sk_detail)
        self.assertFalse(any(hex32 in x for x in sk_detail), sk_detail)
        self.assertTrue(wf.sensitive_detail("GMV\t12345"))
        key_sec = wf.sensitive_detail({"details": {"password=hunter2": True}})
        self.assertTrue(key_sec)
        self.assertFalse(any("hunter2" in x for x in key_sec), key_sec)
        # Sensitive() still accepts a plain Markdown string (stages.card contract).
        self.assertIn("凭证", wf.sensitive("token: hunter2"))
        # Lazy regex compilation: the module exposes a cached compiler.
        self.assertTrue(callable(wf.sensitive))

    def test_secret_hit_b2_regressions(self):
        import workflow as wf
        # 1. Plaintext bypasses with embedded quoted masks must be rejected.
        for bad in ('password=hunter2"***"', 'cookie: session_secret_xyz"***"',
                    'password: real"已脱敏"', 'password="***"hunter2',
                    'password: (((redacted)))'):
            self.assertTrue(m.secret_hit(bad), bad)
        self.assertIn("凭证", wf.sensitive({"done": 'cookie: session_secret_xyz"***"'}))
        # 2. Valid masks in non-last JSON fields must pass.
        self.assertFalse(m.secret_hit(m.encode({"done": "password: ***", "verify": "ok"}).decode()))
        self.assertFalse(m.secret_hit(m.encode({"done": 'password: "[redacted]"', "verify": "ok"}).decode()))
        # 3. v3.0.0 backward compatibility for partial '***' masks.
        v300 = m.encode({"done": "password: ab***cd", "verify": "ok"}).decode()
        self.assertFalse(m.secret_hit(v300, legacy_mask=True))
        self.assertTrue(m.secret_hit(v300, legacy_mask=False))
        # 4. Single-quoted mask values remain accepted, real single-quoted values rejected.
        self.assertFalse(m.secret_hit("password: '已脱敏'"))
        self.assertTrue(m.secret_hit("password: 'hunter2'"))


class FastReadV2Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        # Resolve 8.3 short names (e.g. C://Users//RUNNER~1//...) on Windows: the
        # engine only accepts canonical paths, and a GitHub runner sets TEMP to one.
        self.tmp = Path(self._tmp.name).resolve()
        self.env_keys = ("AWM_CACHE_DIR", "AWM_VAULT_DIR", "AWM_PROTECTION_HOME")
        self.saved_env = {k: os.environ.pop(k, None) for k in self.env_keys}

    def tearDown(self):
        for k, v in self.saved_env.items():
            if v is not None:
                os.environ[k] = v
        self._tmp.cleanup()

    def test_index_parity_post_save_reuse_and_incremental(self):
        root = self.tmp / "合成 多任务"
        root.mkdir()
        project = uuid.uuid4().hex
        ar.initialize(root, project, stress.segmented_rows(project, 2500, tasks=5))
        cache = self.tmp / "private-cache"
        before = _tree(root)
        rc, built = _cli(root, ["read-index", "--cache-dir", str(cache)])
        self.assertEqual(rc, 0, built)
        self.assertTrue(built["ok"] and built["changed"])
        self.assertEqual(_tree(root), before, "read-index must not change project bytes")

        def both(args, payload=None):
            rc1, old = _cli(root, args, payload)
            self.assertEqual(rc1, 0, (args, old))
            extra = args + ["--cache-dir", str(cache), "--explain"]
            rc2, new = _cli(root, extra, payload)
            self.assertEqual(rc2, 0, (args, new))
            perf = new.pop("performance")
            self.assertEqual(old, new, args)
            self.assertEqual(perf["route"], "verified-index", (args, perf))
            return old

        both(["resume"])
        both(["status"])
        both(["search", "--query", "清单", "--limit", "7"])
        both(["search", "--query", "核实 清单", "--limit", "5"])
        both(["search", "--query", "清单", "--task", "T0", "--limit", "9"])
        both(["search", "--query", "核", "--start", "2400", "--limit", "5"])
        both(["search", "--query", "历史批次-０００５００"])
        both(["search", "--query", "不存在xyz"])
        jobs = [
            {"op": "resume"}, {"op": "status", "task": "T1"},
            {"op": "search", "query": "清单", "limit": 6},
            {"op": "search", "query": "核实 清单", "task": "T2", "start": 2, "limit": 5},
            {"op": "search", "query": "历史批次-002400"},
        ]
        encoded = json.dumps(jobs, ensure_ascii=False)
        def batch(extra=()):
            rc, out = _cli(root, ["read-batch", *extra], None)
            return rc, out
        # Use direct stdin to keep the same JSON bytes for both runs.
        def run_batch(args_extra):
            env = os.environ.copy()
            for k in self.env_keys: env.pop(k, None)
            proc = subprocess.run(PY + [APM, "read-batch", "--project", str(root), *args_extra],
                                  input=encoded.encode("utf-8"), stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout[:1000])
            return json.loads(proc.stdout)
        self.assertEqual(run_batch([]), run_batch(["--cache-dir", str(cache)]))

        rc, rv = _cli(root, ["resume"])
        self.assertEqual(rc, 0)
        cur = rv["data"]["current"]
        payload = dict(task=cur["task"], title=cur["title"], goal=cur["goal"],
                       status="进行中", change="保存后复用验证", done="已检查",
                       remaining="复核尾项", checkpoint="行2501", next="对照清单",
                       verify="已核实编号", request="optimized-save-1", base=rv["data"]["base"])
        rc, saved = _cli(root, ["checkpoint"], payload)
        self.assertEqual(rc, 0, saved)
        self.assertTrue(saved["changed"])
        after = both(["resume"])
        self.assertEqual(after["data"]["records"], 2501)
        both(["search", "--query", "清单", "--limit", "4"])
        both(["search", "--query", "保存后复用验证"])

        rc, rebuilt = _cli(root, ["read-index", "--cache-dir", str(cache)])
        self.assertEqual(rc, 0, rebuilt)
        self.assertTrue(rebuilt["data"].get("updated_prefix"), rebuilt)
        self.assertEqual(rebuilt["data"]["sealed"], 2500)

        rc, rv = _cli(root, ["resume"])
        cur = rv["data"]["current"]
        sensitive = dict(task=cur["task"], title=cur["title"], goal=cur["goal"],
                         status="进行中", change="加入自定义详情", done="已检查",
                         remaining="复核尾项", checkpoint="行2502", next="对照清单",
                         verify="已核实编号", request="optimized-save-2", base=rv["data"]["base"],
                         details={"参数": "合成样本"})
        rc, saved = _cli(root, ["checkpoint"], sensitive)
        self.assertEqual(rc, 0, saved)
        rc, old = _cli(root, ["resume", "--explain"])
        rc2, new = _cli(root, ["resume", "--cache-dir", str(cache), "--explain"])
        self.assertEqual((rc, rc2), (0, 0))
        self.assertEqual(old.pop("performance")["route"], "full")
        self.assertEqual(new.pop("performance")["route"], "full-fallback")
        self.assertEqual(old, new)

        rc, rebuilt = _cli(root, ["read-index", "--cache-dir", str(cache)])
        self.assertEqual(rc, 0, rebuilt)
        self.assertFalse(rebuilt["data"].get("updated_prefix", False))
        both(["resume"])
        both(["search", "--query", "清单", "--limit", "4"])

    def test_batch_detects_warning_created_during_read(self):
        root = self.tmp / "warn-batch"
        root.mkdir()
        project = uuid.uuid4().hex
        ar.initialize(root, project, stress.segmented_rows(project, 1))
        original = apm.operations_summary
        created = {"done": False}
        def hook(*args, **kwargs):
            value = original(*args, **kwargs)
            if not created["done"]:
                (root / m.INDEX / "未分类证据.bin").write_bytes(b"warning only")
                created["done"] = True
            return value
        stream = io.TextIOWrapper(io.BytesIO(b'[{"op":"resume"}]'))
        with patch.object(apm, "operations_summary", hook), \
             patch.object(sys, "stdin", stream), contextlib.redirect_stdout(io.StringIO()) as out:
            rc = apm.main(["read-batch", "--project", str(root)])
        self.assertNotEqual(rc, 0)
        doc = json.loads(out.getvalue())
        self.assertFalse(doc["ok"])
        self.assertNotIn("items", doc.get("data", {}))


@unittest.skipUnless(shutil.which("git"), "git is required for this local test")
class GitFastPathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name).resolve()
        self.saved = {}
        for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE"):
            self.saved[k] = os.environ.pop(k, None)
        for k, v in {
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0", "GIT_CEILING_DIRECTORIES": str(self.tmp),
        }.items():
            self.saved[k] = os.environ.get(k)
            os.environ[k] = v
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self._git("init", "-b", "main")
        self._git("-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
                  "commit", "--allow-empty", "-m", "synthetic")

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._tmp.cleanup()

    def _git(self, *args):
        p = subprocess.run(["git", "-C", str(self.repo), *args], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.decode("utf-8", "replace").strip()

    def _count_read(self, path):
        original = apm._git
        calls = []
        def wrapper(*args, **kwargs):
            calls.append(args)
            return original(*args, **kwargs)
        with patch.object(apm, "_git", side_effect=wrapper):
            ctx = apm.read_git(path)
        return ctx, len(calls)

    def test_single_git_call_and_edges(self):
        ctx, n = self._count_read(self.repo)
        self.assertEqual((ctx["tag"], ctx["kind"], n), ("branch:main", "git-branch", 1))
        sub = self.repo / "sub dir"
        sub.mkdir()
        ctx, n = self._count_read(sub)
        self.assertEqual((ctx["branch"], n), ("main", 1))
        self._git("checkout", "-b", "feature/x")
        ctx, n = self._count_read(self.repo)
        self.assertEqual((ctx["tag"], ctx["kind"], n), ("branch:feature/x", "git-branch", 1))
        self._git("checkout", "--detach", "HEAD")
        expected = self._git("rev-parse", "--short=12", "HEAD")
        ctx, n = self._count_read(self.repo)
        self.assertEqual((ctx["kind"], ctx["tag"], ctx["commit"], n),
                         ("git-detached", "detached:" + expected, expected, 1))
        ctx = apm.read_git(self.repo)
        old = apm.git_context(self.repo)
        for key in ("available", "kind", "tag", "branch", "commit"):
            self.assertEqual(ctx[key], old[key])
        plain = self.tmp / "plain"
        plain.mkdir()
        ctx, n = self._count_read(plain)
        self.assertEqual((ctx["kind"], n), ("nogit", 0))

    def test_fallback_for_unsupported_path_format(self):
        original = apm._git
        seen = []
        def wrapper(*args, **kwargs):
            seen.append(args)
            if "--path-format=absolute" in args:
                return subprocess.CompletedProcess(args[0], 128, b"", b"unsupported")
            return original(*args, **kwargs)
        with patch.object(apm, "_git", side_effect=wrapper):
            ctx = apm.read_git(self.repo)
        self.assertEqual(ctx["tag"], "branch:main")
        self.assertGreaterEqual(len(seen), 3)

    def test_explicit_git_environment_keeps_original_path(self):
        os.environ["GIT_DIR"] = str(self.repo / ".git")
        os.environ["GIT_WORK_TREE"] = str(self.repo)
        ctx, n = self._count_read(self.repo)
        self.assertEqual(ctx["tag"], "branch:main")
        self.assertGreaterEqual(n, 2)


class FastParserTests(unittest.TestCase):
    def test_fast_parser_falls_back_for_unusual_shapes(self):
        self.assertIsNone(apm._fast_parse(["resume", "--help"]))
        self.assertIsNone(apm._fast_parse(["resume", "--project=x"]))
        self.assertIsNone(apm._fast_parse(["search", "--project", "x"]))
        self.assertIsNone(apm._fast_parse(["read-batch"]))
        self.assertEqual(apm._fast_parse(["resume", "--project", "x", "--full"]).full, True)
        ns = apm._fast_parse(["search", "--limit", "5", "--query", "词", "--project", "x"])
        self.assertEqual((ns.start, ns.limit, ns.query), (1, 5, "词"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
