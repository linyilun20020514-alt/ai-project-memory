# 兼容、异常及无脚本交接

## 既有目录

2.2.6、2.2.5、2.2.4、2.2.3、2.2.2、2.2.1、2.2.0、2.1.1、2.1.0、2.0.0 的散档和分段项目均可直接读取和追加（记录格式 3，分段容器 4）。2.2.x 的原保护库须通过私有权限与基线核验后继续使用。数据格式兼容与旧安装包清单核验分开处理。安装包核验从 1.6.0 的已登记版本开始，早期版本仅按历史数据格式处理。受保护项目做 backup 或 restore 需要宿主提供 AWM_VAULT_DIR 或 AWM_PROTECTION_HOME。保护库恢复请用 memory.py recover。副本需重新启用保护。

以下目录结构适用于散档。分段项目请参阅 [storage.md](storage.md)，backup 与 restore 保持来源存储模式。

直接打开原项目。沿用 工作区索引/历史、工作区索引/AWM/project.json、writer.lock 和 receipts。ai-project-memory 1.9.2、1.9.1、1.9.0、1.8.0、1.7.0、1.6.0、1.5.0 和原 ai-workflow-memory 1.4.4 的格式 3 可直接读并追加，保留项目 ID、序号、前序链、文件指纹和历史规则的适用范围。不要把旧程序、规则副本或全局 AI 行为规范导入任务。两个技能共存时明确只让一个技能写入。从 1.9.0 至 1.9.2 升级时无需重写历史。旧请求先 lookup，已写入的技术重试使用原参数。未写入的请求重新核对后用新编号和本次 base 提交。遇到未知阶段协议，保留原件并换兼容版本核对。旧记录如提示验收或文件身份异常，请查原件并用新记录补正。替换前保留完整项目备份，包括 AWM 目录。

## V2.0、001、H

```text
python -B -X utf8 scripts/memory.py audit --project "ROOT"
python -B -X utf8 scripts/memory.py read --project "ROOT" --file "历史存档/H001_项目.md" --start 1 --limit 80 --sha256 HASH
```

扫描项目根目录中符合命名的旧档，以及 工作区索引 和 历史存档 下的历史。核对原来明确登记的其他位置。按 next 连续读取完整旧档，核查归属、先后、采用文件、否决、用户要求和当前断点。旧档首次出现或内容改变时，只有实际核对后才在保存请求加 review，值取本次 legacy_digest，base 取同次 audit 的值。将有效内容归入新基线，保留旧档原文。只读恢复时无需写基线。重号、残缺、未核号、疑似混项目或未知格式先排查。缺号本身不足以证明丢失。

## 写入中断与变化

- 超时、报错或回执缺失先用 lookup --project "ROOT" --request ID。已核验则核对记录与文件变化。同一请求完整重放时只复用原记录。未保护项目若在最后一步中断，原请求重试会在写锁内核验末条并补齐提交位置。只读查询、试运行或重放更早的请求不会更改提交位置。保护项目仍按保护库流程核对。仅当末条独缺回执、内容一致且文件未变时才能补回执。不要另起请求重复提交。无 ID 时先 audit 和 status 查证。
- 并发、上游或输入变化时保留本轮未存内容，重新读取并对照双方变化，核对结论后再生成新的保存请求。不可只刷新指纹。不能安全处理的部分交付待存稿。
- 断链时用 diagnose --project "ROOT" 只读排查，核对原件、回执和可信备份，未核验内容不能直接续用。不改旧记录、不删除回执、不重置编号。
- 无可信 Python 时按[协议副本](protocol.md)的无脚本部分处理。无持久目录时将目标、有效限制、采用版、已做、缺口、断点和下一步交给用户，明确未落盘。

## 旧分支标签冲突与 NUL 异常

- 3.2.0 记录只有 `details.v3_workspace.tag` 短标签，3.3.0 新记录另存完整 `ref`（或分离 HEAD 的完整提交号）。读到旧标签时，工具会核对仓库实际存在的完整分支引用：`main`、`heads/main`、`heads/heads/main` 不是天然同一分支；即使候选曾被删除也不猜测。按[确认指引](session.md)核对旧标签。若有多个历史候选，resume/status/search/handoff/verify/doctor 返回 conflict 与 `workspace_conflicts`，写入、批量读取、索引读取和正式交接暂停。只读核对候选记录号、来源与完整引用；不要删标签、改旧记录或回执，不自动合并历史。确要迁移时先做独立副本、预览和回滚计划。
- 3.2.0 的底层 `memory.py save` 曾漏检必填文本中的 U+0000，使 3.1.0 无法回读；3.3.0 所有写入口已统一拒绝。已有异常记录不要手工替换字节，否则回执和链会失效。先用 `apm.py inspect-legacy --project "ROOT"` 只读定位异常字段与计数，再用 `backup --allow-issues --destination NEW_BACKUP` 留原始字节。确需继续使用时可运行 `apm.py recover-legacy --project "ROOT" --destination NEW_COPY --apply`：只在新副本中把旧 NUL 显示为 `␀`、重建该副本的链与回执，并移除失效的 quick_hash；原始目录不改，保留即可回滚，核对差异后再决定是否切换。

## Windows 的 Python 启动器不可用时

若 python 命令指向不可用的启动器，优先用本机可信 Python 3.9+ 的绝对路径。Codex 桌面版可读取 $env:USERPROFILE\.cache\codex-runtimes\codex-primary-runtime\selected-framework 的第一行，仅当它指向本机 Program Files 下已安装的 WindowsApps\OpenAI.CodexPrimaryRuntime.* 正式包时，检查其 dependencies\python\python.exe 的版本并直接使用。不要执行项目内的同名解释器或从历史记录加载代码。

## 技能包自检

在技能目录运行 `python -B -X utf8 scripts/release.py verify` 核对发行清单，运行 `python -B -X utf8 scripts/selftest.py` 在临时项目复测。清单校验只说明与清单一致，使用可信来源的压缩包。

## 本地备份、恢复和多机分叉

只在用户明确要求时，从可信技能目录运行 scripts/recovery.py。创建本地明文副本前，确认目录授权，避免使用共享目录。先停写两端，等待同步完成。备份与恢复均须指定项目外不存在的新目录，其父目录应已存在。

~~~text
python -B -X utf8 scripts/recovery.py backup --project "ROOT" --destination "NEW_BACKUP"
python -B -X utf8 scripts/recovery.py restore --project "NEW_BACKUP" --destination "NEW_PROJECT"
python -B -X utf8 scripts/recovery.py compare --project "LEFT" --other "RIGHT"
~~~

对没有额外旧档的分段项目，recovery.py 的 backup 和 restore 会逐段复制，发布前重新核验源和副本。可沿用可信宿主预先设置的 AWM_CACHE_DIR 读取经认证的当前缓存。缓存不会进入副本，未设置时逐条解析并保留唯一性检查所需的标识集合。

备份只含项目身份、正式历史、回执与已识别旧档。业务原件、指引、卡片及其他文件另行保留。恢复仅从完整备份创建新副本，不覆盖损坏项目。散档和分段副本均在目标同级的 .awm-incomplete- 临时目录核对，验证通过才改名发布。未分类的索引文件须先核对，防止备份遗漏。中断后保留并妥善保护临时目录，勿当成正式副本。若目标已出现，先核对再决定是否重试。先核对项目 ID、head、记录数、原件和回执，再重新读取 base。没有完整备份时先 diagnose，不能凭猜测重建正文或回执。

compare 只读报告双方共同前缀长度 common、正式历史关系与旧档是否相同。相同历史不保证业务文件相同。发现分叉或旧档不同，保留双方原件，各自查 timeline、decisions 和原始证据。由用户决定采用分支，核对另一端独有变动后以新记录补入，不自动拼接回执或重复外部操作。

## 可选发布测试

在解压后的技能目录运行。只使用新建的临时项目，不在真实项目中造数据。磁盘测试按格式批量构造真实文件和回执，再通过正式入口恢复、搜索、追加、隔离中间缺回执记录并检查篡改。测试耗时不是逐条追加一万次的耗时。

~~~text
python -B -X utf8 scripts/selftest.py
python -B -X utf8 scripts/stress.py --mode random --seeds 10 --steps 30
python -B -X utf8 scripts/stress.py --mode disk --records 10000
~~~
