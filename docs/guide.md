# TraceAgent 使用指南

[返回首页](../README.md) · [执行策略](#执行策略) · [接入 TraceRAG](#接入-tracerag) · [任务追踪](#任务追踪) · [系统架构](#系统架构)

## 首次使用

1. 在对话工作台点击「前往模型管理」，选择服务商，填写模型 ID、根地址和密钥。可先测试连接，再点击「保存并启用」。测试可能产生费用。
2. 返回工作台，点击「新建智能体」，填写名称、执行策略和工具权限并保存。模型需支持 OpenAI 兼容 Chat Completions 接口。仅支持文本的模型请取消所有工具授权。
3. 返回工作台选择智能体，输入任务，按 Enter 发送。更换模型服务商后如不希望发送旧上下文，请新建对话。

未启用模型或重启后缺少密钥时，仍可查看历史会话。重新配置后可继续使用已有智能体。配置校验只检查本地字段，实际可用性请通过「测试连接」验证。

## 离线测试

在「模型管理」的服务商列表选择「离线测试」，点击「保存并启用」。无需密钥或网络，选择自己创建的智能体即可测试。支持四则运算、查询时间、「统计：」后接文本、回顾上一轮问题。三种策略均模拟决策流程，实际调用获授权的本地工具，不执行系统提示词。该选择在重启后保留，切换回真实模型时不会将本版离线测试轮次作为模型上下文。

## 执行策略

![为数据核算智能体设置策略、模型调用上限和工具权限](images/agents.png)

| 策略 | 运行方式 | 适合试验的任务 |
| --- | --- | --- |
| ReAct | 模型根据本轮工具结果决定下一步，直到给出回答 | 先查时间，再按查询结果决定是否需要计算 |
| Plan-and-Execute | 生成最多三步的计划，按顺序执行后汇总 | 分别计算多组数据，再比较结果 |
| Reflection | 初稿阶段可以使用工具，复核和修订阶段不调用工具 | 根据已有证据检查报告是否有遗漏 |

模型调用上限覆盖整轮任务，包括规划、工具反馈后的再次请求和汇总。Reflection 至少需要三次模型调用。若经常触及上限，先在「任务追踪」中检查是否重复调用了同一工具，再决定是否提高上限。

## 工具与 MCP

![工具中心中的 MCP 服务、认证管理和本地计算器测试](images/tools.png)

本地工具同时受全局开关和智能体授权约束。在工具中心点击「本地测试」可以单独检查工具，无需调用模型。

- 在「工具中心 → MCP 服务 → 添加服务」选择 STDIO 或 Streamable HTTP。STDIO 填可执行文件路径，参数单独填写 JSON 数组，例如 ["D:/MCP/server.py"]。连接时会启动本地程序，只添加可信服务。参数会明文保存，请勿放入密钥。
- HTTP 填完整 MCP 端点，如 http://127.0.0.1:8000/mcp 。远程使用 HTTPS，支持无认证、Bearer Token、API Key。
- 点击「连接并保存」发现工具，再在智能体页逐项授权并保存。外部工具默认不授权，调用时会发送对应参数，结果可能发送给模型。离线测试不调用 MCP。
- 每轮任务按需连接服务，结束后释放。若工具有变化，点击「编辑 / 重新发现」后重新授权已变更的工具。停用服务会阻止调用，删除服务清除关联授权。

### MCP 认证管理

1. 在「工具中心 → 认证管理」点击「新建认证」，也可在添加 HTTP 服务时新建。接入 TraceRAG 选择 Bearer Token，仅填 MCP 令牌，不加 Bearer 前缀。API Key 默认使用 X-API-Key，可改成服务指定的认证请求头。
2. 默认「仅本次运行」。重启后保留名称和服务关联，点击「编辑」重新输入密钥。选「持久化到 .env」会明文保存至项目根目录，首次自动创建文件。可自定义 MCP_ 开头的变量名，留空自动生成。已有同名变量不会被接管。请勿改动程序写入的条目标记。
3. 在「MCP 服务 → 添加服务」选择 Streamable HTTP，先填完整端点（例如 https://rag.example.com/mcp），再选择认证，确认地址可信后点击「连接并保存」。同一凭据可绑定多个端点，改地址须重新选择。回到「智能体」授权所需工具。连接成功后才保存服务，单独创建的认证可继续复用。
4. 编辑时密钥留空沿用当前值。改为临时或删除时会移除程序管理的持久化条目。删除关联认证后服务不能调用，需编辑服务重新绑定。已关联的认证类型和请求头锁定，切换类型请新建认证并重新绑定。更换认证或服务地址后需重新授权工具。
5. 收到 401 请检查令牌，403 请检查权限。仅连接可信端点，认证请求不允许改址重定向。认证管理只用于 MCP，不修改模型密钥。离线测试不连接外部服务。

### 接入 TraceRAG

先按 [TraceRAG 服务端指南](https://github.com/GroundhogKing/TraceRAG/blob/main/docs/server.md) 启用 MCP 工具。若已部署公网实例，使用自己的 HTTPS 域名和 MCP 令牌。下表中的公网地址仅为示例。

| TraceAgent 字段 | 填写内容 |
| --- | --- |
| 服务名称 | TraceRAG |
| 传输方式 | Streamable HTTP |
| 服务地址 | `https://rag.example.com/mcp` |
| 身份认证 | 在认证管理中新建的 Bearer Token |

如果服务端开放了 `list_knowledge_bases` 和 `search`，在「智能体」中授权这两个工具。选择支持工具调用的在线模型，在新会话中试问「请列出可用知识库，再检索其中关于安装步骤的资料，注明来源」。在任务追踪中确认是否实际调用了检索工具。工具返回的片段可能被发送给模型服务商，请先确认资料可用于该模型。

连接成功但看不到工具时，检查服务端是否开放 MCP 工具。TraceAgent 当前仅发现工具，不浏览 MCP 资源。工具能列出但未被调用时，依次检查服务全局开关、智能体授权、模型的工具调用能力和离线模式。

## 模型设置与隐私

首次配置时，在项目根目录用 PowerShell 复制模板。已有 `.env` 时以下命令会跳过复制。

```powershell
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
```

只编辑本地 `.env`。例如使用 DeepSeek 时，在 `DEEPSEEK_API_KEY=` 后填入密钥即可使用模板中的默认地址和模型。重启 `TraceAgent.cmd`，在「模型管理」中选择对应服务商，点击「测试连接」和「保存并启用」。只使用离线测试可跳过此步骤。

开源时提交 [.env.example](../.env.example)，所有密钥字段保持为空。`.gitignore` 已忽略本地 `.env`。

- 全局选择模型，每个服务商保留一份模型 ID、根地址和流式设置。界面填写的密钥仅在内存中保存，修改地址不沿用旧密钥。
- 也可以直接设置与模板同名的系统环境变量。请把密钥与对应地址配置在同一来源。界面已保存的地址和模型优先。若地址与密钥对应的地址不同，程序不会沿用该密钥。
- data/workspace.json 为本地明文配置和聊天记录，包含工具参数及结果摘要。重要数据请自行备份。删除智能体后保留原会话供只读。每轮完成、取消或报错后保存，无崩溃中断续跑。
- 远程模型会接收提示词、当前问题、最近三轮成功对话以及本轮执行所需的工具数据。单次只运行一个任务，120 秒运行超时不计入「已暂停」时长。停止会取消本地等待，远端服务可能已产生费用。

## 任务追踪

对话工作台右侧默认显示最新一轮。多轮会话可用下拉框切换轮次。追踪数据随会话保存，旧记录仍可查看原日志。

- 耗时从运行时启动计至任务结束，扣除已暂停的时间。各步骤横条表示该步骤占本轮耗时的比例。初始化和清理也计入总耗时。
- Token 取自模型接口的 usage。蓝色和绿色分别表示输入和输出。流式响应通常在末尾才返回用量。部分请求缺失用量时仅显示已知小计与覆盖次数，全部未知显示「—」。离线测试显示 0。
- 任务状态和各步骤状态分别展示。工具报错后模型仍可能继续并完成任务。流式接口明确以 400 或 422 拒绝 stream_options 时，同一模型实例会移除该参数重试一次，计作同一个模型步骤。
- run_trace.py 通过 TRACE 事件发送 JSON 快照，记录毫秒耗时、步骤名称、状态和用量。trace_view.py 负责展示。追踪快照不包含提示词、工具参数或模型正文，原执行日志仍保留工具摘要。

## 暂停与恢复

在工作台点击「暂停」，任务到达下一个检查点时从「正在暂停」变为「已暂停」。点击「恢复」从原位置继续，也可直接停止。三种策略和离线测试均支持。暂停仅在当前进程内有效，不撤销已发出的模型请求或工具调用。流式响应在读取下一段时挂起，远端仍可能生成内容、计费或关闭连接。

## 系统架构

```mermaid
flowchart TD
    UI["桌面工作台"] --> Worker["Worker 后台线程"]
    Worker --> Control["RunController 状态机"]
    Control --> Runtime["Agent Runtime"]
    Runtime --> Strategy["执行策略"]
    Strategy --> Model["ChatModel"]
    Strategy --> Loop["工具调用循环"]
    Loop --> Model
    Loop --> Local["本地工具"]
    Loop --> MCP["MCP 客户端"]
    Auth["凭据管理"] --> MCP
    Runtime --> Trace["RunTrace"]
    Trace --> Bus["任务事件总线"]
    Control --> Bus
    Strategy --> Bus
    Bus --> Worker
    Worker -->|Qt 信号| UI
```

每轮任务独享一条事件总线。Worker 在后台线程启动 asyncio，订阅状态、日志、工具、流式文本和追踪事件，结束时退订。事件处理器在发布线程同步执行，耗时操作会阻塞任务。运行时不依赖 Qt。

| 代码入口 | 职责 |
| --- | --- |
| [__main__.py](../agent_studio/__main__.py) | 启动应用，锁定项目根目录，防止重复运行 |
| [desktop.py](../agent_studio/desktop.py) · [theme.py](../agent_studio/theme.py) | 桌面交互、后台线程、工作区和主题 |
| [runtime.py](../agent_studio/runtime.py) · [strategies.py](../agent_studio/strategies.py) | 执行策略、调用预算和工具循环 |
| [state_machine.py](../agent_studio/state_machine.py) · [event_bus.py](../agent_studio/event_bus.py) | 任务状态、暂停检查点、发布与订阅 |
| [models.py](../agent_studio/models.py) | 模型配置、Chat Completions、流式响应和工具参数拼接 |
| [mcp_tools.py](../agent_studio/mcp_tools.py) · [credentials.py](../agent_studio/credentials.py) | MCP 会话、工具发现、参数校验与凭据管理 |
| [run_trace.py](../agent_studio/run_trace.py) · [trace_view.py](../agent_studio/trace_view.py) | 采集执行数据，展示步骤耗时及 Token 用量 |

## 回归测试

在项目根目录安装依赖后，运行以下 PowerShell 命令。Ruff 仅用于开发检查。

~~~powershell
.\.venv\Scripts\python.exe -m pip install ruff
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m unittest -v
~~~

[测试用例](../tests/) 使用临时工作区、模拟模型响应和本机 MCP 服务，无需真实密钥。测试需要能够启动本地子进程和监听回环端口。[Windows 工作流](../.github/workflows/desktop.yml) 在推送、拉取请求或手动触发时执行相同检查。

提交前用 `git status --short` 与 `git diff --cached` 核对文件，避免提交个人工作区、令牌或含私有对话的截图。

## 许可证

[MIT License](../LICENSE) · Copyright (c) 2026 TraceAgent contributors
