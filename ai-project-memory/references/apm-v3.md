# 统一入口、分层与安全恢复（3.4.1）

`scripts/apm.py` 是 3.4.1（兼容 3.3.x/3.4.0）的轻量统一入口；`scripts/memory.py` 及其高级子命令继续作为同一格式 3 引擎使用。没有第二份权威数据库：原始 append-only 日志、回执、分段容器仍是唯一事实来源，v3 只增加只读投影、分支标签、身份侧车、校验备份和加性迁移副本。

日常先读[换 Agent 继续](session.md)。enable / disable 管理本项目指引，start 只读核对已保存状态，note 复用 start 返回的保存凭据。

- `awaiting_user`：`start` / `status` / `resume` / `start --brief` 都会返回。为真表示记录里的 next 以“等用户/等指示/待用户”开头——此时只向用户汇报断点和候选，不自行推进。
- `start --brief`（及 `status --brief` / `resume --brief`）：精简交接视图，约完整版的 1/4 体积；字段为 `current`（六个交接字段）、`rule_keys`、`issues`、`awaiting_user`、`files_omitted`，其中 `start --brief` 另含 `can_continue` 与 `save` 草稿，`status --brief` / `resume --brief` 保留 `base`。
- 保存被“疑似包含经营数值/个人信息/凭证”拒绝时，返回 `status=invalid`（`SENSITIVE_CONTENT_REJECTED`），`error.message` 末尾附「定位：字段 … 命中『…』」（个人信息/凭证已掩码），按定位只改该字段后以同一 request 重发。

## 命令语义

| 命令 | 默认是否写入 | 说明 |
|---|---|---|
| `init` | 是 | 空项目以分段容器初始化一次；重复调用 `changed=false`；`--dry-run` 只规划。 |
| `resume` / `status` | 否 | 只读当前分支投影；默认返回简洁快照。`--brief` 只返回交接字段、规则键名与 `awaiting_user`（不返回文件清单）；`resume/status --brief` 保留 `base`，仅 `start --brief` 含 `save` 草稿。`--all-branches` 需用户明确要求才能跨分支查看。 |
| `checkpoint` / `save` | 是 | 接受 `--req-json FILE\|-`，自动补齐 `request/base/task`；相同断点自动去重。`delta-save` 仍公开。 |
| `search` | 否 | 只搜索已核验记录；中文单字/两字与混排按 NFKC+casefold 连续子串匹配。 |
| `handoff` | 否（给了 `--output` 才写新文件） | 生成有限长度 Markdown 交接；包含来源记录号、目标、进展、阻塞、验证和下一步。 |
| `doctor` | 否 | 报告必要文件、结构/版本、重复、冲突、过期、预算、引用、隐私模式、身份、索引、备份、未完成事务、权限/依赖、Git 跟踪。绝不自动删除损坏文件。 |
| `verify` | 否 | 做完整日志/回执/文件结构校验；可同时 `--backup`。 |
| `compact` | 否 | 只读规划；`--apply --destination NEW` 生成压缩的分段副本，源项目不变。 |
| `backup` | 是 | 写入不存在的目标目录；逐文件回验；默认拒绝未通过完整性检查的源，紧急留档需显式 `--allow-issues`。 |
| `restore` | 是 | 校验备份全部文件后恢复到不存在的新目录，绝不原地覆盖。 |
| `migrate` | 否 | 默认只读预览；`--apply --destination NEW` 生成含 v3 身份/迁移侧车的新副本，源项目不变。 |
| `inspect-legacy` | 否 | 只读解析旧记录的结构和字段；只报告异常记录号、字段路径、NUL 计数，不输出含空字符的原值。 |
| `recover-legacy` | 否 | 默认只读预览；`--apply --destination NEW` 仅在独立新副本中把旧 NUL 必填字段替换为可见的 `␀` 并重建该副本的链/回执，原始项目不改。 |

除 `--help` 外输出统一 JSON 信封。`ok=false` 或非零退出码都表示没有确认成功；`changed=false` 在成功时表示幂等复用或只读操作。常见状态：

- `loaded`：读取/核验完成。
- `missing`：没有可恢复记忆或搜索无命中（搜索无命中 `ok=true`）。
- `incomplete` / `corrupted`：缺回执、冲突、旧档未核、结构/指纹失败；先保留原件。
- `conflict`：请求基于过期 base、分支不匹配、并发修改，或旧工作区标签无法唯一对应完整 Git 引用；后者的 `data.workspace_conflicts` 只列候选记录号、来源与候选引用。
- `locked`：等待跨进程写锁超时。
- `permission_denied`：文件系统拒绝写入。
- `unsupported`：未知的更高格式或属于受保护流程。
- `recovery_required`：结果未知或需要人工核对，不得盲目重试。

## 记录与层级

记录结构仍是 `工作区索引/历史/H*.md`（或分段容器）中的严格 JSON；一条记录包含任务、目标、状态、变化、完成、剩余、断点、下一步、验证、文件指纹和规则。

默认投影分四层，均为从已核验日志实时派生，不额外持久化副本：

| 层 | 内容 | 默认加载 |
|---|---|---|
| L0 | `scope=project` 的当前有效规则/约束 | 是（预算目标约 500 Token） |
| L1 | 当前分支每个任务的最新工作快照 | 是（当前选中任务约 1000 Token） |
| L2 | 任务级决定、有效规则、证据和按需搜索 | 否（每轮补充约 2000 Token 以内） |
| L3 | 历史记录、旧版本、归档 | 否（默认不发给模型，内部做全量校验） |

脚本不声称测得真实模型 Token；`doctor` 报告的是 UTF-8 序列化字节（`utf8_bytes`），并明确不是 token 计量。L0/L1/L2 超出默认预算时，应分页/按需检索，不能把全部历史灌入上下文。

## 项目身份、移动、复制与分支

`工作区索引/AWM/project.json` 保存随机项目 ID；`v3-identity.json` 是 `init` 或 `migrate` 生成的加性侧车，保存脱敏的路径哈希、Git 仓库/工作区哈希和仓库标识哈希（远端 URL 仅保留脱敏后的哈希，不保存用户名、凭证、完整 URL 或绝对路径）。

- **同名项目**：根目录不同则各自初始化为不同随机 ID，互不串联。
- **移动/复制**：记录里的项目 ID 不变，可继续读取；侧车路径哈希与当前不同，`doctor`/`resume` 给出“移动或复制歧义”警告，不自动合并两个目录。复制后的目录若继续写入将成为同 ID 分叉，必须由用户指定取舍。
- **移动后的正式复原**：不再改源目录，用 `migrate --apply --destination NEW` 生成新身份副本或通过原保护流程处理。
- **多 worktree**：每个工作树有独立工作目录与记忆索引，项目 ID 各自独立；需要共享时由用户显式指定，不自动跨目录检索。
- **分支身份**：3.3.0 新记录在 `details.v3_workspace` 保存 `v=2`、完整 `ref`（如 `refs/heads/main`）或分离 HEAD 的完整提交号，同时保留旧读取器可用的 `tag` 短标签。读取优先使用完整身份；旧记录只有短标签时，按仓库实际存在的完整分支引用检查 Git 的短引用消歧，不把 `main`、`heads/main`、`heads/heads/main` 无条件视为同一分支。
- **身份歧义**：同一旧标签可能对应两个真实分支时（例如同时存在 `main` 与 `heads/main`），且旧 `branch:heads/...` 永远保留两种历史解释（即使目前只剩一个候选），该记录不注入当前任务，`resume/status/search/handoff` 返回 `conflict` 及只读 `workspace_conflicts`；`checkpoint`、`delta-save`、只含要求的保存、`read-batch` 和正式交接暂停，`verify`/`doctor` 报冲突。脚本不自动合并、删除或改写原记录/回执/标签；人工确认后使用 `confirm-branch` 逐记录绑定。核对后确有迁移需要时只能用独立副本并保留回滚路径。
- Git 不存在/命令超时且目录没有仓库时按普通目录的 `nogit` 运行；若检测到 Git 仓库但无法在限定时间取得可信引用，则关闭写入/索引/交接并明确报 `recovery_required`/`GIT_UNAVAILABLE`，不会静默换成 `nogit`。不会执行 `git add/commit/push/reset` 或创建仓库。`doctor` 会用只读 `git ls-files` 检查记忆是否意外被跟踪。

## 安全写入与故障

沿用并强化原引擎：同一路径解析与重解析点拒绝、随机临时名、写前校验、跨进程 OS 写锁、锁内重读 base、同目录 fsync 临时文件、原子不覆盖发布、回读、回执和 `pending` 截断。新增行为：

- 写记录前后重验已登记文件；若期间变化，不确认“保存成功”，提示核对原件与回执（分段提交后的残留限制见审计报告）。
- 敏感模式只允许显式掩码（如 `***`、`已脱敏`）；真实凭证/联系人会被拒绝。该检查是启发式，不覆盖工件正文或全部隐私形态，不能当成 DLP 或匿名证明。
- 锁是协作式 OS 锁，不是防恶意篡改或认证边界；链、回执和 base 是无密钥 SHA-256，只能发现意外损坏。
- `doctor` 优先只读；索引丢失/失配会降级全量日志读取，重建索引是单独的可选维护命令，不删除任何记忆。

## 备份、恢复与迁移保证

- 备份清单 `apm-backup-manifest.json` 记录相对记忆路径、字节数、SHA-256、来源项目/head 和范围。备份先在目标父目录的随机暂存目录写完全部文件并回读，再一次性重命名为不存在的新目录。
- `restore` 先逐项校验备份清单和哈希，再在目标父目录暂存、验证、发布；目标存在即拒绝，不覆盖现场。恢复后的 `restored_status` 如实反映内容是否完整（可能为 `incomplete`）。
- 备份范围仅是记忆字节，**不含业务成果原件、缓存、保护库、锁和临时文件**；因此恢复的是记忆，不是完整项目镜像。恢复后业务文件仍需用户另行核验。
- 迁移只对通过完整性检查且无 pending 的源运行，复制全部记忆字节（包括未知字段和未识别文件），在新副本添加 `v3-identity.json` 与 `v3-migration.json`，验证 ID/记录数/head 与原源一致后发布。源目录不改；中断时清理暂存并保留源，重试到新目标即可。
- 未知更高数据版本、受保护项目、未确认迁移或非干净源会失败并给出状态，不强行改写。
- `compact` 永远不删除历史；`--apply` 只把完整历史打成新的分段副本，原项目不变，回滚就是继续使用原目录。

## 与旧命令的关系

`scripts/memory.py` 的 `protect / begin / reconcile / recover / health / requirements / operations` 属于独立的长期保护流程，**优先于**新入口的普通操作；有保护标记时不要用 `apm.py` 绕过。高级分页、阶段、验收、旧版恢复、缓存与批量仍用原有命令和对应参考。普通项目的日常 `init/resume/checkpoint/search/doctor/backup/restore/migrate` 优先 `apm.py`。

## 3.3.0 兼容行为
- 默认摘要最多展示 12 条有效规则，超过后会标注不完整，需加 --full 查看。内部仍校验项目历史，不承诺固定耗时或固定 Token。
- 跨分支隔离适用于通过 apm.py 写入且已有分支标记的记录。无标记的旧记录仍共享。旧高级写入在 Git 项目也校验分支并要求绑定的读取凭据。旧批处理、peek 和缓存构建在 Git 项目停用，改用 apm.py。
- 手动改变项目路径后请核对身份提示，避免将两个同源副本并行当成同一项目。身份文件 ID 与记录不符时停止保存。
- 备份不含业务文件。先用 verify --project PROJECT --backup DIR 核对归属，再另行核验备份时点。历史备份可以早于当前进度。
- 历史搜索会返回旧记录。字段 historical 仅用于标识旧快照或需复核的片段。规则状态以对应分支 resume --full 为准。
- 当旧项目同时有根目录的 001_、H 编号或待核号文件时，只处理原引擎识别的旧档。备份和迁移前必须核对同名业务文件，禁止将备份当作完整项目副本。
- 所有必填文本在写入前拒绝空字符串、全空白、非法类型及 U+0000（包括严格 JSON 解码后的 `\u0000`）；中文、英文、换行、表情和合法转义内容保持兼容。被拒绝的请求不改项目文件、不新增记录、回执或索引。
- 3.2.0 已写入的 NUL 异常记录仍可由 `inspect-legacy` 只读定位。原目录不能直接继续写入；原始字节可用 `backup --allow-issues` 留档，确需继续使用时仅用 `recover-legacy --destination NEW --apply` 创建独立副本，核对差异并保留原目录便于回滚。
- Python 最低版本仍为 3.9；词频计数在 3.10+ 使用 `int.bit_count`，在 3.9 使用等价兼容计数，排序与检索结果一致。

## 3.4.0 变更摘要
- 修复 Windows 提权/内置管理员场景的私有目录权限判定（二进制 SID 比对、TokenOwner 为 BA 的文件、拒绝 NP 与仅 OW 授权）；POSIX 缓存发布改用 0o600 独占写入并清理残留。
- 敏感过滤按字段逐叶扫描，消除紧凑 JSON 跨字段误判；40 位 Git commit 不再误触手机号；英文关键词补左侧边界并放宽 `花费 500 毫秒`/`GMV 2026年` 等技术性写法，真实凭证仍拦截。
- 修复 `continuity.resume` 的 `v3_workspace` 泄漏与无阶段任务的裁剪顺序；`note --task` 真正生效；`start` 在异常状态下不再泄漏 `awaiting_user=True`，纯旧档项目不再误报 `needs_init`。
- 新增 `disable` 命令（与 `enable` 对称，支持 `--guide` 扩展白名单 `GEMINI.md`、`--dry-run`），只移除完整未改写的受管区块。
- `init` 可续完残留 `initializing.json` 的中断初始化；`compact --apply` 会带上 `v3-identity.json`、`v3-migration.json` 与 `confirmed-branches/`；`handoff --output` 拒绝写入 `工作区索引/`。

## 3.4.1 变更摘要
- 测试修复：`test_optimized` 的两个用例在 Windows 上把 `tempfile.gettempdir()` 返回的 8.3 短路径（例如 GitHub Actions 的 Windows runner 会把 `TEMP` 设成带 `~1` 的短名目录）直接当作项目路径，未做规范化而触发「路径越界」；现统一 `.resolve()`（GitHub Actions Windows runner 的 `TEMP` 就是短路径）。
- 测试修复：`test_resilience` 中 6 个把超过 512 字节的 TEMP 目录用于 SQLite 的用例改为仅在 Windows 运行（`windows_long_path`）——它们覆盖的是 Windows 扩展路径（`\\?\`）与 `win32-longpath` 回退，SQLite 的 Unix VFS 将数据库路径上限硬编码为 512 字节（`MAX_PATHNAME`），POSIX 上无法成立。`test_database_temp_long_ascii` 仍全平台运行。
- 其余无行为变更；记录格式、回执、容器与 3.4.0 完全一致。
