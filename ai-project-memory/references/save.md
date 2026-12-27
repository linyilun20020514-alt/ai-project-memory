# 保存项目进度

> 适用版本 3.4.1（保存规则沿用 3.3.0 引擎，3.3.1/3.3.2/3.4.0/3.4.1 补充见文末说明）。

在可信技能目录运行命令。ROOT 是项目根目录的绝对路径。保存前用 resume 确认项目、焦点与现有状态，保留本轮尚未存档的变化。明确仅保存时不继续业务操作。不要把真实请求文件放进技能包或索引目录。先移除凭证与隐私原值，仅记录必要引用。自动检查无法识别所有自然语言表述。

## 3.3.0 的保存规则（3.3.1 沿用）

普通项目的日常进度优先按[接手指南](session.md)用 start 和 note。Git 项目从 start 或 resume 取得当前分支的 base。以下高级命令中的读取凭据不得从旧版日志、另一工作区或另一会话拼凑。Git 写入后请重新读取 base。

- 所有必填文本在写入前统一校验：空字符串、全空白、非法类型以及 U+0000（包括 JSON `\u0000` 解码后的空字符）会被拒绝；中文、英文、换行、表情和合法转义保持有效。快速保存、标准保存、增量保存与只改要求共用同一约束；拒绝请求不改变项目文件、不新增记录、回执或索引。
- Git 工作区身份有歧义（`status=conflict` 且带 `workspace_conflicts`）时，写入和正式交接暂停。先只读核对候选记录号、来源标签和完整引用，不要通过删标签、改记录或重签回执来绕过。
- 既有任务的 prepare 和快速保存默认保持项目当前焦点。要切换请显式写 focus=true。草稿沿用旧输出指纹，成果有变化时用 capture 核对并合并到 outputs，重列 artifacts。缺失或停用的文件要从清单移走并说明原因。角色不全的旧档不能轻量保存，快速保存请同时明确 inputs 和 outputs。
- 新增缺失、退役、输入输出角色互换均填写 rechecked。首次缺失核实到什么程度就写到什么程度，勿推测。找回相同内容仍按原规则。未决问题在草稿和快速保存中沿用，解决后显式更新列表或传空数组，并说明依据。
- 保存回执 records 是正式记录数，legacy_count 是旧档数，item_count 是两者合计。兼容字段 total 不用于推断正式记录数。

## 只更新断点

已有进行中任务、文件指纹和依赖未变、无需改阶段或规则时，用增量保存。先核对旧断点，补上本轮改变的字段。状态、输入输出、阶段、规则、期限或业务版本一旦改变，使用下文的完整快速保存或标准保存。

```text
python -B -X utf8 scripts/memory.py delta-save --project "ROOT" --req-json - --brief
```

```json
{"task":"T001","base":"替换为本轮读取值","request":"本轮唯一编号","change":"核到第六批","verify":"抽查十行无误","checkpoint":"第600行","next":"从第601行核对"}
```

task、base、request、change、verify 必填。编号使用 id 命令生成，以免重试时改变。省略的 done、remaining、checkpoint、next 原样保留，变化时要明确更新。只沿用稳定参数和断点，验收、复核、临时规则和授权不继承。增量提交仍生成完整历史断点，节省请求长度。文件或依赖变化时重新核实，禁止仅更新指纹。

快速和增量保存可加 --auto，仅用于已授权的自动存档。对比同任务最近记录，完全相同且不含规则、阶段事件或旧档核查时返回 skipped=true 和已有记录编号，不创建新回执。需要另存时省略 --auto。仅改写措辞仍会产生新记录。增量去重仅对比可沿用的状态，不因省略历史原话或上轮一次性事件另存。

## 记忆的有效范围

项目通用要求用 project，当前任务用 task，特定采用版用 version 和 until，一次性要求用 once。决策写 kind=decision，已否决方案写 kind=rejected 并附原因。把失败条件和结果放入 details.失败尝试，历史经验仅供核查。未决问题放 details.未决问题，解决后在变更中说明并更新列表。随进度替换的定位信息留在断点字段。禁止把临时权限存成长期授权。

## 只改要求

用户只修订已有任务或其项目规则，进度、采用版和验收结论都未变时，先核对 resume 及适用的旧规则。自己生成 request，取本次 base 和 selected 作为 task。通过下面的 quick-save 提交这六项，不要求用户填写。示意值必须替换。

```json
{
  "rules_only": true, "task": "T002", "request": "本次请求编号", "base": "刚读到的校验值",
  "change": "用户要求本任务今后按发货日汇总，原表仍未开工",
  "rules": [{"scope":"task","key":"时间口径","value":"发货日","source":"本轮用户纠正","reason":"按用户明确指定的口径","kind":"correction"}]
}
```

脚本核对原文件指纹和依赖后沿用断点，不切换主任务。若本轮纠正影响已完成部分、需重算、状态变化、旧文件有变化或首次建档，走完整的快速保存，写明哪些结论待复核。只有长期要求、尚未开始业务时，按真实目标记为待开始，不虚构已做步骤。未指定业务目标且只需项目约定时，可用独立的项目约定记录，focus=false，标明只记录约定，无业务动作。项目规则使用 project 范围。相同要求已有效且用户没有要求另存时，直接确认即可。

## 任务别名与标签

快速保存可传 "aliases":["销售报表","年度业绩"] 和 "tags":["销售","Excel"]。使用用户实际采用的名称，不填敏感数据。每类最多 20 项，每项至多 64 个字符。省略时沿用，传空数组清除。标准保存放在 details.awm13 内，可用 prepare 取得原值。

## 防止要求在下一轮消失

先保留用户原意。将需要长期执行的每项要求分别写入 rules，用稳定的 key，例如“退款订单处理”和“时间口径”。改一条只改对应键，撤销用同范围同键的 null 并写清来源。否决写 kind=rejected 并保留原因。只限一次的约定用 once，不放进原始需求。不要把推测写成事实。仅修改规则时，其他进度按最近核实的状态填写，不虚构进展。

每次存档前对照当前要求、已否决路线、采用版与未解阻碍。旧档中 details.原始需求 等在后续省略时仍作为 sources_to_check 展示，去重保留来源。核对后可继续，不必每次抄写。若旧线索多或已有修订，在下一次被授权保存时才整理，将全部仍有效要求逐条写入 rules，撤销项也给出依据。同时可写 details 中的 "已整理原始要求":{"截至":"H000002","依据":"核对前两轮原话，退款排除，时间改为发货日"}。截至编号必须是该任务前一次已确认记录，不能跨任务。此操作使之前线索退出默认摘要，原文仍可检索。只有核完整组才这样做。脚本不能判定语义是否全覆盖。

建议、假设和否决使用独立且可追溯的键，避免同键替代已确认要求。确认采用后才修订正式要求。用户只说“这次”时不更改长期规则。

## 快速保存

```text
python -B -X utf8 scripts/memory.py id
python -B -X utf8 scripts/memory.py quick-save --project "ROOT" --req-json - --brief
```

[请求示例](../assets/quick-request.json)展示无文件任务。用实际内容替换示例，将两个占位值替换为本次唯一的 request（用 id 生成）和刚读取的 base。项目有记录、已初始化分段存储或存在旧档时两者必填，首次建档也建议提供。建议在调用前留存请求 ID，进程丢失输出时仍可查询。不同手动保存用不同 ID，技术重试使用原始请求。上例通过 --req-json - 从标准输入读取 UTF-8 JSON。也可指定请求文件的真实绝对路径。--req-json 的相对路径从进程工作目录解析，标准 save --file 的相对路径则从项目根解析。三种保存命令加 --dry-run 可只校验，不创建项目文件。预演不锁定后续状态，正式保存会再次核对。

- 首次建档写 title、goal 和任务编号 task。省略 task 时沿用现有焦点，全新项目默认 T001。已有记录但无焦点时请明确指定任务。status 默认进行中，既有任务沿用原状态、标题和目标。可用待开始、进行中、暂停、受阻、待确认、待验收、已完成、已取消。支线用独立 ID 和 focus=false，切换为主任务用 true。
- 快速保存也接受 --task、--title、--goal、--status、--level、--request、--input（可重复，按顺序组成 inputs 数组）和 --for-version（对应 version）。与 JSON 同时提供时取值须一致。标准 save 直接在完整正文中填写这些字段。
- change 写本轮变化和原因，done 写累计成果与依据，remaining 写待办、阻碍和在途情况，checkpoint 写最后成功的步骤和具体位置，next 写接手后的第一步或已结束原因，verify 写已核、未核及验收情况。只记录可核对的事实，缺口直接标明。
- inputs 和 outputs 分别列当前所有输入和成果的项目相对路径，使用 / 分隔，同一实际文件只登记一次，不用大小写别名区分角色。自动生成 artifacts。两类都给且另列 artifacts 时必须等于并集。仅提供 artifacts 时保留旧输入角色，其余默认输出。三项均省略时沿用原文件清单。也可提供路径到原 SHA256 的映射以校验早期指纹。只有保存时才核对的文件请注明，无法复核原结论时标为待确认。
- details 记录原话、参数、版本、未决问题和定位信息。持续有效的约束写入 rules。额外字段可放在顶层或 details.awm13，两处取值冲突会被拒绝。level 可为标准、完整、紧急、轻量。除只改要求外，快速保存填写六个交接字段。仅需沿用无变化的交接字段时使用标准流程的 prepare --level 轻量。
- 待验收写 waiting 和 criteria。待验收义务跨暂停、返工、退回和部分通过持续有效。已有验收义务时，首次完成或重新验收必须提供本轮 acceptance。无验收义务的普通任务可直接记录已完成，但不得声称已获用户验收。已完成、已取消都要在 verify 写具体事实。矛盾或不确定的证据先保留为待确认，核实后再提交。只有用户明确通过才能写通过。若用户明确取消验收要求，result 可写“用户取消验收”，仍须记录对象、日期、范围和具体原话依据，不能推测免验。例如 `{"who":"委托方","when":"2026-12-01","result":"通过","scope":"整份清单","evidence":"当日对话明确确认全部条目"}`。退回、部分通过也可记录，不据此标记完成。未改变成果的规则修订无需重放事件，使用 acceptance_history 追溯。不得把“无”等占位词当作证据。修改已验收任务的累计成果、断点或阶段时重新验收，实际新增范围须有覆盖新范围的证据。新增交付或返工后不能复用旧验收证据，空白、标点、全半角的改动不构成新证据。范围未变却修订阶段时，用 rechecked 说明为何仍适用并提供本轮依据。details.参数 和 details.采用版本 属于验收范围，快速保存省略时沿用，变更要明确填写，清除可显式传 null。脚本只能发现结构变化和部分明显矛盾，提交前核对原话与完整范围。
- depends 是上游任务 ID 到已核实记录 ID 的映射。文件或依赖变化填写 rechecked，说明复核结果。missing 和 retired 分别将缺失和停用路径映射到原因。缺失资料用暂停、受阻或待确认，找回后明确提交 missing={} 和新文件清单。与缺失前指纹不一致、无历史指纹、延长或移除有效期均需提供 rechecked。上游规则冲突、受阻、暂停、待确认、待验收或已取消时，不推进依赖它的任务。version 是业务版本，expiry 和 deadline 是 YYYY-MM-DD。
- rules 仅写本轮增改。例如 `[{"scope":"task","key":"交付格式","value":"PDF","source":"本轮用户要求","reason":"印刷","kind":"requirement"}]`。scope 取 project、task、version（另写 until 指定具体版本）、once。相同范围和键按修订更新，value=null 表示撤销。kind 可取 requirement、decision、rejected、preference、fact、idea、hypothesis、correction。不要把提议、推测或否决当成当前要求。

## 分析前已知要保存

```text
python -B -X utf8 scripts/memory.py prepare --project "ROOT" --task T001 --input "数据/原表.csv"
python -B -X utf8 scripts/memory.py capture --project "ROOT" --input "结果/汇总.csv"
python -B -X utf8 scripts/memory.py save --project "ROOT" --file "本轮请求.json" --brief
```

读取输入前用 prepare 取得草稿，多个输入重复 --input。保留原 request、base、输入指纹和依赖 ID。生成成果后用 capture 获得输出指纹，写入 details.awm13.outputs，artifacts 列输入输出并集。补齐草稿中的占位文字，用 save 从标准输入或项目内的相对路径读取完整正文。[标准字段示意](../assets/record.json)仅供参考。

JSON 数字必须是有限值，过大的指数如 1e999 会在写入前被拒绝。重试须保留原参数及 JSON 类型，布尔值与数字不可互换。

## 写入后

检查任务、状态、回执编号和文件变动。简报返回 artifact_changes 计数，完整结果含 changed_since 和 verified_record。快速保存还应检查 check 的 findings、issues_found、privacy 或 error。存档核验只覆盖结构、回执和已登记文件。异常或未核验时按[历史与异常处理](history.md)查证，勿盲目重发。

3.2.0 的底层 `memory.py save` 曾允许必填文本含 U+0000，导致旧读取器无法回读。3.3.0 新写入均拒绝；已经存在的异常记录先运行 `apm.py inspect-legacy --project "ROOT"` 只读定位，可用 `backup --allow-issues --destination NEW` 保留原始字节。确需修复时只用 `apm.py recover-legacy --project "ROOT" --destination NEW_COPY --apply` 生成隔离副本，核对替换后的 `␀`、回执和链后再决定是否切换；原始项目不改。

## 3.3.1/3.3.2/3.4.0/3.4.1 说明

- 被「疑似包含经营数值/账号或个人信息/凭证」拒绝写入时，统一入口 `apm.py` 返回 `status="invalid"`、`error.code="SENSITIVE_CONTENT_REJECTED"`，并在 `error.message` 末尾附「定位：字段 … 命中『…』」（个人信息与凭证原值自动掩码，不回显完整敏感内容）。按定位修改对应字段后沿用同一 `request` 重发即可，无需整条改写。
- 仅在 `next` 明确以「等用户/等指示/待用户」等提示开头时，读取结果返回 `awaiting_user=true`，提醒先向用户汇报断点与候选方案，不自行推进默认任务。
- `start --brief` / `status --brief` / `resume --brief` 输出精简交接视图：`start --brief` 携带 `save` 草稿，`status --brief` 与 `resume --brief` 保留 `base`，三者均如实通过 `files_omitted` 报告被省略的已登记文件数量。
