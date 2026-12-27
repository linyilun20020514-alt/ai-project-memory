# ai-project-memory

> 让下一个 Agent 从上一个 Agent 核实过的位置继续工作。

一个给 AI Agent 用的**项目记忆**技能（Agent Skill）。它把「做到哪、验证了什么、还剩什么、下一步做什么」写成可校验的本地记录，换会话、换模型、换工具都能接着干；它不是聊天记录备份，也不是知识库。

[English](./README.en.md) · [MIT License](./LICENSE) · 版本 3.4.1 · 要求 Python 3.9+，纯标准库

---

## 它解决什么问题

长任务做到一半，会话断了、上下文满了、或者换了一个 Agent：

- 上一个 Agent 的进度只存在聊天记录里，新会话要从头解释；
- 「我记得改过那个文件」——改到哪一行、验证过没有、谁验收的，说不清；
- 同一个项目两个 Agent 各记一份，互相覆盖或互相矛盾。

ai-project-memory 的做法是：**把工作事实写成可校验的、只追加的本地记录**，下一个 Agent 先 `start` 读出来，核实原件后再继续。

## 它不是什么

先把边界说清楚，避免误会：

| 它不是 | 说明 |
| --- | --- |
| 聊天记录备份 | 没有宿主钩子时捕捉不到未保存的聊天；它只存你让它存的工作事实 |
| 知识库 / RAG | 不做向量检索，不灌文档；只有按任务组织的断点记录 |
| 云同步 / 多人协作 | 纯本地，无网络调用，无守护进程，无数据库服务 |
| 安全保险箱 / DLP | 记忆是**本地明文**；敏感检查是启发式，挡不住所有隐私形态，请勿写入凭据或个人信息 |
| 自动帮你干活 | 它只负责「记住并交接」，不替 Agent 做业务决策，也不自动提交、上传或发外部请求 |

## 工作方式

```
用户说“继续”
    │
    ▼
apm.py start --project ROOT     ← 只读：读出上次断点、有效规则、待办
    │
    ├─ 用户只问进度 → 回答后停下，不擅自推进（awaiting_user）
    │
    ▼
核对当前目标 / 关键文件 / 规则 → 继续获授权的工作
    │
    ▼
apm.py note --project ROOT      ← 写入一条新记录 + 回执，追加，不覆盖历史
    │
    ▼
下次换 Agent → 同一个 start 就能接上
```

- **记录格式**：严格 JSON 记录（格式 3），存放为 `工作区索引/历史/H*.md` 或分段容器（容器 4）；每条记录带前一条的哈希链和独立回执。
- **写入是保守的**：写前校验、跨进程锁、锁内重读基线、原子发布、回读校验；对不上就报 `conflict`，不静默覆盖。
- **分层读取**：默认只加载「当前规则 + 当前任务快照」，历史只在需要时检索，不把全部历史灌进上下文。
- **敏感拦截**：疑似经营数值 / 个人信息 / 凭证会被拒绝写入，并提示具体是哪个字段命中。

## 安装

这是一个 [Agent Skills](https://docs.claude.com/en/docs/claude-code/skills) 格式的技能（包含 `SKILL.md` 与 `agents/openai.yaml`）。

**方式一：拷贝目录**（推荐，通用）

把仓库里的 `ai-project-memory/` 整个目录放进宿主读取的技能目录，例如：

```text
# Claude Code / 通用
~/.claude/skills/ai-project-memory/
# Codex
~/.codex/skills/ai-project-memory/
# WorkBuddy
~/.workbuddy/skills/ai-project-memory/
```

Windows 下源目录用 `D:/.../ai-project-memory/`，目标同理。

**方式二：克隆仓库后做目录链接**（便于升级）

```bash
git clone https://github.com/linyilun20020514-alt/ai-project-memory.git
# 把仓库中的技能目录链接到宿主的 skills 目录
```

> 注意：**技能目录内部不能多放任何文件**。`scripts/release.py` 对它做白名单校验（43 个文件 + `assets/release.json`），多一个 `README.md`、`.git` 都会报「未登记」。所以本仓库把技能本体完整放在 `ai-project-memory/` 子目录里，仓库根目录才放 README 和 LICENSE。

## 快速开始

设 `SKILL_DIR` 为技能安装目录，`ROOT` 为你的项目根目录（绝对路径）。

```bash
# 0. 校验技能文件完整（可选但建议）
python -B -X utf8 "$SKILL_DIR/scripts/release.py" verify
# -> verified 3.4.1 43

# 1. 首次初始化项目记忆（仅空项目需要，一次即可）
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" init --project "$ROOT"

# 2. 让 Agent 接手：只读查看当前进度
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" start --project "$ROOT" --brief

# 3. 保存一条进度（start 会给出 save 所需的 task/base/request）
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" note --project "$ROOT" --req-json request.json

# 4. 让项目持续记忆：在项目 AGENTS.md 追加受管区块
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" enable --project "$ROOT"
python -B -X utf8 "$SKILL_DIR/scripts/apm.py" disable --project "$ROOT"   # 对称关闭
```

**典型用法**：直接对 Agent 说「开启项目记忆」「记一下进度」「换个 Agent 接着做」「继续」。Agent 会阅读 `SKILL.md` 并调用这些命令；你不需要记命令。

### `start --brief` 返回什么

```json
{
  "ok": true,
  "status": "loaded",
  "data": {
    "current": {
      "task": "T001",
      "title": "样例任务",
      "status": "进行中",
      "goal": "演示项目记忆的保存与恢复",
      "checkpoint": "核对表.xlsx 第 6 行",
      "next": "从第 7 行继续核对",
      "verify": "已核对 5 条，剩余部分待核"
    },
    "can_continue": true,
    "awaiting_user": false,
    "save": { "task": "T001", "base": "...", "request": "..." }
  }
}
```

- `can_continue`：能否在已有授权内继续；为假时先向用户确认。
- `awaiting_user`：上次停在「等用户决定」，此时只汇报不推进。
- `save`：写回时直接复用，不要自己拼 `base`/`request`。

## 命令一览

`scripts/apm.py` 是日常统一入口（输出统一 JSON 信封，`ok=false` 或非零退出即未确认成功）：

| 命令 | 写入 | 作用 |
| --- | --- | --- |
| `start` / `status` / `resume` | 否 | 读取当前分支投影；`--brief` 为精简交接视图 |
| `init` | 是 | 空项目初始化（分段容器），重复调用幂等 |
| `note` / `save` / `checkpoint` | 是 | 保存一条记录，返回 id、回执、base |
| `enable` / `disable` | 是 | 在 `AGENTS.md` 追加 / 移除受管区块（`--dry-run` 可预览） |
| `search` | 否 | 检索已核验的历史记录 |
| `handoff` | 否 | 生成有限长度的 Markdown 交接稿 |
| `verify` / `doctor` | 否 | 完整性校验与健康检查（不自动删除或改写） |
| `backup` / `restore` | 是 | 备份记忆字节 / 恢复到新目录（绝不原地覆盖） |
| `compact` / `migrate` | 否 | 只读规划；`--apply --destination NEW` 生成新副本 |

完整语义、状态码与层级见 [`ai-project-memory/references/apm-v3.md`](./ai-project-memory/references/apm-v3.md)。

## 数据放在哪

启用后，记忆存放在**你项目内**的 `工作区索引/` 下（本地明文，不会自动上传）：

```text
<你的项目>/
└── 工作区索引/
    ├── 续接规则-3.4.1.md          ← 给 Agent 看的存档结构说明
    ├── 历史/                      ← 记录（H*.md 或分段容器）
    └── AWM/
        ├── project.json           ← 项目身份（随机 ID）与提交头
        ├── v3-identity.json       ← 路径/仓库的脱敏哈希
        ├── segments/              ← 分段容器（容器 4）
        └── ...
```

> 记忆是明文，项目被同步、共享或被 Git 跟踪都会影响隐私。仓库的 `.gitignore` 已忽略 `工作区索引/`，但**你所在的项目**是否需要忽略/备份，请自行决定。

## 测试

```bash
cd ai-project-memory
python -B -X utf8 scripts/selftest.py
```

- 共 **389** 个测试，覆盖记录格式、哈希链、回执、故障注入、Windows ACL、缓存、分支身份、旧版修复等。
- 全量约 7–8 分钟（Windows 本机参考）；单模块可用 `python -B -X utf8 -m unittest test_guard`。
- 跨平台：CI 在 Ubuntu 22.04 与 Windows 上、Python 3.9 与 3.12 组合运行（见 `.github/workflows/verify.yml`）。6 个把超过 512 字节的 `TEMP` 用于 SQLite 的长路径用例仅 Windows 运行（SQLite 的 Unix VFS 将数据库路径上限硬编码为 512 字节）；`test_database_temp_long_ascii` 仍全平台运行。

## 兼容性

- **运行时**：Python 3.9+，仅标准库，无第三方依赖；Windows / macOS / Linux。
- **宿主**：遵循 Agent Skills 规范的工具（Claude Code、Codex、WorkBuddy 等）；`agents/openai.yaml` 提供界面元数据。
- **版本**：当前 3.4.1，兼容 1.5.0 起的旧记录格式（数据格式 3 / 容器 4），详细见 [`assets/release.json`](./ai-project-memory/assets/release.json)。
- **Git**：只做只读查询（`symbolic-ref` / `rev-parse` / `for-each-ref` / `ls-files`）；不会执行 `git add/commit/push`，也不会创建仓库。

## 目录结构

```text
ai-project-memory/                ← 仓库根
├── README.md                     ← 本文件
├── README.en.md                  ← English
├── LICENSE                       ← MIT
├── .gitignore                    ← 忽略 __pycache__、工作区索引/ 等
├── .gitattributes                ← 固定 LF，保护 release.json 指纹
├── .github/workflows/verify.yml  ← CI：校验清单 + 跑测试
└── ai-project-memory/            ← 技能本体（原样，43 个文件）
    ├── SKILL.md                  ← Agent 入口说明
    ├── agents/openai.yaml
    ├── assets/                   ← release.json（文件指纹清单）、示例 JSON
    ├── references/               ← 命令、保存、恢复、保护、缓存等指南
    └── scripts/                  ← 引擎（apm.py / memory.py 等）与测试
```

## 设计上的几个取舍

- **默认保守**：不主动写记忆，需要用户明确说“开启/保存/记一下”；`disable` 只移除自己写入的受管区块，不碰用户原文。
- **本地优先**：无网络调用，测试里有专门的 socket 断言；不自动提交、上传或扩大权限。
- **冲突优先报错**：读到不一致、文件变化、分支歧义时返回 `conflict` / `recovery_required`，宁可停下也不盲改。
- **只追加、可回滚**：`compact` / `migrate` 都生成新副本，原目录不动；`restore` 绝不原地覆盖。

## 名字撞车说明

GitHub 上已有同名或近名的项目（如 `AI888995/ai-project-memory`、`tudoumashu/ai-memory-skillpack` 里的同名技能等）。本仓库是独立实现，侧重点不同：**可校验的追加式记录 + 哈希链回执 + 跨 Agent 断点交接**。如果你在找别的方向，那些项目也值得一看。

## 致谢与许可

MIT © 2026 linyilun20020514-alt。欢迎 issue / PR。
