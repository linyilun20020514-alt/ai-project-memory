# 分段存储与可逆迁移

3.4.1 读取原格式 3，也可将原始记录与回执的字节装入容器 4。散档模式默认保留。明确要求为大项目启用分段存储或执行迁移时使用本指南。安装、讨论、只读查询不会触发迁移。所有命令从可信安装目录执行，路径替换为本地真实绝对路径。

Windows 支持超过传统 260 字符限制的本地项目、业务文件、保护库、缓存及副本路径。照常传入盘符绝对路径，程序只在文件系统调用时转换，不要手填设备前缀。无需修改注册表或缩短临时目录。仍受文件系统的单个名称长度、权限和宿主工具约束。保护库绑定原项目路径，不要为处理路径错误直接改名或挪动受保护项目。

跨进程复用和百万级测试见[本机缓存](cache.md)。本页 reindex 只重建项目内 peek 索引，与外部校验缓存分开。

## 建立与切换

- 空项目 init 或 protect 中断后，用原命令重试。仅识别可验证的空初始化，未知提交、真实历史或缺失清单的旧项目需保留并核对。pack 和 export 在目标旁的 .awm-incomplete- 临时目录核验后发布，中断可向原来尚不存在的目标重试。临时目录可能含敏感原件，核查前保留，不作为正式项目使用。
- 已保护项目 pack、export 使用 --vault 或可信宿主配置，先确认没有待核对操作和未完提交。副本只带走索引和显式选择的业务文件，核对后在新端独立启用保护。
- 已有项目先停写并备份，使用 pack 在项目外创建新副本。原项目不变。默认只复制索引、身份、识别到的旧档与便携续记。不复制项目指引、未登记文件、衍生卡片、旧协议副本或业务原件。确认用户授权复制登记文件后才可加 --with-files，它会核对文件指纹并复制各任务当前登记的文件（版本冲突或变化时停止），包括可能敏感的业务资料。业务文件分块复制，发布前再核对源文件和副本的指纹。复制期间仍请停写。未登记的文件单独迁移。
- 没有任何索引的新项目可在原有项目根使用 init。若已有旧档，先核对并完成旧档基线。不要混用分段和散档写入。
- 保留 pack 输出的项目 ID 与 head。新端核实文件和历史，运行 resume 对照任务、规则、阶段和原件。确认后只在新端写入。项目路径变化后重读 base。新目录需要重新核对原项目指引和自动存档授权。

~~~text
python -B -X utf8 scripts/archive.py pack --project "OLD_ROOT" --destination "NEW_ROOT"
python -B -X utf8 scripts/archive.py init --project "UNINDEXED_ROOT"
python -B -X utf8 scripts/archive.py verify --project "NEW_ROOT"
python -B -X utf8 scripts/memory.py resume --project "NEW_ROOT"
~~~

## 预览与核验

仅问上次登记的断点，可用 peek，必要时加 --task。它核对清单与每段指纹、SQLite 索引位置和选中记录的回执。只提供登记摘要，未重新审阅所有历史、业务文件、依赖或权限，禁止用于继续业务和保存。正式恢复仍用 resume，保留所有确认记录与回执检查。历史名称为逻辑路径，查看原件使用 read --file 和 --sha256。不要手工修改容器或 SQLite。

~~~text
python -B -X utf8 scripts/memory.py peek --project "ROOT"
python -B -X utf8 scripts/archive.py reindex --project "ROOT"
python -B -X utf8 scripts/archive.py verify --project "ROOT" --expect-project "PROJECT_ID" --expect-head "HEAD"
~~~

每 500 条封存一段。工作区索引/AWM/project.json 保存当前段列表、未满段、任务位置快照和提交头。segments 下的段只新增，commit.json 独立记录提交状态。提交过程中只允许旧、新两个已登记状态，中断后先 lookup，再使用原请求重试。不要手工删除遗留段。散档从本版首次确认写入起增加 loose-tip.json，用于发现已知历史尾部丢失。全目录一起回退无法靠本地副本独立发现。建议把 verify 的项目 ID、head 与 chain 随版本备份保存在独立可信位置，核对变化与来源。明文指纹不能证明作者身份。

Windows 下，SQLite 默认文件接口可能因完整路径的 UTF-8 字节数过多而打不开临时数据库，纯英文、中文或含 🚀 的目录均可能触发。遇到扩展路径打开失败（SQLITE_CANTOPEN），索引和缓存会在原目录用 SQLite 的 win32-longpath 接口重试，索引查询仍为只读。若定制版 SQLite 未提供该接口且默认接口也打不开，或超过系统路径上限，仍可用不带缓存的 resume。可用 peek 的 indexed 字段确认索引是否命中，显式 reindex 和 cache-build 会报告失败。

SQLite 只含任务编号、位置及焦点。只读遇到失效索引时退回完整读取，不自动写文件。下一次分段写入成功时重建，或明确要求维护后运行 reindex。若清单、旧档、正文或回执有问题，保留原件，先 diagnose 再从可信备份恢复到新目录。不要用缓存修复权威数据。

## 导出、分叉与回退

~~~text
python -B -X utf8 scripts/archive.py export --project "ROOT" --destination "NEW_FORMAT3"
python -B -X utf8 scripts/archive.py diff --project "LEFT" --other "RIGHT" --limit 20
~~~

export 恢复格式 3 的目录结构和原始正文、回执，不覆盖旧目录。旧程序可能不理解由新程序写入的阶段和规则，继续使用 2.2.7 核验导出副本。diff 列出共同前缀和两侧独有事件，left_more 或 right_more 为真时查对应一侧的 timeline。先确认业务文件和用户意图，再由用户选择采纳分支，不能自动拼接历史。差异摘要可能包含业务信息，只在本地使用。备份与恢复见 [history.md](history.md)。

分段命令失败后附带的自动诊断只复查清单与段指纹，partial 不表示全部记录完好。请单独执行 diagnose 核对正文与回执。纯分段项目的 diagnose、verify 和 reindex 按顺序校验记录与回执，保留 ID、请求去重集合和任务位置。备份不再同时载入源端与目标端全部记录。混合旧档、导出散档和附带业务文件的转换仍可能需要完整回放。

## 压力测试

使用临时目录，批量构造等价的格式 3 测试正文及回执，再调用正式接口检查查询、写入、重建和篡改。不会执行十万次完整保存。需要充足的磁盘、内存和时间。

~~~text
python -B -X utf8 scripts/stress.py --mode segments --records 10000
python -B -X utf8 scripts/stress.py --mode segments --records 50000 --tasks 1000
python -B -X utf8 scripts/stress.py --mode segments --records 100000
~~~
