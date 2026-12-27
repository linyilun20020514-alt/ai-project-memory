# 开启与暂停项目记忆

只在用户明确要求本项目持续记录时开启。默认仅在明确要求时手动保存。默认向本项目的 AGENTS.md 追加一个带边界标记的短区块。如果已经存在 AGENTS.override.md，优先使用该文件。只有用户明确指定且对应 Agent 会读取该文件时，才使用 --guide CLAUDE.md 或 --guide GEMINI.md。不要遍历全局配置。指引原文若有冲突，先核实并保留原件。

```text
python -B -X utf8 "SKILL_DIR/scripts/apm.py" enable --project "ROOT" --dry-run
python -B -X utf8 "SKILL_DIR/scripts/apm.py" enable --project "ROOT"
```

关闭时用同名的 `disable` 只移除本功能添加的受管区块，其余指引与全部记忆原样保留（先 `--dry-run` 预览；区块被人工改写时返回 `GUIDE_CONFLICT`，不会硬删）：

```text
python -B -X utf8 "SKILL_DIR/scripts/apm.py" disable --project "ROOT" --dry-run
python -B -X utf8 "SKILL_DIR/scripts/apm.py" disable --project "ROOT"
```

首次启用会初始化本地记忆并在项目指引末尾追加受管区块。不会覆盖原文，相同区块重复运行不重复添加。已有旧版或编辑过的区块时先核查；旧区块仍可使用时无需替换。不要自动改全局设置，不要把指引复制到其他项目。提醒用户本地明文位于 工作区索引/，项目同步、共享目录或 Git 跟踪会影响隐私。不得自动上传或提交。仅在获得授权时单独配置忽略规则。

接手时先 start。只在确认目标、决定、阻塞、验证结果或采用文件发生实质变化后合并保存，避免每个小动作都留一条记录。重要里程碑及时落盘。只问进度时不保存。失败明确说明本轮未保存的内容，禁止重做已完成的外部动作。相关命令见[换 Agent 继续](session.md)。

“这次不要保存”立即暂停本轮自动记录，不改任何开关。“关闭自动记忆”立即停止后续自动存档。只移除本功能添加且内容未被人工改写的完整标记区块，从 ai-project-memory:start 至 ai-project-memory:end 含边界。保留其余原文和所有记忆。关闭前后核对文件差异。无法核对时暂停并说明，勿删除整个用户指引。

自动行为取决于接手的 Agent 是否读到项目指引和可信技能。没有守护进程、云同步或自动抓取聊天。无法加载指引的 Agent，可显式要求它用同一个已安装技能恢复当前项目。受保护项目按[保护流程](protection.md)处理。
