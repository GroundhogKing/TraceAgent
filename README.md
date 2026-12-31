# TraceAgent

**TraceAgent 是一款可以逐步查看智能体执行过程的 Windows 桌面应用。** 在同一个工作台里配置智能体、连接 MCP 工具，按对话轮次查看每一步的状态、耗时和 Token 用量。

Windows 桌面端 · Python 3.11+ · PySide6 · asyncio · LangGraph · OpenAI 兼容接口 · MCP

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

## 记忆管理

所有智能体和工作区共享一份全局记忆。智能体的读取和自动写入开关默认关闭。开启写入后，明确要求记住、纠正信息或累计 10 个有效轮次时，后台增量提取用户偏好、事实、情景、经验和规则。记忆管理页只展示和搜索正文。

全局最多保留 100 条生效记忆。超限时，系统按重要度、可信度、近 30 天主动搜索使用频率和重复确认次数评分，低分条目退出展示和检索，后台保留历史记录。

开启读取后，会话首次在线请求会带上精简的全局记忆摘要。模型根据任务决定是否调用 `search_memory` 补查，普通请求无需固定检索。每次搜索由本地 BGE-M3 和 BM25 各取最多 4 条，按两路原顺序拼接。首次安装向量模型可执行 `.\.venv\Scripts\python.exe setup_models.py`，也可[从本地文件安装](docs/guide.md#记忆管理)。模型缺失时仍可使用 BM25。向量计算无需联网，提取和整合会使用当前在线对话模型。

## 接入模型与工具

在线任务在本机通过 LangGraph 编排，无需部署图服务或配置 LangSmith 账号。TraceAgent 继续在本地管理上下文、预算检查点和执行追踪。升级后首次启动会检查并安装缺失的依赖。

### 如何比较三种工作流范式？

在「智能体」里选择工作流范式，点击「查看状态图」可在本地预览 LangGraph 节点与分支，无需调用模型或工具。

在「模型管理」配置支持 Chat Completions 和工具调用的模型，测试连接后保存并启用。用同一个问题分别试验 [ReAct、Plan-and-Execute 和 Reflection](docs/guide.md#工作流范式)，在[任务追踪](docs/guide.md#任务追踪)中比较模型调用次数和耗时。服务商未返回 Token 用量时会标明缺失。

### 如何让智能体检索 TraceRAG？

在「工具中心」添加 STDIO 或 Streamable HTTP 服务，发现工具后到「智能体」按服务授权。公网 [TraceRAG](https://github.com/GroundhogKing/TraceRAG) 可使用 HTTPS 端点与 Bearer Token，详见[接入示例](docs/guide.md#接入-tracerag)。

模型密钥、会话记录和 MCP 凭据的保存方式见[模型设置与隐私](docs/guide.md#模型设置与隐私)。请勿公开个人 `.env`、`data/`、`workspace/` 和工作区内的 `.traceagent/`。

[使用指南](docs/guide.md) · [系统架构](docs/guide.md#系统架构) · [模型配置示例](.env.example) · [回归测试](docs/guide.md#回归测试) · [MIT 许可证](LICENSE)
