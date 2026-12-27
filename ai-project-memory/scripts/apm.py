"""AI Project Memory 3.x unified local entry point.

This module is a thin, standard-library-only extension over the proven format-3
engine in memory.py/workflow.py. It keeps the append-only log as the single
source of truth, adds read-only health checks, full-memory backups, safe
restores to new directories, and additive migration.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import unicodedata
from datetime import datetime, timezone

sys.dont_write_bytecode = True
# Keep host protection settings intact. Protected operations belong to memory.py.

import memory as m
import workflow as wf


VERSION = "3.4.1"
BRANCH_MAP = m.SYS + "/confirmed-branches"
IDENTITY_REL = m.SYS + "/v3-identity.json"
MIGRATION_REL = m.SYS + "/v3-migration.json"
BACKUP_MANIFEST = "apm-backup-manifest.json"
BACKUP_SCHEMA = "apm-backup-1"
ALLOWED_STATUSES = {
    "loaded", "missing", "incomplete", "corrupted", "conflict", "locked",
    "permission_denied", "unsupported", "recovery_required", "invalid",
}
TRANSIENT_NAMES = {"writer.lock"}


class ApmError(Exception):
    def __init__(self, message: str, *, status: str = "invalid", code: str = "APM_ERROR", exit_code: int = 2, data=None):
        super().__init__(message)
        self.message = message
        self.status = status if status in ALLOWED_STATUSES else "recovery_required"
        self.code = code
        self.exit_code = exit_code
        self.data = data


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def envelope(operation: str, *, status: str = "loaded", ok: bool = True, changed: bool = False,
             data=None, warnings=None, next_action=None, error=None) -> dict:
    if status not in ALLOWED_STATUSES:
        raise ValueError("unknown envelope status")
    out = {
        "ok": bool(ok),
        "operation": operation,
        "status": status,
        "changed": bool(changed),
        "warnings": list(warnings or []),
        "data": data if data is not None else {},
        "next_action": next_action,
    }
    if error is not None:
        out["error"] = error
    return out


def classify_exception(exc: BaseException) -> tuple[str, str, int]:
    """Map known failures to stable statuses without inventing success."""
    if isinstance(exc, ApmError):
        return exc.status, exc.code, exc.exit_code
    text = str(exc)
    if isinstance(exc, PermissionError):
        return "permission_denied", "PERMISSION_DENIED", 2
    if isinstance(exc, FileNotFoundError):
        return "missing", "PROJECT_NOT_FOUND", 2
    if "写锁超时" in text:
        return "locked", "WRITE_LOCK_TIMEOUT", 2
    if "受保护项目" in text:
        return "unsupported", "PROTECTED_WORKFLOW_REQUIRED", 2
    if any(x in text for x in ("疑似含有凭证", "疑似包含", "疑似含", "疑似敏感")):
        return "invalid", "SENSITIVE_CONTENT_REJECTED", 2
    if any(x in text for x in ("格式不兼容", "格式不受支持", "数据版本", "不支持")):
        return "unsupported", "UNSUPPORTED_FORMAT", 2
    if any(x in text for x in ("并发", "同时", "发生变化", "已经变化", "已变", "冲突", "原请求")):
        return "conflict", "CONCURRENT_CHANGE_OR_CONFLICT", 2
    if any(x in text for x in ("损坏", "断链", "缺失", "不匹配", "未通过", "重复记录", "前序")):
        return "corrupted", "INTEGRITY_ERROR", 2
    if any(x in text for x in ("待核验", "未回执", "待核对", "恢复")):
        return "recovery_required", "RECOVERY_REQUIRED", 2
    if "找不到项目" in text:
        return "missing", "PROJECT_NOT_FOUND", 2
    return "recovery_required", type(exc).__name__.upper(), 2


def fail(operation: str, exc: BaseException) -> tuple[dict, int]:
    status, code, exit_code = classify_exception(exc)
    msg = exc.message if isinstance(exc, ApmError) else (
        str(exc) if isinstance(exc, m.Stop) else f"{type(exc).__name__}，检查文件、编码、权限及字段"
    )
    data = exc.data if isinstance(exc, ApmError) else None
    err = {"code": code, "message": msg}
    return envelope(operation, status=status, ok=False, data=data, error=err,
                    next_action="保留原件并运行 doctor 或 verify；确认失败原因前不要重复写入。"), exit_code


def root_for(value) -> Path:
    if not value:
        raise ApmError("缺少 --project", status="invalid", code="MISSING_PROJECT")
    try:
        return m.root_for(value)
    except m.Stop as exc:
        text = str(exc)
        if "找不到项目" in text:
            raise ApmError(text, status="missing", code="PROJECT_NOT_FOUND") from exc
        raise ApmError(text, status="invalid", code="INVALID_PROJECT_PATH") from exc


def normalize_key(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _git(root: Path, *args: str, timeout: float = 5.0) -> subprocess.CompletedProcess | None:
    import subprocess
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
            env=env, check=False,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None


def _git_text(root: Path, *args: str) -> str | None:
    proc = _git(root, *args)
    if proc is None or proc.returncode != 0:
        return None
    text = proc.stdout.decode("utf-8", "replace").strip()
    return text or None


def _git_explicit_env() -> bool:
    return any(os.environ.get(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_NAMESPACE"))


def _git_marker(root: Path) -> bool:
    """Distinguish an ordinary folder from a repository we failed to inspect."""
    try:
        return any(m.exists(p / ".git") or (m.exists(p / "HEAD") and m.exists(p / "objects"))
                   for p in (root, *root.parents))
    except OSError as exc:
        raise _git_unavailable() from exc


def _nogit_context() -> dict:
    return {"available": False, "kind": "nogit", "tag": "nogit", "branch": None,
            "commit": None, "ref": None, "commit_full": None, "identity": "nogit"}


def _git_unavailable() -> ApmError:
    return ApmError(
        "检测到 Git 仓库，但无法在限定时间内取得可信分支引用。请检查 Git 是否可用；"
        "在确认当前分支前，保留原件并暂停写入、索引和正式交接。",
        status="recovery_required", code="GIT_UNAVAILABLE",
    )


def sanitized_remote_hash(url: str) -> str:
    # Never store credentials, user names, query strings, or local absolute paths.
    from urllib.parse import urlsplit
    value = url.strip()
    # Character-class \s inside a raw string: the earlier r"[^/@\\s]+" matched
    # the literal letters "s" and "\\" (so user@github.com:org/repo failed).
    scp = re.fullmatch(r"[^/@\s]+@([^/:\s]+):(.+)", value)
    if scp:
        normalized = "ssh://" + scp.group(1).lower() + "/" + scp.group(2).lstrip("/")
    elif "://" in value:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        port = f":{parts.port}" if parts.port else ""
        normalized = f"{parts.scheme.lower()}://{host}{port}{parts.path}"
    else:
        normalized = "local-remote:" + value
    normalized = normalized.rstrip("/")
    return sha(normalized.encode("utf-8"))


def git_context(root: Path) -> dict:
    """Read-only git facts; absence of git is a supported local mode."""
    if not _git_explicit_env() and not _git_marker(root):
        return _nogit_context()
    inside = _git_text(root, "rev-parse", "--is-inside-work-tree")
    if inside != "true":
        if _git_marker(root) or _git_explicit_env():
            raise _git_unavailable()
        return _nogit_context()
    top = _git_text(root, "rev-parse", "--show-toplevel")
    common = _git_text(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    git_dir = _git_text(root, "rev-parse", "--path-format=absolute", "--git-dir")
    sym = _git(root, "symbolic-ref", "--quiet", "HEAD")
    if sym is None:
        raise _git_unavailable()
    sym_text = sym.stdout.decode("utf-8", "strict").strip()
    short_proc = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    if short_proc is None:
        raise _git_unavailable()
    short_branch = short_proc.stdout.decode("utf-8", "replace").strip() if short_proc.returncode == 0 else None
    full_commit = _git_text(root, "rev-parse", "--verify", "HEAD")
    if full_commit is not None and not re.fullmatch("[0-9a-f]{40,64}", full_commit):
        full_commit = None
    commit = full_commit[:12] if full_commit else None
    common_dir = Path(common).resolve() if common else None
    worktree_dir = Path(top).resolve() if top else None
    origin = _git_text(root, "config", "--get", "remote.origin.url")
    repo_material = sanitized_remote_hash(origin) if origin is not None else ("local:" + str(common_dir) if common_dir else "")
    if sym.returncode == 0 and sym_text.startswith("refs/heads/"):
        branch = sym_text[len("refs/heads/"):]
        kind = "git-branch"
        tag = "branch:" + (short_branch or branch)
        ref = sym_text
        identity = "git-branch:" + ref
    elif sym.returncode == 1 and full_commit and wf.full_commit(full_commit):
        branch = None
        ref = None
        kind = "git-detached"
        tag = "detached:" + (commit or "unknown")
        identity = "git-detached:" + (full_commit or "")
    else:
        raise _git_unavailable()
    return {
        "available": True,
        "kind": kind,
        "tag": tag,
        "branch": branch,
        "commit": commit,
        "commit_full": full_commit,
        "ref": ref,
        "identity": identity,
        "repo_root_id": sha(normalize_key(str(worktree_dir)).encode()) if worktree_dir else None,
        "repo_identity": sha(repo_material.encode("utf-8")) if repo_material else None,
        "git_dir_id": sha(normalize_key(str(Path(git_dir).resolve() if git_dir else worktree_dir)).encode())
        if (git_dir or worktree_dir) else None,
        "common_dir_id": sha(normalize_key(str(common_dir)).encode()) if common_dir else None,
        "_common_dir": str(common_dir) if common_dir else None,
    }


def read_git(root):
    # A plain folder does not need to launch Git. An explicit environment or
    # unusual layout still goes through the original Git discovery path.
    explicit = _git_explicit_env()
    if not explicit and not _git_marker(root):
        return _nogit_context()
    if not explicit:
        fast=_read_git_head(root)
        if fast is not None:
            return fast
    return git_context(root)


def _common_git_dir(head_path: Path) -> Path | None:
    """Common refs directory for normal repos, linked worktrees and submodules."""
    try:
        git_dir=head_path.parent
        marker=git_dir/"commondir"
        if m.exists(marker):
            value=m.rawfile(marker).decode("utf-8","replace").strip()
            if not value:
                return None
            common=Path(value)
            if not common.is_absolute():
                common=git_dir/common
            return common.resolve()
        return git_dir.resolve()
    except (OSError,m.Stop):
        return None


def _tags_present(common: Path) -> bool:
    try:
        if (common/"reftable").exists() or (common/"refs"/"reftable").exists():
            # Unknown ref storage: ask Git for the authoritative short name.
            return True
        tags=common/"refs"/"tags"
        if tags.is_dir():
            for _dirpath,_dirnames,filenames in os.walk(tags,onerror=_raise_scan_error):
                if filenames:
                    return True
        packed=common/"packed-refs"
        if m.exists(packed):
            for line in m.rawfile(packed).decode("utf-8","replace").splitlines():
                if line.startswith(("#","^")):
                    continue
                bit=line.split(" ",1)
                if len(bit)==2 and bit[1].strip().startswith("refs/tags/"):
                    return True
    except (OSError,m.Stop):
        return True
    return False


def _legacy_short_branch(root: Path, head_path: Path, branch: str) -> str | None:
    """Return the label old readers stored, using Git when a tag may disambiguate."""
    common=_common_git_dir(head_path)
    if common is None:
        return None
    if not _tags_present(common):
        return branch
    if _git_explicit_env():
        return None
    proc=_git(root,"symbolic-ref","--quiet","--short","HEAD")
    if proc is None or proc.returncode!=0:
        return None
    value=proc.stdout.decode("utf-8","replace").strip()
    if not value or any(ord(c)<32 or ord(c)==127 for c in value):
        return None
    return value


def _read_git_head(root):
    """One verified Git call for the common committed-branch/detached case.

    The HEAD path is resolved by Git itself. Its contents are used only after
    matching the full commit returned by the same rev-parse invocation; any
    unusual layout, unsupported option, bare repo or failure returns None and
    is handled by the original discovery path.
    """
    proc=_git(root,"rev-parse","--is-inside-work-tree","--path-format=absolute",
              "--git-path","HEAD","HEAD")
    if proc is None or proc.returncode!=0:
        return None
    lines=proc.stdout.decode("utf-8","replace").splitlines()
    if len(lines)!=3 or lines[0]!="true":
        return None
    head_path=Path(lines[1]); full=lines[2].strip()
    if not head_path.is_absolute() or not wf.full_commit(full):
        return None
    short=full[:12]
    try:
        text=m.rawfile(head_path).decode("utf-8","strict").rstrip("\r\n")
    except (OSError,m.Stop):
        return None
    if re.fullmatch("[0-9a-f]{40,64}",text):
        if text.lower()!=full:
            return None
        common=_common_git_dir(head_path)
        return dict(available=True,kind="git-detached",tag="detached:"+short,
                    branch=None,commit=short,commit_full=full,ref=None,
                    identity="git-detached:"+full,
                    _common_dir=str(common) if common else None,
                    _head_path=str(head_path),_head_text=text)
    prefix="ref: refs/heads/"
    if text.startswith(prefix):
        branch=text[len(prefix):]
        # Git check-ref-format rules for the common refs/heads form; anything
        # exotic falls back to symbolic-ref rather than guessing.
        bad=("..","@{","//")
        if (not branch or branch.startswith("/") or branch.endswith(("/",".")) or
                any(x in branch for x in bad) or
                any(ord(c)<32 or ord(c)==127 or c in " ~^:?*[\\" for c in branch)):
            return None
        legacy=_legacy_short_branch(root,head_path,branch)
        if legacy is None:
            return None
        ref=text[len("ref: "):]
        common=_common_git_dir(head_path)
        return dict(available=True,kind="git-branch",tag="branch:"+legacy,
                    branch=branch,commit=short,commit_full=full,ref=ref,
                    identity="git-branch:"+ref,
                    _common_dir=str(common) if common else None,
                    _head_path=str(head_path),_head_text=text)
    return None


def _workspace_group(ctx: dict) -> str | None:
    kind=ctx.get("kind")
    if kind=="git-branch" and ctx.get("ref"):
        return "B:"+ctx["ref"]
    if kind=="git-detached" and ctx.get("commit_full"):
        return "D:"+ctx["commit_full"]
    if kind=="nogit":
        return "N"
    return None


def _raise_scan_error(error):
    raise error


def _branch_refs_from_disk(common: Path) -> list[str] | None:
    """Enumerate normal loose/packed refs without another Git process.

    Returns None for unknown/unsupported storage so callers use Git.  A branch
    switch still changes HEAD, which the caller checks independently.
    """
    try:
        if m.exists(common/"reftable") or m.exists(common/"refs"/"reftable"):
            return None
        refs=set()
        heads=common/"refs"/"heads"
        if heads.is_dir():
            for dirpath,_dirnames,filenames in os.walk(heads,onerror=_raise_scan_error):
                base=Path(dirpath)
                rel=base.relative_to(heads).as_posix()
                for name in filenames:
                    if name.endswith(".lock"):
                        continue
                    ref="refs/heads/"+((rel+"/") if rel!="." else "")+name
                    refs.add(ref)
        packed=common/"packed-refs"
        if packed.is_file():
            for line in m.rawfile(packed).decode("utf-8","replace").splitlines():
                if line.startswith(("#","^")):
                    continue
                bits=line.split(" ",1)
                if len(bits)==2 and bits[1].strip().startswith("refs/heads/"):
                    refs.add(bits[1].strip())
        return sorted(refs)
    except (OSError,m.Stop):
        return None


def _all_branch_refs(root: Path, ctx: dict | None=None, force_git: bool=False) -> list[str]:
    if not force_git and ctx:
        common=ctx.get("_common_dir")
        if common:
            refs=_branch_refs_from_disk(Path(common))
            # Empty is legitimate only while unborn; otherwise fall through to
            # Git to avoid accepting an incomplete/stale ref directory.
            if refs is not None and (refs or ctx.get("kind")!="git-branch"):
                return refs
    proc=_git(root,"for-each-ref","--format=%(refname)","refs/heads")
    if proc is None or proc.returncode!=0 or proc.stderr.strip():
        raise _git_unavailable()
    refs=sorted({line.strip() for line in proc.stdout.decode("utf-8","strict").splitlines()
                 if line.strip().startswith("refs/heads/")})
    return refs


def _legacy_branch_tags(state: dict | None) -> set[str]:
    tags=set()
    for record in (state or {}).get("records",[]):
        block=wf.workspace_block(record)
        if not block or wf.workspace_block_identity(block) is not None:
            continue
        tag=block.get("tag")
        if isinstance(tag,str) and (block.get("kind")=="git-branch" or tag.startswith("branch:")):
            tags.add(tag)
    return tags


def _bindings(root):
    folder=m.safe(root,BRANCH_MAP)
    refs={}
    if m.exists(folder):
        for f in m.children(folder):
            if m.scratch(f.name):
                continue
            m.need(re.fullmatch(r'[0-9a-f]{64}\.json',f.name),'分支确认清单异常')
            item=m.load(m.rawfile(m.safe(root,BRANCH_MAP+'/'+f.name)))
            m.need(isinstance(item,dict) and item.get('hash')==f.stem and
                   m.valid_text(item.get('ref')) and item['ref'].startswith('refs/heads/'),
                   '分支确认清单损坏')
            refs[f.stem]=item['ref']
    return refs


def workspace_context(root: Path, state: dict | None = None, *, with_refs: bool = False) -> dict:
    ctx=dict(read_git(root))
    ctx["group"]=_workspace_group(ctx)
    ctx["bindings"]=_bindings(root)
    if not ctx["available"]:
        ident=read_identity(root)
        if ident and ident.get("git",{}).get("available"):
            raise ApmError("原有 Git 身份不可核实，请回原工作树",status="conflict",code="WORKSPACE_UNAVAILABLE")
    if ctx["available"] and (with_refs or _legacy_branch_tags(state)):
        refs=_all_branch_refs(root,ctx)
        current=ctx.get("ref")
        if current and current not in refs:
            refs=_all_branch_refs(root,ctx,True)
            if current not in refs and ctx.get("commit_full"):
                raise ApmError("工作区引用发生变化，请重新读取",status="conflict",code="WORKSPACE_CHANGED")
            if current not in refs:
                # HEAD may refer to an unborn branch. Do not invent a committed ref.
                ctx["unborn"]=True
        ctx["branch_refs"]=refs
        names={ref[len("refs/heads/"):] for ref in refs}
        ctx["ambiguous_tags"]=sorted("branch:heads/"+name for name in names if "heads/"+name in names)
    return ctx


def _workspace_same(root,ctx):
    fresh=workspace_context(root,with_refs="branch_refs" in ctx)
    return all(fresh.get(k)==ctx.get(k) for k in
               ("identity","commit_full","branch_refs","bindings","unborn","_common_dir","_head_path"))


def public_base(ctx,base):
    if ctx["available"] or ctx.get("bindings"):
        return sha(canonical(["apm-branch-v1",base,ctx["identity"],ctx.get("commit_full"),ctx.get("bindings")]))
    return base


def assert_snapshot(root,state,ctx,ident,*,protected=False):
    if state.get("packed"):
        same=m.archive.manifest(root)[1]==state["packed"]
    else:
        live=m.scan(root)
        same=live["base"]==state["base"] and live["issues"]==state["issues"] and live["warnings"]==state["warnings"]
    m.need(same and read_identity(root)==ident and (protected or not _protection_active(root))
           and _workspace_same(root,ctx),"读取期间项目或分支发生变化，请重新恢复")


def write_guard(root,ctx,ident,*,protected=False):
    def guard():
        m.need(read_identity(root)==ident and (protected or not _protection_active(root))
               and _workspace_same(root,ctx),"保存期间项目、分支或引用发生变化，请重新恢复")
    return guard


def current_workspace(root: Path, ctx: dict | None = None, state: dict | None = None) -> dict:
    if ctx is None:
        ctx=workspace_context(root,state)
    block={"v":2,"tag":ctx["tag"],"kind":ctx["kind"]}
    if ctx["kind"]=="git-branch":
        block["ref"]=ctx["ref"]
    elif ctx["kind"]=="git-detached" and ctx.get("commit_full"):
        block["commit"]=ctx["commit_full"]
    return block


def workspace_ambiguity_error(conflicts: list[dict]) -> ApmError:
    return ApmError(
        "工作区身份存在歧义，无法安全判断历史记录属于哪一分支。已保留原始记录与回执；"
        "请只读核对 workspace_conflicts 中的候选记录和完整引用，暂停写入与正式交接。",
        status="conflict", code="WORKSPACE_IDENTITY_AMBIGUOUS",
        data={"workspace_conflicts": conflicts},
    )


def identity_document(root: Path, project_id: str) -> dict:
    ctx = git_context(root)
    return {
        "schema": 1,
        "project_id": project_id,
        "root_id": sha(normalize_key(str(root)).encode("utf-8")),
        "created_at": utcnow(),
        "git": {k: ctx.get(k) for k in ("available", "kind", "repo_root_id", "repo_identity", "git_dir_id", "common_dir_id")},
        "non_git_marker": not ctx["available"],
        "scope": "随机项目 ID + 脱敏路径/Git 标识；不存远程 URL、用户名、凭证或业务内容。",
    }


def read_identity(root: Path) -> dict | None:
    path = m.safe(root, IDENTITY_REL)
    if not m.exists(path):
        return None
    value = m.load(m.rawfile(path))
    if not isinstance(value, dict) or value.get("schema") != 1 or not m.ID.fullmatch(str(value.get("project_id", ""))):
        raise m.Stop("v3 项目身份文件格式异常")
    return value


def ensure_identity(root: Path, project_id: str, *, require_existing: bool = True) -> tuple[dict, bool]:
    existing = read_identity(root)
    if existing:
        if existing["project_id"] != project_id:
            raise ApmError("项目身份文件与记录项目 ID 不一致", status="conflict", code="IDENTITY_MISMATCH")
        return existing, False
    if require_existing:
        raise m.Stop("缺少 v3 项目身份，请先运行 migrate 或 init")
    doc = identity_document(root, project_id)
    m.create(root, IDENTITY_REL, m.encode(doc))
    return doc, True


def display_workspace(root: Path, ctx: dict | None = None) -> dict:
    if ctx is None:
        ctx = read_git(root)
    return {k: ctx.get(k) for k in ("available", "kind", "tag", "branch", "commit")}


def branch_state(root: Path, s: dict, workspace, all_branches: bool) -> dict:
    return wf.workspace_view(s, workspace, all_branches=all_branches)


def require_identity(root, state):
    ident=read_identity(root)
    if ident and (not state.get("project") or ident["project_id"] != state["project"]):
        raise ApmError("身份文件与项目日志不一致，保留原件并核查来源。",status="conflict",code="IDENTITY_MISMATCH")
    return ident


def view_gate(state, data):
    status=state_status(state)
    if data.get("conflicts"):
        status="conflict"
    elif status=="loaded" and not data.get("current"):
        status="missing"
    elif status=="loaded" and data.get("issues"):
        status="incomplete"
    if status!="loaded" and data.get("current"):
        data["current"].pop("next",None)
    return status


def _protection_active(root: Path) -> bool:
    """Check project markers cheaply; import the vault module only when configured."""
    if m.protection_marker(root):
        return True
    if os.environ.get("AWM_VAULT_DIR"):
        return True
    if os.environ.get("AWM_PROTECTION_HOME"):
        return bool(m.guard.configured(root, None))
    return False


def read_state(root: Path) -> dict:
    return m.scan(root)


def state_status(s: dict) -> str:
    if not s.get("project") and not s.get("records") and not s.get("legacy"):
        return "missing"
    if s.get("pending") or s.get("issues") or not m.reviewed(s):
        return "incomplete"
    return "loaded"


def record_summary(d: dict) -> dict:
    p = d["data"]
    box = wf.opt(d)
    return {
        "task": p["task"],
        "record": wf.ref(d),
        "id": d["id"],
        "title": p["title"],
        "status": p["status"],
        "goal": p["goal"],
        "change": p.get("change"),
        "done": p.get("done"),
        "remaining": p.get("remaining"),
        "checkpoint": p.get("checkpoint"),
        "blockers": p.get("remaining") if p["status"] in {"受阻", "待确认", "暂停"} else None,
        "next": p.get("next"),
        "verify": p.get("verify"),
        "updated_at": d.get("time"),
        "files": len(d.get("files", {})),
        "level": box.get("level"),
    }


def concise_view(root: Path, s: dict, *, workspace: dict, all_branches: bool, task: str | None = None) -> tuple[dict, dict]:
    view_state = branch_state(root, s, workspace, all_branches)
    view = wf.overview(root, view_state, task=task)
    d = view.get("selected_record")
    data = {
        "project_id": view.get("project"),
        "base": public_base(workspace,view["base"]),
        "storage": "segments+format3" if s.get("packed") else "format3",
        "records": len(wf.history(s)),
        "visible_records": len(wf.history(view_state)),
        "legacy_count": view.get("legacy_count", 0),
        "selected": view.get("selected"),
        "current": record_summary(d) if d else None,
        "issues": view.get("issues", []),
        "conflicts": view.get("conflicts", []),
        "unconfirmed": view.get("unconfirmed", []),
        "check": view.get("check"),
        "review_required": list(view.get("review_required", {}))[:20],
        "rules": [
            {"scope": r["scope"], "key": r["key"], "value": r["value"], "kind": r.get("kind", "requirement"),
             "record": r["source_record"]}
            for r in view.get("current_rules", [])
        ],
        "rule_count": len(view.get("current_rules", [])),
        "task_count": len(view.get("tasks", [])),
        "all_tasks": [{"task": t, "title": x["data"]["title"], "status": x["data"]["status"]}
                      for t, x in wf.latest(view_state).items()][:20],
        "layer_map": {"L0": "project-scoped active rules/rules", "L1": "current", "L2": "current rules and search on demand", "L3": "history checked internally; not sent in default summary"},
        "workspace": workspace.get("tag"),
        "workspace_conflicts": view_state.get("_workspace_ambiguous", []),
        "branch_filtered": bool(view_state.get("_branch_projection")),
    }
    if not data["workspace_conflicts"]:
        data.pop("workspace_conflicts")
    return view, data


_BRIEF_CURRENT = ("task", "record", "title", "status", "goal", "change", "done", "remaining",
                  "checkpoint", "next", "verify", "updated_at")


def brief_data(data: dict) -> dict:
    """Compact handoff view (start --brief / status --brief): no file lists, rule keys only.

    Keeps exactly what a resume needs to report: the six handoff fields, whether
    the record is waiting for the user, issue flags, rule keys (values stay in
    the full view or are read on demand) and the save draft (or base for status/resume).
    """
    out = {k: data[k] for k in ("project_id", "selected", "issues", "can_continue", "awaiting_user",
                                "rule_count", "needs_init", "task_count") if k in data}
    out["brief"] = True
    cur = data.get("current")
    if cur:
        out["current"] = {k: cur.get(k) for k in _BRIEF_CURRENT if k in cur}
    out["rule_keys"] = [{"scope": r.get("scope"), "key": r.get("key"), "kind": r.get("kind")}
                        for r in data.get("rules", [])]
    files = data.get("files")
    if isinstance(files, list):
        out["files_omitted"] = len(files)
    elif isinstance(cur, dict) and isinstance(cur.get("files"), int):
        out["files_omitted"] = cur["files"]
    else:
        out["files_omitted"] = 0
    if "save" in data:
        out["save"] = data["save"]
    elif "base" in data:
        out["base"] = data["base"]
    return out


def operations_summary(operation: str, root: Path, task: str | None, all_branches: bool,
                       full: bool = False, *, snapshot=None, location=None, fast=None,
                       brief: bool = False) -> tuple[dict, int]:
    s = read_state(root) if snapshot is None else snapshot
    ctx = workspace_context(root,s) if location is None else location
    wspace = display_workspace(root,ctx)
    view, data = concise_view(root, s, workspace=ctx, all_branches=all_branches, task=task)
    if fast is not None:
        data["records"]=fast.n
        data["visible_records"]=fast.n if all_branches else fast.visible_count(ctx.get("group"))
        data["branch_filtered"]=data["visible_records"]!=fast.n
    full_data = data
    if not full:
        data = {k: full_data[k] for k in
                ("project_id", "base", "storage", "records", "selected", "current", "issues",
                 "conflicts", "unconfirmed", "review_required", "workspace", "branch_filtered",
                 "task_count")}
        data["more_available"] = True
    workspace_conflicts=full_data.get("workspace_conflicts",[])
    if workspace_conflicts:
        data["workspace_conflicts"]=workspace_conflicts
    if full_data.get("rule_count"):
        data["rule_count"]=full_data["rule_count"]
        data["rules"]=full_data["rules"] if full else full_data["rules"][:12]
        data["rules_truncated"]=len(data["rules"]) < data["rule_count"]
    status = view_gate(s,data)
    data["workspace"] = wspace
    data["branch_scope"] = "all" if all_branches else "current-branch-plus-legacy"
    warnings = []
    if not s.get("packed") and s.get("legacy"):
        warnings.append("含旧版记录，按只读恢复流程核对原文")
    ident = read_identity(root)
    if ident and s.get("project") and ident.get("project_id") != s.get("project"):
        warnings.append("v3 身份文件与日志项目 ID 不一致；保留原件，不自动合并")
        status="conflict"
        if data.get("current"):
            data["current"].pop("next",None)
    elif ident and ident.get("root_id") != sha(normalize_key(str(root)).encode("utf-8")):
        warnings.append("项目路径与 v3 身份初始化时不同（移动或复制歧义）；不自动合并，核对后再继续")
    if m.protection_marker(root):
        warnings.append("受保护项目：写入和恢复前仍须遵守保护库 begin/health/reconcile 流程")
    if workspace_conflicts:
        warnings.append("工作区身份存在歧义；已保留候选诊断，未把相关记录注入当前任务，暂停写入和正式交接。")
        status="conflict"
        data.pop("current",None)
        for key in ("rules","rule_count","rules_truncated"):
            data.pop(key,None)
        if "all_tasks" in data:
            data["all_tasks"]=[]
    if data.get("rules_truncated"):
        warnings.append("规则未完整显示，请先用 resume --full 核对其余约束。")
        status="incomplete"
        if data.get("current"):
            data["current"].pop("next",None)
    ok = status == "loaded"
    action=(None if ok else
            ("暂停写入和正式交接；只读核对 workspace_conflicts 或运行 doctor，切勿改写旧标签。" if workspace_conflicts
             else "先核对 issues / unconfirmed；必要时运行 doctor，不要重复写入。"))
    raw_record = (view.get("selected_record") or {}).get("data", {})
    await_flag = bool(ok and raw_record.get("status") in ("进行中", "待开始")
                      and wf.awaiting_user(raw_record.get("next")))
    if await_flag and ok:
        action = "记录写明下一步在等用户指示：先向用户汇报断点并给候选，不要自行开新分析或改做默认任务。"
    if brief and ok:
        data = brief_data(data)
    data["awaiting_user"] = await_flag
    out = envelope("status" if operation == "status" else "resume", status=status, ok=ok, changed=False,
                   data=data, warnings=warnings,
                   next_action=action)
    return out, 0 if ok else 2


def _atomic_write_new_file(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(m.native(path), flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        pass
    if m.native(path).read_bytes() != data:
        raise m.Stop("交接文档回读失败")


def _write_new_atomic(path: Path, data: bytes, *, guard=None) -> None:
    """Write+fsync a sibling unique temp, verify, then publish without overwrite."""
    import tempfile
    fd, raw_tmp = tempfile.mkstemp(prefix=".apm-new-", dir=str(m.native(path.parent, force=True)))
    tmp = m.logical(Path(raw_tmp))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if m.rawfile(tmp) != data:
            raise m.Stop("临时交接文档回读失败")
        if m.native(path).exists():
            raise ApmError("交接输出已存在，拒绝覆盖", status="conflict", code="DESTINATION_EXISTS")
        if guard:
            guard()
        if os.name == "nt":
            os.rename(m.native(tmp), m.native(path))
        else:
            os.link(m.native(tmp), m.native(path))
            m.native(tmp).unlink()
        m.sync_dir(path.parent)
        if m.native(path).read_bytes() != data:
            raise m.Stop("交接文档发布后回读失败")
    finally:
        if m.native(tmp).exists():
            m.native(tmp).unlink()


ACTIVE_STATUSES = ("进行中", "待开始")


def handoff_markdown(data: dict) -> str:
    cur = data.get("current") or {}
    project = data.get("project_id") or "(unknown)"
    status = cur.get("status") or "未记录"
    workspace = data.get("workspace") or {}
    ws_label = workspace.get("tag") if isinstance(workspace, dict) else (workspace or None)
    active = cur.get("status") in ACTIVE_STATUSES
    awaiting = bool(data.get("awaiting_user"))
    lines = [
        "# 项目交接",
        "",
        f"- 项目 ID：`{project}`",
        f"- 生成时间：{utcnow()}",
        f"- 记录：{cur.get('record', '无')} · {cur.get('task', '无任务')}",
        f"- 任务状态：{status}" + ("" if active else "（非活跃：以下历史 next 不是可执行下一步）"),
        f"- 工作区：{ws_label or '未标记'}",
        f"- 等待用户指示：{'是' if awaiting else '否'}",
        "",
        "## 当前目标",
        "",
        cur.get("goal") or "未记录",
        "",
        "## 最新进展",
        "",
        cur.get("done") or "未记录",
        "",
        "## 阻塞与未完成",
        "",
        cur.get("blockers") or cur.get("remaining") or "无记录",
        "",
        "## 上次验证",
        "",
        cur.get("verify") or "未记录",
        "",
    ]
    if active and not awaiting:
        lines.extend(["## 下一步", "", cur.get("next") or "未记录（先核对状态与原件）", ""])
    elif awaiting:
        lines.extend(["## 下一步", "",
                      "记录写明下一步在等用户指示：" + (cur.get("next") or "未记录"),
                      "", "> 先向用户汇报断点并给候选，不要自行开新分析或改做默认任务。", ""])
    else:
        lines.extend(["## 下一步", "",
                      f"当前状态为「{status}」，历史 next 仅作线索，不得直接执行：" + (cur.get("next") or "未记录"),
                      "", "> 先核对当前状态、用户要求与原件后再决定是否推进。", ""])
    lines.extend(["> 交接内容来自已核验记录的结构化投影，仅用于定位；行动前须核对当前用户要求、项目原件和授权。", ""])
    lines.extend(["## 续接位置","",str(cur.get("checkpoint") or "先核对当前工作文件"),""])
    if data.get("handoff_files"):
        lines.extend(["## 关键文件",""])
        lines.extend("> "+" ".join(k.splitlines()) for k in data["handoff_files"])
        lines.append("")
    if data.get("rules"):
        lines.extend(["## 当前有效约束（历史资料）", ""])
        for rule in data["rules"]:
            field=lambda k: " ".join(str(rule.get(k, "")).splitlines())
            lines.append("> " + field("key") + " — " + field("value") + " (" + field("record") + ")")
        lines.append("")
    return "\n".join(lines)


def backup_entries(root: Path) -> list[str]:
    """All memory bytes under the two memory roots plus recognized legacy files."""
    entries: set[str] = set()
    index = root / m.INDEX
    if m.native(index).exists():
        for dirpath, dirnames, filenames in os.walk(m.native(index), followlinks=False,
                                                     onerror=_raise_scan_error):
            cur = Path(dirpath)
            logical_cur = m.logical(cur)
            if m.linked(logical_cur):
                raise m.Stop("索引目录存在链接或重解析点，拒绝备份")
            if any(m.linked(logical_cur / d) for d in dirnames):
                raise m.Stop("索引子目录含链接，无法安全备份")
            dirnames.sort()
            for name in sorted(filenames):
                logical_full = logical_cur / name
                rel = logical_full.relative_to(root).as_posix()
                # writer.lock, .awm-*.lock and archive tmp-<hex> scratch files are not memory bytes.
                if rel == m.SYS+"/writer.lock" or m.scratch(name) or re.fullmatch(r"tmp-[0-9a-f]{32}", name):
                    continue
                st = m.native(logical_full).lstat()
                if m.linked_stat(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    raise m.Stop("索引中存在链接或异常文件：" + rel)
                entries.add(rel)
    # Legacy root files recognized by the original reader (including read-only old files).
    warnings: list[str] = []
    try:
        for rel in m.walk(root, warnings):
            if rel.startswith(m.INDEX + "/") or rel.startswith("历史存档/") or "/" not in rel:
                full = m.safe(root, rel)
                st = m.native(full).lstat()
                if m.linked_stat(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    raise m.Stop("旧档中存在链接或异常文件：" + rel)
                entries.add(rel)
    except m.Stop:
        raise
    return sorted(entries)


def source_state_summary(root: Path) -> dict:
    try:
        s = m.scan(root)
        return {
            "scan_ok": True,
            "reviewed": m.reviewed(s),
            "project": s.get("project"),
            "records": len(s.get("records", [])),
            "legacy": len(s.get("legacy", [])),
            "pending": len(s.get("pending", [])),
            "issues": list(s.get("issues", [])),
            "head": s.get("head"),
            "base": s.get("base"),
            "packed": bool(s.get("packed")),
        }
    except Exception as exc:
        return {"scan_ok": False, "error": str(exc) if isinstance(exc, m.Stop) else type(exc).__name__,
                "project": None, "records": 0, "legacy": 0, "pending": 0, "issues": [str(exc)], "head": None}


def consistent_snapshot(folder,project,head):
    state=m.scan(folder)
    require_identity(folder,state)
    if (not project or state.get("project")!=project or state.get("head")!=head
            or state_status(state)!="loaded"):
        raise ApmError("备份内容、项目身份、记录末尾或旧档基线不一致",status="conflict",code="SNAPSHOT_MISMATCH")


def compare_backup(check,project):
    if check.get("ok") and project and check.get("source_project_id")!=project:
        return dict(check,ok=False,status="conflict",error="备份属于其他项目，不能作为此项目的恢复依据")
    return check


def _private_temp_dir(parent: Path, prefix: str) -> Path:
    """Create a sibling staging directory and return a logical (non-extended) path."""
    import tempfile
    raw = tempfile.mkdtemp(prefix=prefix, dir=str(m.native(parent, force=True)))
    return m.logical(Path(raw))


def backup_snapshot(root: Path, destination: Path, *, allow_issues: bool = False) -> dict:
    destination = destination.expanduser()
    if not destination.is_absolute() or ".." in destination.parts:
        raise ApmError("备份目标须为不含 .. 的绝对路径", status="invalid", code="INVALID_DESTINATION")
    parent = destination.parent
    if not m.native(parent).exists() or not m.native(parent).is_dir():
        raise ApmError("备份目标的父目录不存在", status="missing", code="MISSING_PARENT")
    if m.native(destination).exists():
        raise ApmError("备份目标已存在，拒绝覆盖", status="conflict", code="DESTINATION_EXISTS")
    dest_real = m.resolved(parent, strict=True) / destination.name
    if dest_real == root or root in dest_real.parents:
        raise ApmError("备份目标必须在原项目之外", status="invalid", code="DESTINATION_INSIDE_PROJECT")
    if m.protection_marker(root):
        raise ApmError("受保护项目请使用原保护库 health/recover，不能只复制项目内明文", status="unsupported",
                       code="PROTECTED_WORKFLOW_REQUIRED")
    state = source_state_summary(root)
    clean=bool(state["scan_ok"] and state.get("reviewed") and state.get("project") and not state["pending"] and not state["issues"])
    if not clean:
        if not allow_issues:
            raise ApmError("项目未通过完整性检查；保留原件，先运行 doctor/verify，确需紧急留档可加 --allow-issues",
                           status="incomplete", code="SOURCE_NOT_CLEAN", data={"source_state": state})
    entries = backup_entries(root)
    evidence_before=_memory_snapshot(root) if not clean else None
    if not entries:
        raise ApmError("没有可备份的项目记忆；请先 init 或保存进度", status="missing", code="EMPTY_MEMORY")
    temp = _private_temp_dir(parent, ".apm-backup-")
    try:
        manifest_entries = []
        for rel in entries:
            raw = m.rawfile(m.safe(root, rel))
            target = m.safe(temp, rel)
            m.native(target.parent).mkdir(parents=True, exist_ok=True)
            _atomic_write_new_file(target, raw)
            manifest_entries.append({"path": rel, "bytes": len(raw), "sha256": sha(raw)})
        manifest = {
            "schema": BACKUP_SCHEMA,
            "created_at": utcnow(),
            "app_version": VERSION,
            "source_project_id": state.get("project"),
            "source_head": state.get("head"),
            "scope": "memory-only: 工作区索引、历史存档与已识别旧档；不含业务原件、缓存、锁文件或保护库",
            "source_clean": clean,
            "entries": manifest_entries,
            "entry_count": len(manifest_entries),
        }
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
        _atomic_write_new_file(temp / BACKUP_MANIFEST, manifest_bytes)
        if clean:
            if source_state_summary(root)!=state or backup_entries(root)!=entries:
                raise ApmError("备份期间源记录发生变化，请重新备份",status="conflict",code="SOURCE_CHANGED")
            consistent_snapshot(temp,state["project"],state["head"])
        elif evidence_before!=_memory_snapshot(root) or evidence_before!={r["path"]:r["sha256"] for r in manifest_entries}:
            raise ApmError("紧急留档期间源文件发生变化",status="conflict",code="SOURCE_CHANGED")
        if m.native(destination).exists():
            raise ApmError("备份目标在写入期间出现，拒绝覆盖", status="conflict", code="DESTINATION_EXISTS")
        os.rename(m.native(temp), m.native(destination))
        # Read-back after publish; never report success from the write alone.
        verified = verify_backup(destination)
        if not verified["ok"]:
            raise ApmError("备份发布后回验失败，保留目标供核查，禁止当作可用备份", status="corrupted", code="BACKUP_VERIFY_FAILED")
        return {
            "destination": str(destination),
            "entry_count": len(entries),
            "manifest_sha256": sha(manifest_bytes),
            "source_head": state.get("head"),
            "source_project_id": state.get("project"),
            "verified": True,
            "source_clean": clean,
            "scope": manifest["scope"],
        }
    except Exception:
        # Only clean our private incomplete staging directory; never delete the destination.
        if m.native(temp).exists():
            import shutil
            shutil.rmtree(m.native(temp), ignore_errors=True)
        raise


def verify_backup(folder: Path) -> dict:
    folder = folder.expanduser()
    if not folder.is_absolute() or not m.native(folder).is_dir():
        return {"ok": False, "status": "missing", "error": "备份目录不存在"}
    manifest_path = folder / BACKUP_MANIFEST
    if not m.native(manifest_path).is_file() or m.linked(manifest_path):
        return {"ok": False, "status": "corrupted", "error": "缺少备份清单或清单不是普通文件"}
    try:
        manifest = m.load(m.rawfile(manifest_path))
        if not isinstance(manifest, dict) or manifest.get("schema") != BACKUP_SCHEMA:
            raise ValueError("unsupported backup manifest")
        entries = manifest.get("entries")
        if not isinstance(entries, list) or not entries or len(entries) != manifest.get("entry_count"):
            raise ValueError("entry count mismatch")
        seen = set()
        for row in entries:
            rel = row.get("path")
            if not isinstance(rel, str) or rel in seen:
                raise ValueError("duplicate or invalid entry path")
            if not (rel.startswith((m.INDEX+"/","历史存档/")) or
                    re.fullmatch(r"(?i)(?:001[_-]|H\d{3,}[_-]|待核号_)[^/]*\.(?:md|json|txt)",rel)):
                raise ValueError("unexpected path outside memory scope")
            seen.add(rel)
            target = m.safe(folder, rel)
            if not m.exists(target):
                raise ValueError("missing backup entry: " + rel)
            raw = m.rawfile(target)
            if len(raw) != row.get("bytes") or sha(raw) != row.get("sha256"):
                raise ValueError("backup entry hash mismatch: " + rel)
        listed = {row["path"] for row in entries}
        actual = set()
        for dirpath, dirs, files in os.walk(m.native(folder), followlinks=False, onerror=_raise_scan_error):
            cur = Path(dirpath)
            logical_cur = m.logical(cur)
            # os.walk skips symlinked dirs only partially on Windows junctions;
            # reject any injected link/reparse directory outright.
            for name in dirs:
                if m.linked(logical_cur / name):
                    raise ValueError("backup contains a linked directory: " + name)
            for name in files:
                full = cur / name
                rel = m.logical(full).relative_to(folder).as_posix()
                if rel == BACKUP_MANIFEST:
                    continue
                if m.linked(logical_cur / name):
                    raise ValueError("backup contains a linked file: " + rel)
                actual.add(rel)
        if actual != listed:
            raise ValueError("backup contains unlisted or missing files")
        if manifest.get("source_clean") is True:
            consistent_snapshot(folder,manifest.get("source_project_id"),manifest.get("source_head"))
        return {"ok": True, "status": "loaded", "entry_count": len(entries),
                "manifest_sha256": sha(m.rawfile(manifest_path)), "created_at": manifest.get("created_at"),
                "source_project_id": manifest.get("source_project_id"), "source_head": manifest.get("source_head"),
                "source_clean": manifest.get("source_clean"), "scope": manifest.get("scope")}
    except Exception as exc:
        return {"ok": False, "status": "corrupted",
                "error": str(exc) if isinstance(exc, ValueError) else (str(exc) if isinstance(exc, m.Stop) else type(exc).__name__)}


def restore_backup(backup: Path, destination: Path, *, dry_run: bool = False) -> dict:
    verified = verify_backup(backup)
    if not verified["ok"]:
        raise ApmError("备份校验失败：" + verified.get("error", "unknown"), status=verified.get("status", "corrupted"),
                       code="BACKUP_INVALID", data={"backup_check": verified})
    destination = destination.expanduser()
    if not destination.is_absolute() or ".." in destination.parts:
        raise ApmError("恢复目标须为不含 .. 的绝对路径", status="invalid", code="INVALID_DESTINATION")
    parent = destination.parent
    if not m.native(parent).exists() or not m.native(parent).is_dir():
        raise ApmError("恢复目标的父目录不存在", status="missing", code="MISSING_PARENT")
    if m.native(destination).exists():
        raise ApmError("恢复目标已存在，保留现场；请改用新的空目录", status="conflict", code="DESTINATION_EXISTS")
    dest_real = m.resolved(parent, strict=True) / destination.name
    backup_real = m.resolved(backup, strict=True)
    if dest_real == backup_real or backup_real in dest_real.parents:
        raise ApmError("恢复目标不能位于备份目录内部", status="invalid", code="DESTINATION_INSIDE_BACKUP")
    if dry_run:
        return {"backup_check": verified, "would_restore_to": str(destination), "dry_run": True}
    checked_manifest=m.rawfile(backup / BACKUP_MANIFEST)
    if sha(checked_manifest)!=verified["manifest_sha256"]:
        raise ApmError("备份清单已变化",status="conflict",code="SOURCE_CHANGED")
    manifest = m.load(checked_manifest)
    temp = _private_temp_dir(parent, ".apm-restore-")
    try:
        for row in manifest["entries"]:
            raw = m.rawfile(m.safe(backup, row["path"]))
            if sha(raw) != row["sha256"]:
                raise m.Stop("恢复时备份内容发生变化")
            target = m.safe(temp, row["path"])
            m.native(target.parent).mkdir(parents=True, exist_ok=True)
            _atomic_write_new_file(target, raw)
        if manifest.get("source_clean") is True:
            consistent_snapshot(temp,manifest.get("source_project_id"),manifest.get("source_head"))
        if m.native(destination).exists():
            raise ApmError("恢复目标在写入期间出现，拒绝覆盖", status="conflict", code="DESTINATION_EXISTS")
        os.rename(m.native(temp), m.native(destination))
        # Re-scan the restored tree. A memory snapshot may intentionally contain
        # incomplete state; report that faithfully rather than calling it loaded.
        try:
            s = m.scan(destination)
            state = state_status(s)
            verification = {"scan_ok": True, "project": s.get("project"), "records": len(s.get("records", [])),
                            "legacy": len(s.get("legacy", [])), "pending": len(s.get("pending", [])),
                            "issues": list(s.get("issues", []))}
        except Exception as exc:
            state = "corrupted"
            verification = {"scan_ok": False, "error": str(exc) if isinstance(exc, m.Stop) else type(exc).__name__}
        result = {"destination": str(destination), "entry_count": len(manifest["entries"]),
                  "backup_check": verified, "verification": verification, "restored_status": state}
        try:
            ident = read_identity(destination)
            if ident and ident.get("git", {}).get("available"):
                # Additive hint only: the copy needs its original Git work tree.
                result["restored_from_git"] = True
        except (OSError, m.Stop, ValueError, TypeError):
            pass
        return result
    except Exception:
        if m.native(temp).exists():
            import shutil
            shutil.rmtree(m.native(temp), ignore_errors=True)
        raise


def git_tracked_memory(root: Path) -> dict:
    inside = _git_text(root, "rev-parse", "--is-inside-work-tree")
    if inside != "true":
        return {"checked": True, "repository": False, "tracked_count": 0, "tracked": False}
    proc = _git(root, "ls-files", "-z", "--", m.INDEX, "历史存档", "001*.md", "H*.md", "V2.0*.md")
    if proc is None or proc.returncode != 0:
        return {"checked": False, "repository": True, "tracked_count": None, "tracked": None,
                "note": "git ls-files 未成功，未确认是否被跟踪"}
    names = [x.decode("utf-8", "replace") for x in proc.stdout.split(b"\0") if x]
    return {"checked": True, "repository": True, "tracked_count": len(names), "tracked": bool(names)}


def layer_sizes(s: dict) -> dict:
    history_records = wf.history(s)
    latest = wf.latest(s)
    l0 = []
    for d in history_records:
        for r in d["data"].get("rules", []):
            if r["scope"] == "project":
                l0.append({"record": wf.ref(d), **r})
    l1 = [record_summary(d) for d in latest.values()]
    l2 = [{"record": wf.ref(d), "rules": d["data"].get("rules", [])} for d in history_records
          if d["data"].get("rules") and d["id"] != latest.get(d["data"]["task"], {}).get("id")]
    l3 = [{"record": wf.ref(d), "task": d["data"]["task"], "time": d.get("time")} for d in history_records
          if d["id"] != latest.get(d["data"]["task"], {}).get("id")]
    return {
        "definition": {
            "L0": "项目级核心规则与约束（从已核验日志投影）",
            "L1": "每个任务最新已核验工作快照",
            "L2": "任务级决策/规则与检索补充（按需）",
            "L3": "历史记录索引（默认零加载）",
        },
        "utf8_bytes": {"L0": len(canonical(l0)), "L1": len(canonical(l1)), "L2": len(canonical(l2)), "L3": len(canonical(l3))},
        "heuristic_byte_budgets": {"L0": 2000, "L1": 4000, "L2": 8000, "L3": 0},
        "note": "UTF-8 字节为真实序列化长度，不是模型 token；L2 在检索时才加载，L3 默认不加载。",
        "counts": {"l0": len(l0), "l1_tasks": len(l1), "l2_records": len(l2), "l3_records": len(l3)},
    }


def status_checks(root: Path, s: dict | None, error: str | None = None) -> tuple[list[dict], dict]:
    import shutil
    checks: list[dict] = []
    details: dict = {}
    if s is None:
        checks.append({"id": "structure", "status": "fail", "category": "user_confirm",
                       "detail": error or "无法读取项目记忆结构", "safe_auto_repair": False})
        return checks, details
    try:
        workspace_ctx=workspace_context(root,s)
        scoped=branch_state(root,s,workspace_ctx,False)
        conflicts=scoped.get("_workspace_ambiguous",[])
        if conflicts:
            details["workspace_conflicts"]=conflicts
            checks.append(dict(id="workspace_identity",status="fail",category="user_confirm",
                               detail="工作区归属不明，已隐藏业务内容",safe_auto_repair=False))
            return checks,details
    except Exception as exc:
        details["workspace_error"]=str(exc) if isinstance(exc,(m.Stop,ApmError)) else type(exc).__name__
        checks.append(dict(id="workspace_identity",status="fail",category="user_confirm",
                           detail="无法核对 Git 身份",safe_auto_repair=False))
        return checks,details
    try:
        q = wf.quality(root, scoped)
        details["quality"] = q
        details["overview"] = wf.overview(root, scoped)
    except Exception as exc:
        checks.append({"id": "structure", "status": "fail", "category": "user_confirm",
                       "detail": "结构可读取但语义核验失败：" + (str(exc) if isinstance(exc, m.Stop) else type(exc).__name__),
                       "safe_auto_repair": False})
        return checks, details
    v = details["overview"]
    issues = list(s.get("issues", [])) + list(v.get("issues", []))
    details["workspace_conflicts"]=[]
    checks.append(dict(id="workspace_identity",status="pass",category="user_confirm",
                       detail="当前工作区已核对",safe_auto_repair=False))
    checks.append({"id": "necessary_files", "status": "pass" if (s.get("project") or s.get("records") or s.get("legacy")) else "missing",
                   "category": "user_confirm", "detail": "项目身份/历史可读取" if s.get("project") else "尚无已确认的项目身份",
                   "safe_auto_repair": False})
    checks.append({"id": "structure", "status": "pass" if not s.get("issues") and not s.get("pending") else "fail",
                   "category": "user_confirm", "detail": "记录、链、回执结构：" + ("未见异常" if not s.get("issues") else "；".join(s["issues"][:3])),
                   "safe_auto_repair": False})
    fmt = "4-container" if s.get("packed") else (f"{m.FORMAT}" if s.get("project") or s.get("records") else "none")
    checks.append({"id": "data_version", "status": "pass" if s.get("project") or s.get("records") or s.get("legacy") else "missing",
                   "category": "report_only", "detail": f"读取器 {m.SKILL}，格式 {fmt}；更高未知版本会被拒绝",
                   "safe_auto_repair": False})
    repeated = q.get("repeated_states", 0)
    checks.append({"id": "duplicates", "status": "warn" if repeated else "pass", "category": "user_confirm",
                   "detail": f"重复断点状态 {repeated} 条（仅报告，不自动删除）", "safe_auto_repair": False})
    checks.append({"id": "conflicts", "status": "warn" if v.get("conflicts") or any("冲突" in x for x in issues) else "pass",
                   "category": "user_confirm", "detail": f"未解决冲突 {len(v.get('conflicts', []))} 项",
                   "safe_auto_repair": False})
    findings = q.get("findings", [])
    checks.append({"id": "stale_or_unverified", "status": "warn" if findings else "pass", "category": "user_confirm",
                   "detail": f"需复核任务 {len(findings)} 项（含过期/缺验收/文件变动/完成依据不足）",
                   "safe_auto_repair": False})
    privacy = q.get("privacy", [])
    checks.append({"id": "sensitive_content", "status": "warn" if privacy else "pass", "category": "report_only",
                   "detail": f"疑似敏感线索 {len(privacy)} 组；模式检测不能证明匿名或合规",
                   "safe_auto_repair": False})
    layers = layer_sizes(scoped)
    details["layers"] = layers
    over = [k for k, vbyte in layers["utf8_bytes"].items() if layers["heuristic_byte_budgets"][k] and vbyte > layers["heuristic_byte_budgets"][k]]
    checks.append({"id": "context_budget", "status": "warn" if over else "pass", "category": "report_only",
                   "detail": f"UTF-8 字节 L0/L1/L2/L3={layers['utf8_bytes']['L0']}/{layers['utf8_bytes']['L1']}/{layers['utf8_bytes']['L2']}/{layers['utf8_bytes']['L3']}"
                             + ("；超出字节预算：" + ",".join(over) if over else "") + "；非 token 计量",
                   "safe_auto_repair": False})
    checks.append({"id": "references_and_files", "status": "warn" if v.get("review_required") or any("变动" in x for x in issues) else "pass",
                   "category": "user_confirm", "detail": f"需重新核对的登记文件/依赖 {len(v.get('review_required', {}))} 项",
                   "safe_auto_repair": False})
    ident = read_identity(root)
    id_issue = None
    if ident is None:
        id_issue = "未建立 v3 身份侧车（原版 2.x 项目仍可读；migrate 可生成副本）"
    elif s.get("project") and ident.get("project_id") != s.get("project"):
        id_issue = "v3 身份文件与日志项目 ID 不一致，停止合并/迁移"
    else:
        cur = workspace_ctx
        if cur and cur["available"] and "repo_root_id" not in cur:
            top=_git_text(root,"rev-parse","--show-toplevel")
            cur=dict(cur,repo_root_id=sha(normalize_key(str(Path(top).resolve())).encode())) if top else None
        if cur is None:
            id_issue = "Git 工作区身份不可核对；不自动合并或迁移"
        elif ident.get("root_id") != sha(normalize_key(str(root)).encode("utf-8")):
            id_issue = "项目路径与初始化时不同（移动或复制歧义）；不自动合并"
        elif ident.get("git", {}).get("repo_root_id") != cur.get("repo_root_id"):
            id_issue = "Git 仓库标识与初始化时不同（移动/复制）；不自动合并"
    checks.append({"id": "project_identity", "status": "warn" if id_issue else "pass", "category": "user_confirm",
                   "detail": id_issue or "项目 ID、路径与 Git 仓库标识一致（分支切换不算身份迁移）",
                   "safe_auto_repair": False})
    if s.get("packed"):
        try:
            doc, key = m.archive.manifest(root)
            db_path = m.safe(root, m.archive.DB)
            stamp_path = m.safe(root, m.archive.STAMP)
            idx_ok = False
            idx_note = "只读索引缺失；可降级全量读取，必要且获授权后运行 archive.py reindex"
            if m.exists(db_path) and m.exists(stamp_path):
                raw_db = m.rawfile(db_path)
                if m.load(m.rawfile(stamp_path)) == [key, m.sha(raw_db)]:
                    idx_ok = True
                    idx_note = "只读索引存在且摘要匹配；索引损坏时仍会降级全量读取，必要且获授权后运行 archive.py reindex"
                else:
                    idx_note = "只读索引与摘要不匹配（已降级全量读取）；获授权后可运行 archive.py reindex"
            checks.append({"id": "index", "status": "pass" if idx_ok else "warn", "category": "system",
                           "detail": idx_note, "safe_auto_repair": True if not idx_ok else False})
        except Exception as exc:
            checks.append({"id": "index", "status": "warn", "category": "system",
                           "detail": "分段索引不可用：" + (str(exc) if isinstance(exc, m.Stop) else type(exc).__name__),
                           "safe_auto_repair": False})
    else:
        checks.append({"id": "index", "status": "pass", "category": "system", "detail": "散档模式无需独立索引",
                       "safe_auto_repair": False})
    unfinished = bool(s.get("pending")) or m.exists(m.safe(root, m.archive.INIT))
    checks.append({"id": "unfinished_transaction", "status": "warn" if unfinished else "pass", "category": "user_confirm",
                   "detail": "存在缺回执/初始化中状态，先核对原请求" if unfinished else "未见未完成事务",
                   "safe_auto_repair": False})
    checks.append({"id": "permissions_and_dependencies", "status": "pass", "category": "report_only",
                       "detail": f"Python {sys.version_info.major}.{sys.version_info.minor}，标准库完整；git={'可用' if shutil.which('git') else '不可用（降级）'}",
                   "safe_auto_repair": False})
    tracked = git_tracked_memory(root)
    checks.append({"id": "git_tracking", "status": "warn" if tracked.get("tracked") else ("pass" if tracked.get("checked") else "unknown"),
                   "category": "user_confirm" if tracked.get("tracked") else "report_only",
                   "detail": (f"已跟踪私有记忆 {tracked.get('tracked_count')} 个路径；未自动修改 Git" if tracked.get("tracked")
                              else ("未发现记忆被当前 Git 仓库跟踪" if tracked.get("checked") else tracked.get("note", "未确认"))),
                   "safe_auto_repair": False})
    checks.append({"id": "backup", "status": "unknown", "category": "report_only",
                   "detail": "未提供 --backup，未核验备份", "safe_auto_repair": False})
    details["issues"] = issues
    details["tracked"] = tracked
    m.need(_workspace_same(root,workspace_ctx),"诊断期间分支发生变化")
    return checks, details


def run_legacy(root: Path, action: str, *, payload: dict | None = None, extra: list[str] | None = None) -> dict:
    import subprocess
    cmd = [sys.executable, "-B", "-X", "utf8", str(Path(m.__file__).resolve()), action, "--project", str(root)]
    if extra:
        cmd.extend(extra)
    proc = subprocess.run(cmd, input=m.encode(payload) if payload is not None else None,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=125)
    text = proc.stdout.decode("utf-8", "replace").strip().splitlines()
    parsed = None
    if text:
        try:
            parsed = m.load(text[-1])
        except Exception:
            parsed = None
    if proc.returncode != 0:
        msg = parsed.get("error") if isinstance(parsed, dict) else (parsed if isinstance(parsed, str) else "")
        if not msg:
            msg = proc.stderr.decode("utf-8", "replace").strip()[:500] or "原版核心返回失败"
        if str(msg).startswith("PermissionError"):
            raise PermissionError(str(msg))
        if str(msg).startswith("FileNotFoundError"):
            raise FileNotFoundError(str(msg))
        raise m.Stop(msg)
    if parsed is None:
        raise m.Stop("原版核心未返回可解析的 JSON")
    return parsed


def _json_payload(path_or_dash: str) -> dict:
    if path_or_dash == "-":
        raw = sys.stdin.buffer.read()
        if not raw:
            raise ApmError("需要从标准输入提供 JSON 请求", status="invalid", code="MISSING_REQUEST_JSON")
    else:
        p = Path(path_or_dash)
        if not p.is_absolute():
            p = Path.cwd() / p
        if not m.native(p).is_file():
            raise ApmError("请求文件不存在", status="missing", code="REQUEST_FILE_NOT_FOUND")
        raw = m.rawfile(p)
    try:
        payload = m.load(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise ApmError("请求不是严格 JSON：" + (str(exc) if isinstance(exc, m.Stop) else type(exc).__name__),
                       status="invalid", code="INVALID_REQUEST_JSON") from exc
    if not isinstance(payload, dict):
        raise ApmError("请求 JSON 顶层须为对象", status="invalid", code="INVALID_REQUEST_JSON")
    return payload


def cmd_checkpoint(args, operation: str, req=None) -> tuple[dict, int]:
    root = root_for(args.project)
    req = dict(req) if req is not None else _json_payload(args.req_json)
    for field in ("base","request","task"):
        if field in req and not m.valid_text(req[field]):
            raise ApmError("保存凭据和任务标识必须是非空文本",code="INVALID_FIELD")
    if args.task:
        if "task" in req and req["task"] != args.task:
            raise ApmError("命令行与请求中的 task 不一致",status="conflict",code="TASK_MISMATCH")
        req["task"]=args.task
    s = read_state(root)
    ctx = workspace_context(root,s,with_refs=True)
    conflicts = wf.workspace_conflicts(s,ctx,all_branches=False)
    if conflicts:
        raise workspace_ambiguity_error(conflicts)
    workspace = current_workspace(root,ctx)
    details = req.get("details", {})
    if not isinstance(details, dict):
        raise ApmError("details 必须为对象", status="invalid", code="INVALID_DETAILS")
    details = dict(details)
    previous_tag = details.get("v3_workspace")
    if "v3_workspace" in details and not wf.workspace_block_ok(previous_tag):
        raise ApmError("工作区标记无效",code="INVALID_WORKSPACE")
    if isinstance(previous_tag, dict):
        previous_group=wf.workspace_group({"data":{"details":{"v3_workspace":previous_tag}}},ctx)
        if previous_group not in (None,ctx.get("group")):
            raise ApmError("请求标记的分支/工作区与当前不同；切换分支后请重新 resume 并生成新的保存请求",
                           status="conflict", code="WORKSPACE_MISMATCH")
    details["v3_workspace"] = workspace
    req["details"] = details
    ident=require_identity(root,s)
    if ident and ident.get("git",{}).get("available") and ctx["kind"]=="nogit":
        raise ApmError("原项目使用 Git，当前无法确认分支。请在原工作树及可用 Git 环境中重试。",status="conflict",code="WORKSPACE_UNAVAILABLE")
    if not req.get("request"):
        req["request"] = m.new_id()
    original=m.find_request(s,req["request"])
    if original and wf.workspace_group(original,ctx) not in (None,ctx.get("group")):
        raise ApmError("此请求属于另一工作区或存在身份歧义",status="conflict",code="WORKSPACE_MISMATCH")
    raw_base=original["data"]["base"] if original else s["base"]
    if original and wf.workspace_block_identity(wf.workspace_block(original))==ctx["group"]:
        # Original compatibility label may be different after a tag was added or removed.
        details["v3_workspace"]=wf.workspace_block(original)
    if "base" in req and req["base"]!=public_base(ctx,raw_base):
        raise ApmError("读取后分支或进度已变，请重新恢复再合并",status="conflict",code="STALE_WORKSPACE")
    req["base"]=raw_base
    if original and not req.get("task"):
        req["task"]=original["data"]["task"]
    if not req.get("task"):
        view, _ = concise_view(root, s, workspace=ctx, all_branches=False)
        if view.get("selected"):
            req["task"] = view["selected"]
        else:
            raise ApmError("缺少 task，且当前分支没有可沿用的焦点任务", status="invalid", code="MISSING_TASK")
    guard=write_guard(root,ctx,ident)
    try:
        result=m.quick_save(root,req,write=not args.dry_run,brief=True,
                            delta=operation=="delta-save",auto=True,generated=False,
                            workspace=ctx,workspace_check=None if args.dry_run else guard)
    except Exception as exc:
        if not args.dry_run and not original:
            # An exception after the commit point must not be presented as a clean refusal.
            try:
                latest=read_state(root)
                saved=m.find_request(latest,req["request"])
            except Exception:
                saved=None
                out,rc=fail(operation,exc)
                out.update(changed=None,data={"request":req["request"],"write_state":"unknown"})
                return out,rc
            if saved and saved["data"]["base"]==raw_base:
                return envelope(operation,status="recovery_required",ok=False,changed=True,
                                data={"request":req["request"],"id":saved["id"],"number":saved["n"],
                                      "write_state":"needs_verification"},
                                next_action="请求已落盘，需核对原回执及 verify。不要生成新请求重试。"),2
        raise
    skipped = bool(result.get("skipped"))
    if args.dry_run:
        guard()
        result["base"]=public_base(ctx,raw_base)
        return envelope(operation, status="loaded", ok=True, changed=False, data=result,
                        next_action="dry-run 未写入；核对后去掉 --dry-run 再保存。"), 0
    changed=bool(result.get("id") and result.get("result")!="原请求已核验，未重复写入")
    try:
        guard()
    except Exception as exc:
        out,rc=fail(operation,exc)
        out.update(changed=changed,data={k:result[k] for k in ("request","id","number") if k in result},
                   next_action="核对原分支和回执，勿重复提交。")
        out["data"]["write_state"]="committed" if changed else "unchanged"
        return out,rc
    if "base" in result:
        result["base"]=public_base(ctx,result["base"])
    fresh_workspace=display_workspace(root,ctx)
    result["workspace"]=fresh_workspace
    if skipped:
        return envelope(operation, status="loaded", ok=True, changed=False, data=result,
                        next_action="断点与当前有效记录相同，未重复写入；继续当前任务即可。"), 0
    ok = bool(result.get("id"))
    reused = bool(ok and result.get("result") == "原请求已核验，未重复写入")
    data = dict(result)
    data["workspace"] = fresh_workspace
    if ok and (result.get("artifact_changes") or data.get("changed_since")):
        return envelope(operation, status="conflict", ok=False, changed=not reused, data=data,
                        next_action="记录已写入，但登记文件在取证后发生变化；先核对原件、回执和 verify，不要把旧指纹当成当前事实。"), 2
    return envelope(operation, status="loaded" if ok else "recovery_required", ok=ok,
                    changed=bool(ok and not reused), data=data,
                    next_action=("原请求已核验，未重复写入。" if reused else
                                 (None if ok else "核对原请求和回执，勿盲目重试。"))), 0 if ok else 2


def _attach_perf(out,stats,explain):
    if explain:
        out["performance"]=stats
    return out

def _source(root,folder,ctx):
    if folder and not ctx.get("ambiguous_tags"):
        import fastread
        try:
            snap=fastread.Snapshot(root,folder,workspace=ctx)
            return snap.projected(),snap,"verified-index"
        except (OSError,m.Stop,KeyError,ValueError,TypeError,IndexError,fastread.ac.Unsupported):
            # The authoritative scan runs outside the catch. Never treat a
            # rejected index as permission to return stale data.
            pass
    return read_state(root),None,("full-fallback" if folder else "full")

def _read_args(item):
    from types import SimpleNamespace
    if not isinstance(item,dict) or item.get("op") not in ("resume","status","search"):
        raise ApmError("批量仅接受 resume、status 或 search",code="BAD_BATCH_ITEM")
    action=item["op"]
    allowed={"op","task","all_branches"}|({"query","start","limit"} if action=="search" else {"full","brief"})
    task=item.get("task")
    start,limit=item.get("start",1),item.get("limit",20)
    if (set(item)-allowed or task is not None and (not isinstance(task,str) or not m.ID.fullmatch(task))
            or type(item.get("all_branches",False)) is not bool or type(item.get("full",False)) is not bool
            or type(item.get("brief",False)) is not bool
            or type(start) is not int or start<1 or type(limit) is not int or not 1<=limit<=500):
        raise ApmError("批量任务、分页或选项无效",code="BAD_BATCH_ITEM")
    if action=="search":
        if not isinstance(item.get("query"),str):
            raise ApmError("检索词须为文本",code="BAD_QUERY")
        wf.c.keywords(item["query"])
    return SimpleNamespace(operation=action,task=task,all_branches=item.get("all_branches",False),
                          full=item.get("full",False),brief=item.get("brief",False),
                          query=item.get("query"),start=start,limit=limit,
                          section=None,for_version=None)

def _read_group(root,args):
    batch=args.operation=="read-batch"
    if batch:
        raw=sys.stdin.buffer.read(262145)
        if len(raw)>262144:
            raise ApmError("批量请求超过 256 KiB",code="BAD_BATCH")
        items=m.load(raw.decode("utf-8-sig"))
        if not isinstance(items,list) or not 1<=len(items)<=256:
            raise ApmError("请输入 1 到 256 条只读查询的 JSON 数组",code="BAD_BATCH")
        jobs=[_read_args(x) for x in items]
    else:
        jobs=[args]
    t=time.perf_counter()
    ident=read_identity(root)
    if args.cache_dir:
        # Index namespace includes the branch/tag topology that resolves old labels.
        ctx=workspace_context(root,with_refs=True)
        state,snap,route=_source(root,args.cache_dir,ctx)
    else:
        state=read_state(root)
        ctx=workspace_context(root,state,with_refs=batch)
        snap=None; route="full"
    loaded=time.perf_counter()
    require_identity(root,state)
    if batch:
        conflicts={}
        for ab in sorted({bool(job.all_branches) for job in jobs}):
            for item in wf.workspace_conflicts(state,ctx,all_branches=ab):
                conflicts[item['record']]=item
        if conflicts:
            raise workspace_ambiguity_error([conflicts[key] for key in sorted(conflicts)])
    results=[]
    projections={}
    for job in jobs:
        if job.operation in ("status","resume"):
            output,rc=operations_summary(job.operation,root,job.task,job.all_branches,job.full,
                                         snapshot=state,location=ctx,fast=snap,brief=bool(getattr(job,"brief",False)))
        else:
            if not 1<=job.limit<=500 or job.start<1:
                raise ApmError("分页超界",status="invalid",code="INVALID_PAGE")
            if job.all_branches not in projections:
                filtered=branch_state(root,state,ctx,job.all_branches)
                if filtered.get('_workspace_ambiguous'):
                    raise workspace_ambiguity_error(filtered['_workspace_ambiguous'])
                projections[job.all_branches]=(filtered,{wf.ref(x) for x in wf.latest(filtered).values()})
            filtered,latest=projections[job.all_branches]
            data=snap.search(job,ctx.get("group")) if snap is not None else wf.c.search(filtered,job)
            for row in data.get("items",[]):
                row["historical"]=job.all_branches or row.get("record") not in latest or row.get("field")=="rules"
            output,rc=search_result(data)
        results.append(output)
    if batch:
        # One consistent log and branch for the entire group. No partial
        # output if the source or the protection marker changed.
        # All checks run before releasing any item. Recheck HEAD last, after the segment scan.
        if state.get("packed"):
            doc,key=m.archive.manifest(root)
            m.need(key==state["packed"],"批量期间提交发生变化")
            m.archive.verify_parts(root,doc)
            current=m.scan_loose(root,container=True)
            m.need(not current["records"] and not current["pending"] and
                   current["legacy_digest"]==state["legacy_digest"] and
                   current["warnings"]==state.get("warnings",[]) and
                   current["issues"]==state.get("issues",[]) and
                   m.archive.manifest(root)[1]==key,"批量期间项目发生变化")
        else:
            again=m.scan(root)
            m.need(again["base"]==state["base"] and again["issues"]==state["issues"]
                   and again["warnings"]==state.get("warnings",[]),"批量期间项目发生变化")
        assert_snapshot(root,state,ctx,ident)
        ok=all(x["ok"] for x in results)
        output=envelope("read-batch",status="loaded" if ok else "incomplete",ok=ok,changed=False,
                        data={"items":results,"count":len(results),"base":public_base(ctx,state["base"])})
        rc=0 if ok else 2
    else:
        assert_snapshot(root,state,ctx,ident)
    stats=dict(route=route,items=len(jobs),source_ms=round((loaded-t)*1000,3),
               records_checked=state.get("_count",len(state["records"])),
               search_candidates=snap.examined if snap else None,
               records_decoded=len(snap.memo) if snap else len(state["records"]),
               elapsed_ms=round((time.perf_counter()-t)*1000,3))
    return _attach_perf(output,stats,args.explain),rc


def search_result(data):
    data["note"]="检索含历史。historical=true 的片段不可直接作为当前决定；当前规则用 resume --full 核对。"
    total = int(data.get("total", 0))
    return envelope("search", status="loaded" if total else "missing", ok=True, changed=False, data=data,
                    next_action=None if total else "未找到匹配的已核验记录；可换关键词、去掉 task 限制，或查看 timeline。"), 0


def cmd_doctor(args) -> tuple[dict, int]:
    root = root_for(args.project)
    warnings = []
    backup_check = None
    if args.backup:
        backup_check = verify_backup(Path(args.backup))
    try:
        s = read_state(root)
        state_error = None
    except Exception as exc:
        s = None
        state_error = str(exc) if isinstance(exc, m.Stop) else type(exc).__name__
    checks, details = status_checks(root, s, state_error)
    if backup_check is not None:
        backup_check=compare_backup(backup_check,(s or {}).get("project"))
        for item in checks:
            if item["id"] == "backup":
                item.update(status="pass" if backup_check.get("ok") else "fail",
                            detail=("备份清单与全部文件哈希通过" if backup_check.get("ok") else "备份不可用：" + backup_check.get("error", "unknown")),
                            category="user_confirm")
        details["backup"] = backup_check
    if s is None:
        status = "corrupted" if state_error and any(x in str(state_error) for x in ("格式", "损坏", "不合规")) else "incomplete"
        all_issues = [state_error or "项目状态不可读"]
        healthy = False
    else:
        all_issues = details.get("issues", [])
        if state_status(s) == "missing":
            status = "missing"
        elif any("冲突" in str(x) for x in all_issues):
            status = "conflict"
        elif details.get("workspace_conflicts") or details.get("workspace_error"):
            status = "conflict"
            all_issues = list(all_issues) + ["工作区身份存在歧义或无法核对 Git 分支"]
            healthy = False
        elif all_issues or any(c["status"] in {"warn", "fail"} for c in checks if c["category"] == "user_confirm"):
            status = "incomplete"
        else:
            status = "loaded"
        healthy = (status == "loaded"
                   and not details.get("workspace_conflicts") and not details.get("workspace_error")
                   and not any(c["status"] == "warn" for c in checks if c["id"] in {"conflicts", "sensitive_content", "git_tracking"}))
    data = {
        "healthy": healthy,
        "project_id": s.get("project") if s else None,
        "storage": "segments+format3" if s and s.get("packed") else "format3" if s else None,
        "records": len(s.get("records", [])) if s else 0,
        "legacy_count": len(s.get("legacy", [])) if s else 0,
        "pending": len(s.get("pending", [])) if s else 0,
        "checks": checks,
        "warnings": warnings,
        "layers": details.get("layers"),
        "workspace_conflicts": details.get("workspace_conflicts", []),
    }
    if details.get("workspace_error"):
        data["workspace_error"]=details["workspace_error"]
    findings = (details.get("quality") or {}).get("findings", [])
    data["findings"] = [{"task": x.get("task"), "record": x.get("record"), "review": x.get("review")} for x in findings[:50]]
    data["privacy"] = (details.get("quality") or {}).get("privacy", [])
    data["next_actions"] = [
        ("暂停写入和交接；只读核对工作区身份候选，保留原标签和回执" if details.get("workspace_conflicts") or details.get("workspace_error") else
         "先备份并核对原请求/回执" if s and (s.get("pending") or s.get("issues")) else
        ("保存一次工作进度后即可恢复" if status == "missing" else
         ("逐项核对 conflicts/findings/privacy；doctor 不会自动删除或改写" if checks else "无需操作")))
    ]
    return envelope("doctor", status=status, ok=True, changed=False, data=data, warnings=warnings,
                    next_action=data["next_actions"][0]), 0


def cmd_init(args) -> tuple[dict, int]:
    root = root_for(args.project)
    # A crash between writing commit.json and project.json leaves
    # initializing.json behind; read_state() cannot parse that half state, so
    # detect and finish the interrupted initialization before reading state.
    if (m.exists(m.safe(root, m.archive.INIT)) and not m.exists(m.safe(root, m.META))
            and not list(m.walk(root))):
        plan = m.load(m.archive.get(root, m.archive.INIT))
        m.need(isinstance(plan, dict) and plan.get("operation") == "init", "请重试原初始化命令")
        ctx = workspace_context(root, with_refs=True)
        ident = identity_document(root, "")
        if args.dry_run:
            return envelope("init", status="missing", ok=True, changed=False,
                            data={"would_finish_initialization": True, "dry_run": True, "project": str(root)},
                            next_action="去掉 --dry-run 后继续完成中断的初始化。"), 0
        with m.lock(root):
            if (not m.exists(m.safe(root, m.META)) and m.exists(m.safe(root, m.archive.INIT))
                    and not list(m.walk(root))):
                m.need(_workspace_same(root, ctx), "初始化期间分支发生变化")
                before_meta = m.exists(m.safe(root, m.META))
                before_ident = m.exists(m.safe(root, IDENTITY_REL))
                before_seal = m.exists(m.safe(root, m.archive.SEAL))
                try:
                    state = m.archive.init_empty(root, "init")
                    ident["project_id"] = state["project"]
                    m.create(root, IDENTITY_REL, m.encode(ident))
                    m.protocol_copy(root)
                except Exception as exc:
                    out, rc = fail("init", exc)
                    out["changed"] = (
                        m.exists(m.safe(root, m.META)) != before_meta
                        or m.exists(m.safe(root, IDENTITY_REL)) != before_ident
                        or m.exists(m.safe(root, m.archive.SEAL)) != before_seal
                        or not m.exists(m.safe(root, m.archive.INIT))
                    )
                    if out["changed"]:
                        out["next_action"] = "初始化未完成，先 verify 并核对身份文件，勿清空现有目录。"
                    return out, rc
                return envelope("init", status="loaded", ok=True, changed=True,
                                data={"already_initialized": False, "finished_initialization": True,
                                      "project_id": state["project"], "records": 0,
                                      "storage": "segments+format3", "v3_identity": True,
                                      "identity": {k: ident[k] for k in ("schema", "root_id", "non_git_marker")}},
                                next_action="用 checkpoint 保存第一份进度；默认读取只加载 L0 与 L1。"), 0
    s = read_state(root)
    used = bool(s.get("project") or s.get("records") or s.get("legacy"))
    if used:
        ident = require_identity(root,s)
        if not ident and s.get("packed") and not s["records"] and not s["legacy"]:
            if args.dry_run:
                return envelope("init",data={"would_finish_initialization":True}),0
            doc=identity_document(root,s["project"])
            with m.lock(root):
                fresh=read_state(root)
                m.need(s["base"]==fresh["base"] and not read_identity(root),"初始化状态发生变化")
                if m.exists(m.safe(root,m.archive.INIT)):
                    m.archive.finish_init(root,"init")
                m.create(root,IDENTITY_REL,m.encode(doc))
                m.protocol_copy(root)
            return envelope("init",changed=True,data={"v3_identity":True,"project_id":s["project"]}),0
        return envelope("init", status="loaded", ok=True, changed=False,
                        data={"already_initialized": True, "project_id": s.get("project"),
                              "records": len(s.get("records", [])), "legacy_count": len(s.get("legacy", [])),
                              "v3_identity": bool(ident)},
                        next_action=("可直接 resume 或 checkpoint；旧项目升级请用 migrate --destination NEW --apply"
                                     if not ident else "可直接 resume 或 checkpoint。")), 0
    # Validate repository access before creating any state; a failed identity
    # inspection must not leave a half-initialized project behind.
    ctx=workspace_context(root,with_refs=True)
    ident=identity_document(root,"")
    if args.dry_run:
        return envelope("init", status="missing", ok=True, changed=False,
                        data={"already_initialized": False, "dry_run": True, "project": str(root)},
                        next_action="去掉 --dry-run 后初始化。"), 0
    with m.lock(root):
        s = read_state(root)
        if s.get("project") or s.get("records") or s.get("legacy"):
            return envelope("init", status="loaded", ok=True, changed=False,
                            data={"already_initialized": True, "project_id": s.get("project")}), 0
        m.need(_workspace_same(root,ctx),"初始化期间分支发生变化")
        try:
            state = m.archive.init_empty(root, "init")
            project = state["project"]
            ident["project_id"]=project
            m.create(root, IDENTITY_REL, m.encode(ident))
            m.protocol_copy(root)
        except Exception as exc:
            out,rc=fail("init",exc)
            out["changed"]=bool(m.exists(m.safe(root,m.META)) or m.exists(m.safe(root,m.archive.INIT)))
            if out["changed"]:
                out["next_action"]="初始化未完成，先 verify 并核对身份文件，勿清空现有目录。"
            return out,rc
    return envelope("init", status="loaded", ok=True, changed=True,
                    data={"already_initialized": False, "project_id": project, "records": 0,
                          "storage": "segments+format3", "v3_identity": True,
                          "identity": {k: ident[k] for k in ("schema", "root_id", "non_git_marker")}},
                    next_action="用 checkpoint 保存第一份进度；默认读取只加载 L0 与 L1。"), 0


def cmd_handoff(args) -> tuple[dict, int]:
    root = root_for(args.project)
    s = read_state(root)
    ctx = workspace_context(root,s)
    ident=require_identity(root,s)
    wspace = display_workspace(root,ctx)
    _view, data = concise_view(root, s, workspace=ctx, all_branches=args.all_branches, task=args.task)
    if data.get("workspace_conflicts"):
        return envelope("handoff",status="conflict",ok=False,changed=False,
                        data={"workspace_conflicts":data["workspace_conflicts"],"workspace":wspace},
                        next_action="工作区身份存在歧义；已暂停正式交接。只读核对候选记录与完整引用，不要改写旧标签。"),2
    if not data.get("current"):
        return envelope("handoff", status="missing", ok=False, changed=False, data=data,
                        next_action="没有可交接的已核验当前任务；先恢复或保存进度。"), 2
    require_identity(root,s)
    gate=view_gate(s,data)
    if gate!="loaded":
        return envelope("handoff",status=gate,ok=False,changed=False,data=data,
                        next_action="先核对历史、文件与约束冲突，暂停交接。"),2
    def guard():
        assert_snapshot(root,s,ctx,ident)
        if _view.get("selected_record"):
            m.need(not m.checks(root,_view["selected_record"]["files"]),"交接期间文件发生变化")
    data["handoff_files"]=list(_view["selected_record"]["files"])
    raw_record=(_view.get("selected_record") or {}).get("data",{})
    data["awaiting_user"]=bool(raw_record.get("status") in ACTIVE_STATUSES
                               and wf.awaiting_user(raw_record.get("next")))
    # handoff_markdown() stays right before the guard: tests hook it to switch
    # branches mid-handoff. The single guard() below covers the no-output path
    # (the earlier unconditional second call was a pure duplicate).
    text = handoff_markdown(data)
    if args.output:
        out = Path(args.output).expanduser()
        if not out.is_absolute() or ".." in out.parts:
            raise ApmError("交接输出须为绝对路径", status="invalid", code="INVALID_OUTPUT")
        if not m.native(out.parent).exists() or not m.native(out.parent).is_dir():
            raise ApmError("交接输出的父目录不存在", status="missing", code="MISSING_PARENT")
        index_dir = m.resolved(root / m.INDEX, strict=False)
        out_parent = m.resolved(out.parent, strict=True)
        if out_parent == index_dir or index_dir in out_parent.parents or out == index_dir:
            raise ApmError("交接输出不得位于 工作区索引/ 内部，避免污染记忆目录", status="invalid",
                           code="OUTPUT_INSIDE_INDEX")
        if m.native(out).exists():
            raise ApmError("交接输出已存在，拒绝覆盖", status="conflict", code="DESTINATION_EXISTS")
        if args.dry_run:
            data["would_write"]=str(out)
            changed=False
        else:
            _write_new_atomic(out, text.encode("utf-8"),guard=guard)
            changed = True
            data["output"] = str(out)
    else:
        changed = False
    if args.dry_run:
        data["dry_run"]=True
    if not changed:
        guard()
    data["markdown"] = text
    data["workspace"] = wspace
    return envelope("handoff", status="loaded", ok=True, changed=changed, data=data,
                    next_action="把交接摘要交给下一位执行者，并让其核对当前原件与授权。"), 0


def _copy_sidecars(source: Path, dest: Path) -> list[str]:
    """Copy additive v3 sidecars into a freshly packed copy, losslessly.

    ``v3-identity.json`` is rewritten only for ``root_id`` (the target path
    hash); every other byte-level field keeps its meaning. Confirmed branch
    bindings and the migration note are copied verbatim.
    """
    copied = []
    dest_real = m.resolved(dest.parent, strict=True) / dest.name
    for rel in (IDENTITY_REL, MIGRATION_REL):
        src = m.safe(source, rel)
        if not m.exists(src):
            continue
        raw = m.rawfile(src)
        if rel == IDENTITY_REL:
            doc = m.load(raw)
            if isinstance(doc, dict):
                doc = dict(doc, root_id=sha(normalize_key(str(dest_real)).encode("utf-8")))
                raw = m.encode(doc)
        target = m.safe(dest, rel)
        m.make(dest, rel.rsplit("/", 1)[0])
        if m.exists(target):
            m.native(target).unlink()
        m.create(dest, rel, raw)
        copied.append(rel)
    folder = m.safe(source, BRANCH_MAP)
    if m.exists(folder):
        for child in m.children(folder):
            if m.scratch(child.name) or not re.fullmatch(r"[0-9a-f]{64}\.json", child.name):
                continue
            rel = BRANCH_MAP + "/" + child.name
            target = m.safe(dest, rel)
            if m.exists(target):
                continue
            m.make(dest, BRANCH_MAP)
            m.create(dest, rel, m.rawfile(m.safe(source, rel)))
            copied.append(rel)
    return copied


def cmd_compact(args) -> tuple[dict, int]:
    import subprocess
    root = root_for(args.project)
    s = read_state(root)
    q = wf.quality(root, s)
    latest = wf.latest(s)
    history_records = wf.history(s)
    plan = {
        "records": len(history_records),
        "latest_tasks": len(latest),
        "historical_records": len(history_records) - len(latest),
        "repeated_states": q.get("repeated_states", 0),
        "storage": "segments+format3" if s.get("packed") else "format3",
        "would_remove": 0,
        "policy": "只读规划：不删除、不改写历史、不削弱证据链。可把完整副本打包到新目录以降低文件数/读取开销。",
        "preview_examples": [
            {"record": wf.ref(d), "task": d["data"]["task"], "reason": "较早断点，保留作证据"}
            for d in history_records if d["id"] != latest.get(d["data"]["task"], {}).get("id")
        ][:10],
    }
    if args.apply:
        if args.dry_run:
            raise ApmError("--apply 与 --dry-run 不能同时使用", status="invalid", code="CONFLICTING_OPTIONS")
        if not args.destination:
            raise ApmError("compact --apply 需提供 --destination 新目录；绝不原地删除或覆盖", status="invalid", code="MISSING_DESTINATION")
        if m.protection_marker(root):
            raise ApmError("受保护项目请使用保护库流程", status="unsupported", code="PROTECTED_WORKFLOW_REQUIRED")
        if s.get("issues") or s.get("pending"):
            raise ApmError("项目未通过完整性检查，停止打包", status="incomplete", code="SOURCE_NOT_CLEAN")
        ident = require_identity(root, s)
        m.need(m.reviewed(s), "旧档未完成基线核对，停止打包")
        ctx = workspace_context(root, s, with_refs=True)
        conflicts = wf.workspace_conflicts(s, ctx, all_branches=False)
        if conflicts:
            raise workspace_ambiguity_error(conflicts)
        dest = Path(args.destination).expanduser()
        if not dest.is_absolute() or ".." in dest.parts or m.native(dest).exists():
            raise ApmError("目标须为不存在的新绝对路径", status="invalid", code="INVALID_DESTINATION")
        if not m.native(dest.parent).is_dir():
            raise ApmError("目标父目录不存在", status="missing", code="MISSING_PARENT")
        dest_real = m.resolved(dest.parent, strict=True) / dest.name
        if dest_real == root or root in dest_real.parents:
            raise ApmError("目标必须在原项目之外", status="invalid", code="DESTINATION_INSIDE_PROJECT")
        proc = subprocess.run([sys.executable, "-B", "-X", "utf8", str(Path(m.archive.__file__).resolve()),
                               "pack", "--project", str(root), "--destination", str(dest)],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=125)
        if proc.returncode != 0:
            try:
                msg = json.loads(proc.stdout.decode("utf-8", "replace")).get("error", "打包失败")
            except Exception:
                msg = proc.stderr.decode("utf-8", "replace").strip()[:500] or "打包失败"
            raise m.Stop(str(msg))
        # archive pack copies memory bytes only; the v3 sidecars are additive
        # and must travel with a compacted copy.
        _copy_sidecars(root, dest)
        if ctx["available"] and not read_git(dest)["available"]:
            # Destination is outside any Git work tree while v3-identity keeps
            # git.available=True (workspace_context red line stays intact).
            # Run offline consistency checks for this standalone memory copy.
            try:
                s2 = m.scan(dest)
                ident2 = require_identity(dest, s2)
                src_bindings = _bindings(root)
                dst_bindings = _bindings(dest)
                m.need(
                    state_status(s2) == "loaded"
                    and m.reviewed(s2)
                    and not s2.get("pending")
                    and not s2.get("issues")
                    and s2.get("project") == s.get("project")
                    and len(s2.get("records", [])) == len(s.get("records", []))
                    and s2.get("head") == s.get("head")
                    and s2.get("chain") == s.get("chain")
                    and (ident is None or (ident2 is not None and ident2.get("project_id") == ident.get("project_id")))
                    and dst_bindings == src_bindings,
                    "压缩副本离线一致性核验失败",
                )
            except Exception as exc:
                raise ApmError("压缩副本回验失败；保留目标供核查，原项目未改", status="corrupted",
                               code="COMPACT_VERIFY_FAILED") from exc
            plan.update(destination=str(dest), applied=True, source_unchanged=True,
                        compacted_from_git=True,
                        verification={"records": len(s2.get("records", [])), "project": s2.get("project"),
                                      "head": s2.get("head")})
            return envelope("compact", status="loaded", ok=True, changed=True, data=plan,
                            next_action="原项目属于 Git 仓库且未改动；压缩副本已通过离线一致性核验，切换前请放回对应 Git 工作树中核对分支身份与记录（勿当作无 Git 目录直接写入）。"), 0
        packed_check = verify_project(dest)
        if not packed_check["ok"]:
            raise ApmError("压缩副本回验失败；保留目标供核查，原项目未改", status="corrupted", code="COMPACT_VERIFY_FAILED")
        plan.update(destination=str(dest), applied=True, source_unchanged=True,
                    verification={k: packed_check[k] for k in ("records", "project", "head")})
        return envelope("compact", status="loaded", ok=True, changed=True, data=plan,
                        next_action="原项目未改；核对副本后由用户决定是否切换。"), 0
    return envelope("compact", status="loaded", ok=True, changed=False, data=plan,
                    next_action="这是只读规划；如需保留全部历史的压缩副本，加 --apply --destination NEW（源不动）。"), 0


def cmd_backup(args) -> tuple[dict, int]:
    root = root_for(args.project)
    if not args.destination:
        raise ApmError("缺少 --destination 新目录", status="invalid", code="MISSING_DESTINATION")
    if args.dry_run:
        entries = backup_entries(root)
        state = source_state_summary(root)
        return envelope("backup", status="loaded", ok=True, changed=False,
                        data={"dry_run": True, "would_backup_entries": len(entries), "source_state": state,
                              "destination": args.destination},
                        next_action="去掉 --dry-run 后备份；目标必须不存在。"), 0
    result = backup_snapshot(root, Path(args.destination), allow_issues=args.allow_issues)
    if not result["source_clean"]:
        return envelope("backup",status="incomplete",ok=False,changed=True,data=result,
                        next_action="已紧急留档，仅确认复制字节，未确认可恢复性。"),2
    return envelope("backup", status="loaded", ok=True, changed=True, data=result,
                    next_action="备份已逐文件回验。恢复请用 restore 到新的空目录，绝不原地覆盖。"), 0


def cmd_restore(args) -> tuple[dict, int]:
    if not args.backup:
        raise ApmError("缺少 --backup 备份目录", status="invalid", code="MISSING_BACKUP")
    if not args.destination:
        raise ApmError("缺少 --destination 新的空目录", status="invalid", code="MISSING_DESTINATION")
    result = restore_backup(Path(args.backup), Path(args.destination), dry_run=args.dry_run)
    if args.dry_run:
        return envelope("restore", status="loaded", ok=True, changed=False, data=result,
                        next_action="去掉 --dry-run 后恢复到新的空目录。"), 0
    state = result.get("restored_status", "incomplete")
    ok = state == "loaded"
    next_action = "恢复副本已创建；先运行 verify/doctor，核对后再把工作切到副本。"
    if result.get("restored_from_git"):
        next_action = ("恢复副本已创建；原项目属于 Git 仓库，需放回对应 Git 工作树（同一仓库检出）中核对分支身份与记录后续用，"
                       "不要当作独立无 Git 目录写入。先运行 verify/doctor。")
    return envelope("restore", status=state, ok=ok, changed=True, data=result,
                    next_action=next_action), 0 if ok else 2


def verify_project(root: Path) -> dict:
    try:
        s = m.scan(root)
        require_identity(root,s)
        ctx = workspace_context(root,s)
        workspace_conflicts = wf.workspace_conflicts(s,ctx,all_branches=False)
        m.need(_workspace_same(root,ctx),"核验时分支发生变化")
    except Exception as exc:
        status, code, _exit = classify_exception(exc)
        return {"ok": False, "status": status,
                "error": str(exc) if isinstance(exc, (m.Stop,ApmError)) else type(exc).__name__, "error_code": code}
    if workspace_conflicts:
        return {"ok": False, "status": "conflict", "project": s.get("project"),
                "records": len(s.get("records", [])), "legacy": len(s.get("legacy", [])),
                "head": s.get("head"), "chain": s.get("chain"), "pending": len(s.get("pending", [])),
                "issues": ["工作区身份存在歧义，禁止把候选记录注入当前任务或据此写入"],
                "error": "工作区身份存在歧义，暂停写入与正式交接", "error_code": "WORKSPACE_IDENTITY_AMBIGUOUS",
                "workspace_conflicts": workspace_conflicts, "workspace": display_workspace(root,ctx),
                "packed": bool(s.get("packed"))}
    status = state_status(s)
    issues = list(s.get("issues", []))
    if s.get("pending"):
        issues.append("存在未回执记录")
    if not m.reviewed(s):
        issues.append("旧档需全文核对")
    ok = status == "loaded"
    return {"ok": ok, "status": status, "project": s.get("project"), "records": len(s.get("records", [])),
            "legacy": len(s.get("legacy", [])), "head": s.get("head"), "chain": s.get("chain"),
            "pending": len(s.get("pending", [])), "issues": issues, "packed": bool(s.get("packed")),
            "workspace": display_workspace(root,ctx), "workspace_conflicts": []}


def cmd_verify(args) -> tuple[dict, int]:
    if args.backup and not args.project:
        check = verify_backup(Path(args.backup))
        ok = bool(check["ok"])
        return envelope("verify", status=check.get("status", "loaded") if ok else check.get("status", "corrupted"),
                        ok=ok, changed=False, data={"backup": check},
                        next_action=None if ok else "保留备份，重新获取可信副本；不要用损坏备份覆盖项目。"), 0 if ok else 2
    if not args.project:
        raise ApmError("verify 需要 --project 或 --backup", status="invalid", code="MISSING_PROJECT")
    root = root_for(args.project)
    check = verify_project(root)
    warnings = []
    data = {"project": check}
    if args.backup:
        bc = compare_backup(verify_backup(Path(args.backup)),check.get("project"))
        data["backup"] = bc
        if not bc["ok"]:
            return envelope("verify",status=bc.get("status","corrupted"),ok=False,changed=False,
                            data=data,next_action=bc.get("error","核对备份来源")),2
    ok = bool(check.get("ok"))
    status = check.get("status", "loaded" if ok else "corrupted")
    return envelope("verify", status=status, ok=ok, changed=False, data=data, warnings=warnings,
                    next_action=None if ok else "先核对损坏/缺回执/冲突并保留原件；必要时从已校验备份恢复到新目录。"), 0 if ok else 2


def copy_payload(source: Path, dest: Path, entries: list[str]) -> None:
    for rel in entries:
        raw = m.rawfile(m.safe(source, rel))
        target = m.safe(dest, rel)
        m.native(target.parent).mkdir(parents=True, exist_ok=True)
        _atomic_write_new_file(target, raw)


def cmd_migrate(args) -> tuple[dict, int]:
    root = root_for(args.project)
    if m.protection_marker(root):
        raise ApmError("受保护项目不能直接迁移；先在原版完成 health/reconcile 并经用户授权", status="unsupported",
                       code="PROTECTED_WORKFLOW_REQUIRED")
    state = source_state_summary(root)
    if not state["scan_ok"]:
        raise ApmError("源项目结构不可读，先 doctor/verify 并保留原件：" + str(state.get("error", "")),
                       status="corrupted" if any(x in str(state.get("error", "")) for x in ("格式", "不支持")) else "incomplete",
                       code="SOURCE_NOT_READABLE", data={"source_state": state})
    if not state["project"] and not state["legacy"]:
        raise ApmError("项目尚无记忆数据，直接 init 即可，无需迁移", status="missing", code="NOTHING_TO_MIGRATE")
    s = m.scan(root)
    if s.get("pending") or s.get("issues") or not m.reviewed(s):
        raise ApmError("源项目尚有未回执/异常/未核旧档，停止迁移", status="incomplete", code="SOURCE_NOT_CLEAN",
                       data={"source_state": state})
    current_ident = require_identity(root,s)
    source_version = s["records"][-1].get("skill") if s.get("records") else "2.x-legacy"
    plan = {
        "source_version": source_version,
        "target_version": VERSION,
        "record_format": m.FORMAT,
        "storage": "segments+format3" if s.get("packed") else "format3",
        "project_id": s.get("project"),
        "records": len(s.get("records", [])),
        "legacy": len(s.get("legacy", [])),
        "head": s.get("head"),
        "changes": ["保留全部原记录、回执、旧档与未知文件", "仅在新副本增加 v3 身份与迁移说明文件",
                    "不删除、不改写源项目", "旧读取器仍可读取新副本的格式 3/4 数据"],
        "rollback": "继续使用未改动的源目录；新目录由用户验收后再切换。",
        "already_v3": bool(current_ident),
    }
    if args.apply and args.dry_run:
        raise ApmError("--apply 与 --dry-run 不能同时使用", status="invalid", code="CONFLICTING_OPTIONS")
    if not args.apply:
        return envelope("migrate", status="loaded", ok=True, changed=False,
                        data={"dry_run": True, "plan": plan},
                        next_action="这是只读预览；核对后使用 --apply --destination NEW 生成经过验证的新副本。"), 0
    if not args.destination:
        raise ApmError("migrate --apply 需要 --destination 新目录", status="invalid", code="MISSING_DESTINATION")
    dest = Path(args.destination).expanduser()
    if not dest.is_absolute() or ".." in dest.parts or m.native(dest).exists():
        raise ApmError("迁移目标须为不存在的新绝对路径", status="invalid", code="INVALID_DESTINATION")
    if not m.native(dest.parent).is_dir():
        raise ApmError("迁移目标父目录不存在", status="missing", code="MISSING_PARENT")
    dest_real = m.resolved(dest.parent, strict=True) / dest.name
    if dest_real == root or root in dest_real.parents:
        raise ApmError("迁移目标必须在源项目之外，保留原件", status="invalid", code="DESTINATION_INSIDE_PROJECT")
    entries = backup_entries(root)
    temp = _private_temp_dir(dest.parent, ".apm-migrate-")
    try:
        copy_payload(root, temp, entries)
        # Sidecars are additive only; all original bytes remain untouched.
        ident = identity_document(dest.parent, s.get("project") or m.new_id())
        ident["root_id"] = sha(normalize_key(str(dest_real)).encode("utf-8"))
        for sidecar_rel in (IDENTITY_REL, MIGRATION_REL):
            sidecar = m.safe(temp, sidecar_rel)
            m.native(sidecar.parent).mkdir(parents=True, exist_ok=True)
            if m.exists(sidecar):
                m.native(sidecar).unlink()
        _atomic_write_new_file(m.safe(temp, IDENTITY_REL), m.encode(ident))
        mig = {
            "schema": 1, "from_version": source_version, "to_version": VERSION,
            "migrated_at": utcnow(), "source_project_id": s.get("project"), "source_head": s.get("head"),
            "source_records": len(s.get("records", [])), "source_legacy": len(s.get("legacy", [])),
            "policy": "additive-only copy; source untouched; unknown fields/files preserved",
        }
        _atomic_write_new_file(m.safe(temp, MIGRATION_REL), m.encode(mig))
        verify_src_after = m.scan(root)
        if verify_src_after["base"] != s["base"]:
            raise ApmError("迁移期间源项目发生变化，停止发布副本", status="conflict", code="SOURCE_CHANGED")
        migrated_scan = m.scan(temp)
        src_entries = [(d["id"], d["hash"], d["data"]["request"]) for d in s.get("records", [])]
        dst_entries = [(d["id"], d["hash"], d["data"]["request"]) for d in migrated_scan.get("records", [])]
        if migrated_scan.get("project") != s.get("project") or src_entries != dst_entries or migrated_scan.get("head") != s.get("head"):
            raise ApmError("迁移副本与源项目业务数据不一致", status="corrupted", code="MIGRATION_VERIFY_FAILED")
        consistent_snapshot(temp,s.get("project"),s.get("head"))
        if m.native(dest).exists():
            raise ApmError("迁移目标在写入期间出现，拒绝覆盖", status="conflict", code="DESTINATION_EXISTS")
        os.rename(m.native(temp), m.native(dest))
        final_check = verify_project(dest)
        if not final_check.get("ok"):
            raise ApmError("迁移副本发布后验证失败；源项目未改，保留新目录供核查", status=final_check.get("status", "incomplete"),
                           code="MIGRATION_FINAL_VERIFY_FAILED")
        plan.update(destination=str(dest), source_unchanged=True, backup_of_source_required=True,
                    verification={k: final_check.get(k) for k in ("project", "records", "legacy", "head")})
        return envelope("migrate", status="loaded", ok=True, changed=True, data={"plan": plan},
                        next_action="源项目未改。运行 doctor/verify 核对新副本，再由用户决定切换；切换前另做一次备份。"), 0
    except Exception:
        if m.native(temp).exists():
            import shutil
            shutil.rmtree(m.native(temp), ignore_errors=True)
        raise


def _memory_snapshot(root):
    return {rel:sha(m.rawfile(m.safe(root,rel))) for rel in backup_entries(root)}


def cmd_inspect_legacy(args) -> tuple[dict, int]:
    root=root_for(args.project)
    report=m.inspect_raw_records(root)
    data=dict(report)
    try:
        state=m.scan(root)
        data["scan_ok"]=True
        data["scan_status"]=state_status(state)
    except Exception as exc:
        data["scan_ok"]=False
        data["scan_error"]=str(exc) if isinstance(exc,m.Stop) else type(exc).__name__
    ok=bool(data["scan_ok"] and not data.get("anomalies"))
    action=("未发现只读检查层面的旧记录异常。" if ok else
            ("发现异常记录；保留原件，可先 backup --allow-issues 导出原始副本，"
             "仅在独立新目录显式运行 recover-legacy --destination NEW --apply 处理 NUL 字段。" ))
    return envelope("inspect-legacy",status="loaded" if ok else "recovery_required",
                    ok=ok,changed=False,data=data,next_action=action),0 if ok else 2


def cmd_recover_legacy(args) -> tuple[dict, int]:
    root=root_for(args.project)
    before=_memory_snapshot(root)
    report=m.inspect_raw_records(root)
    anomalies=report.get("anomalies",[])
    nul=[a for a in anomalies if a.get("nul_fields")]
    other=[a for a in anomalies if not a.get("nul_fields")]
    if not anomalies:
        healthy=m.scan(root)
        require_identity(root,healthy)
        m.need(not healthy["issues"] and not healthy["pending"],"项目回执或结构异常，暂停恢复")
        return envelope("recover-legacy",status="loaded",ok=True,changed=False,
                        data={"report":report,"would_recover":False,"records":0},
                        next_action="未发现需要隔离重建的旧异常记录，无需恢复。"),0
    if (other or len(nul)!=len(anomalies) or
        any(a.get("issues")!=["必填字段必须是非空文本"] or
            any(f["field"] not in {"data."+k for k in m.KEYS} for f in a["nul_fields"]) for a in nul)):
        return envelope("recover-legacy",status="unsupported",ok=False,changed=False,
                        data={"report":report,"would_recover":False},
                        next_action="存在 NUL 字段以外的异常；只保留原件并先按 doctor/verify 核对，不能自动重建。"),2
    if args.apply and args.dry_run:
        raise ApmError("--apply 与 --dry-run 不能同时使用",status="invalid",code="CONFLICTING_OPTIONS")
    try:
        state=m.recovery_source(root)
        require_identity(root,state)
        ctx=workspace_context(root,state,with_refs=True)
        if wf.workspace_conflicts(state,ctx,True) or ctx.get("bindings"):
            raise m.Stop("恢复前需核对原分支映射")
        m.need(_memory_snapshot(root)==before and _workspace_same(root,ctx),"诊断期间源文件发生变化")
        items=state["records"]
        m.need({d["id"] for d in items if m._nul_fields(d["data"])}=={a["id"] for a in nul},
               "异常记录集合发生变化")
    except (m.Stop,ValueError,KeyError,TypeError,OSError) as exc:
        raise ApmError("原链、回执、工作区或异常范围无法核实，停止重建",status="unsupported",
                       code="UNVERIFIED_SOURCE") from exc
    plan={
        "would_recover":True,"source":report["source"],"records":report["records_scanned"],
        "replacement":"U+2400（SYMBOL FOR NULL，␀）","fields":[
            {"record":a.get("record"),"id":a.get("id"),"fields":a.get("nul_fields",[])} for a in nul],
        "policy":("仅生成独立的新副本；原始记录、回执与历史链逐字节保留。"
                  "副本会按顺序重建被替换记录之后的链摘要与回执，并移除已失效的 quick_hash；"
                  "原始项目不会发生任何变化。"),
        "rollback":"删除新副本并继续使用未改动的原始目录；不要覆盖原目录。",
    }
    if not args.apply:
        if args.destination:
            plan["destination"]=str(Path(args.destination).expanduser())
        return envelope("recover-legacy",status="recovery_required",ok=True,changed=False,
                        data={"dry_run":True,"plan":plan},next_action="这是只读迁移预览；核对字段和新目标后加 --apply --destination NEW。"),0
    if not args.destination:
        raise ApmError("recover-legacy --apply 需要 --destination 新目录",status="invalid",code="MISSING_DESTINATION")
    dest=Path(args.destination).expanduser()
    if not dest.is_absolute() or ".." in dest.parts or m.native(dest).exists():
        raise ApmError("恢复副本目标须为不存在的新绝对路径",status="invalid",code="INVALID_DESTINATION")
    if not m.native(dest.parent).is_dir():
        raise ApmError("恢复副本目标的父目录不存在",status="missing",code="MISSING_PARENT")
    dest_real=m.resolved(dest.parent,strict=True)/dest.name
    if dest_real==root or root in dest_real.parents:
        raise ApmError("恢复副本必须在源项目之外，原始目录不可覆盖",status="invalid",code="DESTINATION_INSIDE_PROJECT")
    if m.protection_marker(root):
        raise ApmError("受保护项目不能绕过保护库重建；请用原保护流程 health/recover",status="unsupported",code="PROTECTED_WORKFLOW_REQUIRED")
    try:
        project=state["project"]
        temp=_private_temp_dir(dest.parent,".apm-recover-")
        try:
            # Preserve legacy/read-only memory files so reviewed() and legacy_digest stay meaningful.
            for rel in m.walk(root,[]):
                name=rel.rsplit("/",1)[-1]
                if m.FILE.fullmatch(name):
                    continue
                target=m.safe(temp,rel)
                m.native(target.parent).mkdir(parents=True,exist_ok=True)
                _atomic_write_new_file(target,m.rawfile(m.safe(root,rel)))
            rows=[]; chain="0"*64; prev=None; changed_fields=0
            source_ids=[]
            proofs=[]
            for item in items:
                d=m.load(m.encode(item))
                path=d.pop("path"); d.pop("hash",None)
                source_ids.append(d["id"])
                count=sum(n for _,n in m._nul_fields(d["data"]))
                if count:
                    d.pop("quick_hash",None)
                    d["data"]=m.repairable_data(d["data"])
                changed_fields+=count
                d["prev"]=prev; d["chain"]=chain
                raw=m.render(d)
                path=m.HISTORY+"/"+path.rsplit("/",1)[-1]
                d.update(path=path,hash=sha(raw))
                rows.append(m.archive.frame(d))
                proofs.append(dict(id=d["id"],source=item["hash"],recovered=d["hash"],replacements=count))
                prev=d["id"]; chain=sha(m.encode([chain,d["id"],d["hash"]]))
            m.archive.initialize(temp,project,rows)
            m.create(temp,m.SYS+"/recovery-report.json",m.encode(dict(source=sha(canonical(before)),records=proofs)))
            ident=identity_document(dest.parent,project)
            ident["root_id"]=sha(normalize_key(str(dest_real)).encode("utf-8"))
            m.create(temp,IDENTITY_REL,m.encode(ident))
            m.protocol_copy(temp)
            recovered=m.scan(temp)
            if (not m.reviewed(recovered) or recovered.get("issues") or recovered.get("pending")
                    or [x["id"] for x in recovered.get("records",[])]!=source_ids):
                raise ApmError("恢复副本未通过回读；原始目录未改，保留临时现场供核查",status="corrupted",code="RECOVERY_VERIFY_FAILED")
            if before!=_memory_snapshot(root) or not _workspace_same(root,ctx) or _protection_active(root):
                raise ApmError("恢复期间源项目发生变化，停止发布副本",status="conflict",code="SOURCE_CHANGED")
            if m.native(dest).exists():
                raise ApmError("恢复目标在写入期间出现，拒绝覆盖",status="conflict",code="DESTINATION_EXISTS")
            os.rename(m.native(temp),m.native(dest))
            final_check=verify_project(dest)
            if not final_check.get("ok"):
                raise ApmError("恢复副本发布后验证失败；原始目录未改",status=final_check.get("status","incomplete"),
                               code="RECOVERY_FINAL_VERIFY_FAILED")
            plan.update(destination=str(dest),applied=True,source_unchanged=True,
                        records_recovered=len(items),characters_replaced=changed_fields,
                        verification={k:final_check.get(k) for k in ("project","records","head")})
            return envelope("recover-legacy",status="loaded",ok=True,changed=True,data={"plan":plan},
                            next_action="原目录未改。先核对新副本与差异，再由用户决定是否切换；切换前另行备份。"),0
        except Exception:
            if m.native(temp).exists():
                import shutil
                shutil.rmtree(m.native(temp),ignore_errors=True)
            raise
    except ApmError:
        raise


def build_parser():
    import argparse
    class JsonArgumentParser(argparse.ArgumentParser):
        def error(self, message):  # pragma: no cover - exercised through CLI tests
            raise ApmError(message, status="invalid", code="INVALID_ARGUMENT")
    parser = JsonArgumentParser(prog="apm.py", description="AI Project Memory 3.x unified local entry")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="operation", required=True, parser_class=JsonArgumentParser)
    for op in ("init", "status", "resume", "doctor", "verify", "compact", "handoff", "backup", "migrate"):
        p = sub.add_parser(op)
        p.add_argument("--project")
        p.add_argument("--json", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        if op in ("status", "resume", "doctor", "verify", "handoff"):
            p.add_argument("--task")
        if op in ("status", "resume", "handoff"):
            p.add_argument("--all-branches", action="store_true")
        if op in ("status", "resume"):
            p.add_argument("--full", action="store_true")
            p.add_argument("--brief", action="store_true",
                           help="精简输出：只保留交接字段与规则键名，不返回文件清单")
            p.add_argument("--cache-dir")
            p.add_argument("--explain",action="store_true")
        if op in ("doctor", "verify"):
            p.add_argument("--backup")
        if op in ("compact", "backup", "migrate"):
            p.add_argument("--destination")
        if op in ("backup",):
            p.add_argument("--allow-issues", action="store_true")
        if op in ("compact", "migrate"):
            p.add_argument("--apply", action="store_true")
        if op == "handoff":
            p.add_argument("--output")
    for op in ("save", "checkpoint", "delta-save"):
        p = sub.add_parser(op)
        p.add_argument("--project")
        p.add_argument("--json", action="store_true")
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--req-json", required=True)
        p.add_argument("--task")
    p = sub.add_parser("read-index")
    p.add_argument("--project",required=True)
    p.add_argument("--cache-dir",required=True)
    p.add_argument("--json",action="store_true")
    p.add_argument("--dry-run",action="store_true")
    p = sub.add_parser("read-batch")
    p.add_argument("--project",required=True)
    p.add_argument("--cache-dir")
    p.add_argument("--json",action="store_true")
    p.add_argument("--explain",action="store_true")
    p = sub.add_parser("search")
    p.add_argument("--cache-dir")
    p.add_argument("--explain",action="store_true")
    p.add_argument("--project")
    p.add_argument("--json", action="store_true")
    p.add_argument("--query", required=True)
    p.add_argument("--task")
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--all-branches", action="store_true")
    p = sub.add_parser("restore")
    p.add_argument("--json", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--backup", required=True)
    p.add_argument("--destination", required=True)
    p = sub.add_parser("inspect-legacy")
    p.add_argument("--project", required=True)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("recover-legacy")
    p.add_argument("--project", required=True)
    p.add_argument("--destination")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    import session
    session.parsers(sub)
    return parser


_FAST_FLAGS = {
    "resume": {"--all-branches":"all_branches", "--full":"full", "--explain":"explain", "--brief":"brief", "--json":"json"},
    "status": {"--all-branches":"all_branches", "--full":"full", "--explain":"explain", "--brief":"brief", "--json":"json"},
    "search": {"--all-branches":"all_branches", "--explain":"explain", "--json":"json"},
    "read-batch": {"--explain":"explain", "--json":"json"},
    "read-index": {"--dry-run":"dry_run", "--json":"json"},
    "save": {"--dry-run":"dry_run", "--json":"json"},
    "checkpoint": {"--dry-run":"dry_run", "--json":"json"},
    "delta-save": {"--dry-run":"dry_run", "--json":"json"},
    "start": {"--brief":"brief", "--json":"json"},
    "note": {"--dry-run":"dry_run", "--json":"json"},
    "enable": {"--dry-run":"dry_run", "--json":"json"},
    "disable": {"--dry-run":"dry_run", "--json":"json"},
}
_FAST_VALUES = {
    "resume": {"--project":"project", "--task":"task", "--cache-dir":"cache_dir"},
    "status": {"--project":"project", "--task":"task", "--cache-dir":"cache_dir"},
    "search": {"--project":"project", "--task":"task", "--cache-dir":"cache_dir", "--query":"query",
               "--start":"start", "--limit":"limit"},
    "read-batch": {"--project":"project", "--cache-dir":"cache_dir"},
    "read-index": {"--project":"project", "--cache-dir":"cache_dir"},
    "save": {"--project":"project", "--task":"task", "--req-json":"req_json"},
    "checkpoint": {"--project":"project", "--task":"task", "--req-json":"req_json"},
    "delta-save": {"--project":"project", "--task":"task", "--req-json":"req_json"},
    "start": {"--project":"project", "--task":"task"},
    "note": {"--project":"project", "--task":"task", "--req-json":"req_json"},
    "enable": {"--project":"project", "--guide":"guide"},
    "disable": {"--project":"project", "--guide":"guide"},
}


def _fast_parse(argv):
    """Parse the common CLI shapes without importing/compiling argparse.

    Anything unusual (help/version, ``--flag=value``, unknown flags, missing
    required values) returns None and is handled by the original parser, so
    error codes, messages, defaults and help text stay untouched.
    """
    if not argv or not all(isinstance(x, str) for x in argv):
        return None
    op = argv[0]
    if op not in _FAST_FLAGS:
        return None
    flags = _FAST_FLAGS[op]
    vals = _FAST_VALUES[op]
    got = {}
    i = 1
    while i < len(argv):
        token = argv[i]
        if token in flags:
            got[flags[token]] = True
            i += 1
            continue
        if token not in vals or i + 1 >= len(argv):
            return None
        value = argv[i + 1]
        name = vals[token]
        if name in ("start", "limit"):
            if not re.fullmatch(r"-?[0-9]+",value):
                return None
            try:
                value = int(value)
            except (TypeError, ValueError):
                return None
        elif value.startswith("-") and value != "-":
            # argparse treats option-like tokens (including -h and -1) as
            # syntax, not as a missing option's value. Let it explain the
            # exact error/help behavior; only a lone "-" stays a fast value.
            return None
        got[name] = value
        i += 2
    if op in ("read-batch", "read-index") and not got.get("project"):
        return None
    if op in ("start", "note", "enable", "disable") and "project" not in got:
        return None
    if op == "read-index" and not got.get("cache_dir"):
        return None
    if op == "search" and "query" not in got:
        return None
    if op in ("save", "checkpoint", "delta-save", "note") and "req_json" not in got:
        return None
    if op in ("enable", "disable") and "guide" in got and got["guide"] not in (
            "AGENTS.md", "AGENTS.override.md", "CLAUDE.md", "GEMINI.md"):
        return None
    from types import SimpleNamespace
    base = dict(operation=op, project=None, json=False, task=None, all_branches=False,
                full=False, brief=False, cache_dir=None, explain=False, query=None, start=1, limit=20,
                dry_run=False, req_json=None, guide=None, section=None, for_version=None)
    # enable/disable through the fast parser carry the same attribute set as argparse.
    base.update(got)
    return SimpleNamespace(**base)


def dispatch(args) -> tuple[dict, int]:
    op = args.operation
    if op=="start":
        import session
        selected=args.project
        args.project=session.project_for_file(sys.modules[__name__],selected)
        args.selected_file=(Path(selected).relative_to(args.project).as_posix() if args.project!=selected else None)
    if getattr(args,"project",None):
        root=root_for(args.project)
        if _protection_active(root):
            raise ApmError("受保护项目需由 memory.py 配合保护库完成 health、resume 或 reconcile；普通入口暂停。",
                           status="unsupported",code="PROTECTED_WORKFLOW_REQUIRED")
    if op in ("start","note","enable","disable","confirm-branch"):
        import session
        return session.dispatch(sys.modules[__name__],args)
    if op == "init":
        return cmd_init(args)
    if op=="read-index":
        import fastread
        root=root_for(args.project)
        if args.dry_run:
            return envelope(op,data={"dry_run":True,"segmented":m.packed(root)}),0
        state=read_state(root)
        ident=require_identity(root,state)
        ctx=workspace_context(root,state,with_refs=True)
        conflicts=wf.workspace_conflicts(state,ctx,all_branches=True)
        if conflicts:
            raise workspace_ambiguity_error(conflicts)
        def publish_guard():
            assert_snapshot(root,state,ctx,ident)
        ctx["_publish_guard"]=publish_guard
        folder=Path(args.cache_dir)
        def cache_stamp():
            try:
                if not folder.is_absolute() or not m.exists(folder) or m.linked(folder):
                    return None
                return sorted((p.name,m.native(p).lstat().st_mtime_ns,m.native(p).lstat().st_size)
                              for p in m.children(folder))
            except OSError:
                return None
        before=cache_stamp()
        try:
            publish_guard()
            result=fastread.build(root,args.cache_dir,workspace=ctx)
            publish_guard()
        except Exception as exc:
            if isinstance(exc,fastread.ac.Unsupported):
                exc=ApmError(str(exc),status="unsupported",code="INDEX_UNSUPPORTED")
            out,rc=fail(op,exc)
            out["changed"]=before!=cache_stamp()
            return out,rc
        return envelope(op,changed=True,data=result),0
    if op in ("resume","status","search","read-batch"):
        return _read_group(root_for(args.project),args)
    if op in ("save","checkpoint","delta-save"):
        return cmd_checkpoint(args, op)
    if op == "doctor":
        return cmd_doctor(args)
    if op == "verify":
        return cmd_verify(args)
    if op == "handoff":
        return cmd_handoff(args)
    if op == "compact":
        return cmd_compact(args)
    if op == "backup":
        return cmd_backup(args)
    if op == "restore":
        return cmd_restore(args)
    if op == "migrate":
        return cmd_migrate(args)
    if op == "inspect-legacy":
        return cmd_inspect_legacy(args)
    if op == "recover-legacy":
        return cmd_recover_legacy(args)
    raise ApmError("未知操作", status="invalid", code="UNKNOWN_OPERATION")


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    operation = "unknown"
    try:
        raw_argv = sys.argv[1:] if argv is None else argv
        args = _fast_parse(raw_argv)
        if args is None:
            args = build_parser().parse_args(raw_argv)
        operation = args.operation
        out, code = dispatch(args)
    except SystemExit as exc:  # --help / --version already printed
        return int(exc.code or 0)
    except Exception as exc:
        out, code = fail(operation, exc)
    print(json.dumps(out, ensure_ascii=False, separators=(",", ":")))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
