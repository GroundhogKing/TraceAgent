# TraceAgent

**TraceAgent 是一款可以逐步查看智能体执行过程的 Windows 桌面应用。** 在同一个工作台里配置智能体、连接 MCP 工具，按对话轮次查看每一步的状态、耗时和 Token 用量。

Windows 桌面端 · Python 3.11+ · PySide6 · asyncio · OpenAI 兼容接口 · MCP

![离线执行两轮计算，右侧展示规划、工具调用和汇总耗时](docs/images/workbench.png)

## 快速启动

安装 Python 3.11 或更高版本，推荐 3.13。在项目根目录双击 `TraceAgent.cmd`，首次启动会创建虚拟环境并联网安装依赖。也可在 PowerShell 中手动启动。

~~~powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m agent_studio
~~~

保留 `python main.py` 入口。移动目录前请关闭程序，移动后重新创建虚拟环境。

## 不用 API Key 跑一次任务

1. 在「模型管理」里选择「离线测试」，点击「保存并启用」。
2. 在「智能体」中新建「数据核算」，选择 Plan-and-Execute，保留计算器授权并保存。首次启动时智能体列表为空。
3. 回到「对话工作台」，选中该智能体，依次发送 `计算 (128 + 64) × 12` 和 `计算 2304 ÷ 8`。两轮结果应为 2304 和 288。
4. 在右侧「任务追踪」切换轮次。「概览」汇总调用次数和耗时，点击「步骤」可查看规划、计算和汇总的执行顺序。离线模式模拟模型决策，实际运行本地工具，因此 Token 用量为 0。

智能体回答支持 [Markdown 排版](docs/guide.md#对话排版)，包括标题、列表、代码块和表格。

## 会话工作区与上下文

对话顶部的进度条在运行时显示当前主请求占用，结束后按会话保留内容重新估算。悬停可查看用量、剩余容量和数据来源。

在「对话工作台」为当前会话选择工作区。未指定时使用项目下的 `workspace/`。TraceAgent 在工作区的 `.traceagent/` 目录保存摘要、大型工具结果和任务检查点，选择目录不会授予模型浏览其他文件的权限。

「智能体」中可设置 32 K–1 M 的上下文，默认 256 K。在线任务失败或超时后，可在原会话补充说明或输入「继续」。在线会话自动压缩长历史，任务达到累计预算保护阈值后可点击「继续任务」。打开「任务追踪 → 上下文」可查看单次请求的窗口占用和主要构成。多轮对话选择「全部轮次」可查看峰值上下文、累计耗时和 Token 消耗。详见[工作区与上下文](docs/guide.md#工作区与上下文)。

## 接入模型与工具

### 如何比较三种执行策略？

在「模型管理」配置支持 Chat Completions 和工具调用的模型，测试连接后保存并启用。用同一个问题分别试验 [ReAct、Plan-and-Execute 和 Reflection](docs/guide.md#执行策略)，在[任务追踪](docs/guide.md#任务追踪)中比较模型调用次数和耗时。服务商未返回 Token 用量时会标明缺失。

### 如何让智能体检索 TraceRAG？

在「工具中心」添加 STDIO 或 Streamable HTTP 服务，发现工具后到「智能体」按服务授权。公网 [TraceRAG](https://github.com/GroundhogKing/TraceRAG) 可使用 HTTPS 端点与 Bearer Token，详见[接入示例](docs/guide.md#接入-tracerag)。

模型密钥、会话记录和 MCP 凭据的保存方式见[模型设置与隐私](docs/guide.md#模型设置与隐私)。请勿公开个人 `.env`、`data/`、`workspace/` 和工作区内的 `.traceagent/`。

[使用指南](docs/guide.md) · [系统架构](docs/guide.md#系统架构) · [模型配置示例](.env.example) · [回归测试](docs/guide.md#回归测试) · [MIT 许可证](LICENSE)
