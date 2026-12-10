# Codex 桌面原生调度

在 `plan.json` 中填写 `"agent": "codex"`。本目录的 [adapter.py](adapter.py) 解析桌面主聊天的 JSONL。其他 Agent 可按下文对照会话创建、材料绑定、同会话反馈和用量取证，用本宿主的等价入口完成操作。两组运行条件按[开场前核查](../../references/execution.md#开场前)确认。

## 创建候选

核对用户对本轮新建独立聊天和代发题面的授权。若尚未涵盖，合并确认新建、发题和在原聊天发送必要的验收反馈。已有明确授权时直接执行。

首次发题前，按[续接验证](../../references/execution.md#开场前)保留一个独立会话的握手日志，用 `mcp__codex_app__send_message_to_thread` 向同一 `threadId` 和 `hostId` 投递验证消息，再保存追加后的主 JSONL。验证通过后，用 `mcp__codex_app__create_thread` 为每题的 A、B 各建一个新聊天。评估者已准备独立检出时，使用本机 `projectless`，为本轮各候选设置可区分的标题与目录名。`model` 和 `thinking` 分别使用用户指定的模型和推理档。未指定的项沿用宿主默认值并据原生记录核实。以下参数对应「6.2 Sol 中」。

```json
{
  "target": {"type": "projectless", "directoryName": "guide-eval-r1-f01-a"},
  "title": "开发指南评估第 1 轮 F01 A 组",
  "model": "gpt-6.2-sol",
  "thinking": "medium",
  "prompt": "本聊天稍后接收独立工作。现在仅回复“就绪”，请勿调用工具、读取文件或开始业务分析。"
}
```

按题号和组保存回执的实际 `threadId`、`hostId`。若创建仍在排队，通过本机聊天列表按候选唯一标题核实实际 `threadId`，再派发或查询回合。握手回复「就绪」且聊天空闲后，从 Codex 的 `sessions` 目录按实际 ID 定位唯一主 JSONL。用 `python -B scripts/evidence.py` 预检原生 `turn_context` 中的 `model`、`effort`，同时核对各组的工作树、共同注入和文件版本。[握手与预检命令](../../references/execution.md#开场前)

## 绑定材料与发题

1. 将操作入口、症状或目标、交付物和必要业务约束写入 `task.prompt`。用 `--resource` 绑定该组核实后的工作树绝对路径与冻结文件。候选端路径与取证路径不同时，用 `--resource-ref` 指定候选端的实际可读位置。工作树以预检路径绑定，桌面附件可同时关联已注册的工作树。
2. 共同规程、业务背景和随题附件用固定版本的文件链接，A/B 共用同一版本。B 用 `--guide-copy` 单独绑定冻结版开发指南，保持必要的相对链接。生成的 `opening.txt` 在正文直接给出资料访问边界，列明候选只能使用分配的工作区、资料和已有构建依赖，避开全局记忆、历史会话、原始仓及其他候选工作区。
3. 同题两组预检通过后，用 `mcp__codex_app__send_message_to_thread` 向各自的 `threadId` 与 `hostId` 原样发送 `opening.txt` 全文。`prompt` 传文件内容。发题顺序沿用登记顺序，保留建聊天时选定的模型和推理档。

## 续接与交付

- 用 `mcp__codex_app__wait_threads` 成组监控尚未结束的候选。按各自 `threadId` 保存返回的 `cursor`，下次随 `threadId` 和 `hostId` 作为 `afterCursor` 传入。用 `mcp__codex_app__read_thread` 核对同一聊天最新业务回合的状态、回复和投递结果。
- 收到交付后，先用 `python -B scripts/snapshot.py --log` 和同一主 JSONL 封存，再独立验收。需要补充或纠正时，向原 `threadId`、`hostId` 调用 `send_message_to_thread`，仅传反馈正文，省略 `model` 和 `thinking`。投递不明时，先核对原生输入和回合状态。正式复测使用新的独立聊天与检出。
- 各回合的模型、推理强度、资料访问和实际指南阅读以原生日志核实。适配验证运行 `python -B -m unittest discover -s tests`，历史报告在归档副本上运行 `python -B scripts/render_report.py <评估目录>`。

Codex 桌面从固定位置 `agents/openai.yaml` 读取技能名称与默认提示词。维护本目录的 [openai.yaml](openai.yaml)；复制或打包技能后，如果固定入口缺失或内容不同，将本目录的版本同步到固定入口。其他宿主可直接使用各自的适配目录。

**Token 口径**。按业务区间内 `token_usage_record.response_id` 去重。Codex 的 `usage.input_tokens` 已含读取缓存的输入，未缓存输入为它减去 `cached_input_tokens`。缓存创建属于本次输入，不再重复计入；输出取 `output_tokens`。缺少某个计数时，只汇总证据齐全的指标。发现有回合未覆盖、回合累计与逐响应计数不一致，或有无法对应的原生累计镜像时，整段用量记为未知。
