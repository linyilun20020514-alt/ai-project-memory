# 换 Agent 继续

在可信安装目录运行 scripts/apm.py。下面示例中的 ROOT 是同一项目绝对路径。所有样例仅用于说明，保存真实任务时换成本轮实际内容。

## 先读一次

```text
python -B -X utf8 "SKILL_DIR/scripts/apm.py" start --project "ROOT"
```

start 只读。data.current 是当前任务，files 是相关文件和角色，rules 是有效要求，context 保留交接备注、关联任务和未决事项。can_continue 决定是否可以在已有授权内续做。

**“继续”快车道（默认用法）**：用户只说“继续”或“交接”时运行 `start --brief`（也可用于 `status --brief` / `resume --brief`）：只返回交接字段、规则键名和 `save` 草稿，不返回文件清单，体积约为完整版的 1/4。随后：

1. 看 `awaiting_user`：为真（next 以“等用户/等指示/待用户”开头）说明上次停在等用户决定，**只回报不断言**：上次到哪、卡什么、给 2–3 个候选下一步（各带预计耗时和产物），然后停下等用户选。
2. `awaiting_user` 为假且用户本轮给了具体指令，才按现有规则核对后继续；继续时先用已有脚本/指标文件，只读探查设预算（约 8 轮或 10 分钟），超时先给一页结论再决定。
3. 小交付直接做完；只有“是否该做/做哪条”这类方向性选择才问用户。

示例：`python -B -X utf8 "SKILL_DIR/scripts/apm.py" start --project "ROOT" --brief`。切换电脑时必须同时迁移原业务文件和记忆，并核实路径和来源。确认是正确的新副本后按迁移指南处理身份，不要默默合并两个副本。

项目已开启时，把本次返回的 data.save 原样展开为下一次写入的三个字段。每个不同阶段重新 start 一次。人工重试沿用同一请求。第一次启用前先运行 enable。只授权一次保存且 needs_init 为真时，运行 init 再 start，无需写入项目指引。

## 一次保存

```text
python -B -X utf8 "SKILL_DIR/scripts/apm.py" note --project "ROOT" --req-json -
```

JSON 用标准输入传递。不要在项目里长期留存请求正文。下面是首次保存的字段示例。

```json
{
  "task": "T001",
  "request": "替换为本次返回的request",
  "base": "替换为本次返回的base",
  "goal": "核对本月退货清单",
  "done": "已逐行核对前两批，保留两条待核项",
  "remaining": "第三批以及两条待核项",
  "checkpoint": "清单.xlsx 的退货表，第 208 行已核对",
  "next": "从第 209 行开始对照物流回执",
  "verify": "抽查 20 行与物流回执一致，尚未复核第三批",
  "outputs": ["清单.xlsx"],
  "notes": "两条待核项已在工作表标黄"
}
```

后续可省略 goal、title、status 和未变化的文件清单。变化的文件必须实际复核并给出 rechecked。传了 outputs 或 inputs 时要保留仍然有效的全部旧文件，移除文件要说明原因。没有测试时 verify 写清尚未验证的部分。复杂规则、阶段、验收和文件角色按[完整保存](save.md)执行。note 不支持 rules_only，使用 checkpoint 保存仅规则更新。

不要在 note 中擅自覆盖一个已完成的任务。要开启不同任务，先 status --full 确认任务编号未占用，用新的 task、title、goal 和实际状态执行 checkpoint。用 start --task 编号回到其他已有任务。发现 review_required 或文件变化时，用 resume --full 核对文件和来源，确实重新验证后才用 checkpoint 和 rechecked 更新。出现真实争议时只询问影响下一步的具体事实。

## 旧 Git 标签

新记录使用完整分支名或完整 commit。旧 branch:heads/... 可能指向两个分支，删除其中一个也不能证明归属。遇到 workspace_conflicts，停止自动续做。先在原分支核对原件、备份和业务事实。只有用户明确确认某条历史记录的归属后，才可在原项目运行以下预览并在核实后加 --apply。

```text
python -B -X utf8 "SKILL_DIR/scripts/apm.py" confirm-branch --project "ROOT" --record H000001 --ref refs/heads/main
```

必须位于已确认的真实分支。确认文件单独存入 工作区索引/AWM/confirmed-branches/，按原始记录字节摘要绑定，禁止覆盖其他确认。不会重写原记录或回执。确认后重新 start。不要用删除标签、切换到 detached HEAD 或删除元数据来跳过冲突。

## 可见范围

已有项目文件可直接传给 start，它沿父目录寻找最近的记忆，到 Git 根目录或用户主目录即停止。文件只关联一个当前任务时优先接手该任务。关联多个任务时按本轮要求指定 --task，无法判断才问用户。file_match 为 project_only 时仅找到了项目，请先核实文件与当前任务的关系。保存时用返回的 data.root。

多个 Agent 能接上的是已写入的进度和已落盘的文件，当前聊天、未保存编辑、授权以及后台任务不会跟随转移。
