# Agent Console

Agent Console 是一个面向本地可信环境的 LangChain 多 Agent + RAG 工作台。它把对话模型、知识库、浏览器/桌面自动化、MCP 工具和本地文件工作区组合成一个可观察、可扩展的控制台。

主 Agent 负责路由和工具调用，Skills 子 Agent 按需读取技能文档。托管工作区把规划、执行、验收、发布拆成可恢复步骤。每次发布都能对照实际下载文件，工具重试和历史分叉也能用故障脚本复现。

**[最近更新 · PR #43](https://github.com/ichliebewxy/Agent_Console/pull/43)**

- **知识库** 新增 [GEPA 提示词优化](#gepa-提示词优化)。可以比较新旧判分规则，确认后再启用。开发者也可用 [`optimize_text`](#用-python-优化其他文本) 接入自己的样本和评分函数。
- **模型连接** 修复了共享 ChatDeepSeek 客户端忽略 `CHAT_BASE_URL` 的问题。使用自建服务或网关时，请在升级前核对[模型服务地址](#配置说明)。
- **仓库清理** 移除了根目录的 `circuit.kicad_pcb`、`circuit.kicad_pro` 和 `circuit.kicad_sch`。

**从结果读代码**　[评测协议与原始结果](evals/README.md) · [工作流恢复原理](#工具重试与历史分叉) · [检索与索引迁移](#稀疏索引版本与迁移) · [面试演示手卡](docs/agent-review/interview.md) · [近期面经与取样说明](docs/interviews/README.md)

| 可以验证的问题 | 本地结果 | 入口 |
| --- | --- | --- |
| 模型声称完成，文件真的合格吗？ | 直接执行和工作流各回放 30 个固定候选。每条路径的错误候选放行数从 15/18 降到 4/18，正确候选均保留 12/12。 | [逐条判分](evals/agent_results.json) |
| 重试多读一次会重复提交吗？从历史分叉会拿到旧文件吗？ | 模拟超时后两次尝试只产生 1 次写入。分叉后原链接下载 `new-1`，新链接和当前会话文件均为 `new-2`。 | [重试脚本](docs/agent-review/probe_retry.py) · [分叉脚本](docs/agent-review/probe_fork.py) |
| 同一批任务是否值得拆步骤？ | 24 组短任务配对，直接执行正确交付 22 次，工作流 20 次。两条路径 P50 分别为 1.51 秒和 10.70 秒。 | [模型评测](evals/README.md#真实模型配对试验) |
| 早期约束和跨会话记忆仍然可见吗？ | 有损摘要下的原文可见数从 1/7 提高到 6/7，本地记忆注入符合预期 11/11。 | [记忆实验](evals/MEMORY.md) |
| 模型能否自行批准一次外部操作？ | 需要审批的工具在没有有效通道时拒绝执行，Docker 模式禁用 MCP 并对命令使用临时副本。 | [审批测试](backend/tests/test_tool_approvals.py) · [容器实验](evals/ISOLATION.md) |
| 前五名能找齐回答需要的全部证据吗？ | 将 5 份项目技术文档通过上传接口切成 91 个叶块。24 道有答案题中，纯向量找齐 21 道，混合检索 22 道，混合加父块 23 道。另列 8 道无答案题。 | [LangSmith 实测](#langsmith-检索评测) · [32 题逐题对照](evals/manuals/RANKS.md) |
| 稀疏编码升级带来多大变化？ | 本地 BGE-M3 和 Milvus，45 道有答案的合成题中，Hit@5 稀疏单路 23 → 36，混合 42 → 44，dense 单路 45。 | [60 道原题、入库原文与排名](evals/retrieval/README.md) · [问题 CSV](evals/retrieval/questions.csv) · [语料 TXT](evals/retrieval/synthetic.txt) |

交付实验使用固定候选衡量规则的拦截能力。检索实验分别报告前五名中至少命中一段和找齐全部标注证据的题数。实验没有评价最终回答的正确性。

> 适用范围：个人开发机、内网实验环境和受信任的单机部署。当前没有账号或租户系统。可选 Docker 隔离只覆盖命令进程，后端仍在本地运行。若部署到公网，必须在反向代理或身份层增加认证、限流和访问控制。

## 目录

- [核心亮点](#核心亮点)
- [GEPA 提示词优化](#gepa-提示词优化)
  - [用 Python 优化其他文本](#用-python-优化其他文本)
- [Goal 模式与循环熔断](#goal-模式与循环熔断)
- [工具重试与历史分叉](#工具重试与历史分叉)
- [运行指标与费用估算](#运行指标与费用估算)
- [系统架构](#系统架构)
- [运行逻辑](#运行逻辑)
- [OpenCLI Skill 详解](#opencli-skill-详解)
- [目录与文件职责](#目录与文件职责)
- [运行数据与持久化文件](#运行数据与持久化文件)
- [部署前置条件](#部署前置条件)
- [完整部署步骤](#完整部署步骤)
- [配置说明](#配置说明)
- [首次使用](#首次使用)
- [主要 API](#主要-api)
- [安全边界](#安全边界)
- [常见问题与排障](#常见问题与排障)
- [开发与测试](#开发与测试)
  - [LangSmith 检索评测](#langsmith-检索评测)

## 核心亮点

| 能力 | 说明 |
| --- | --- |
| 流式对话 | `/chat/stream` 使用 SSE 输出内容、工具与检索轨迹、验收结果、运行指标和可下载产物。 |
| LangChain 主 Agent | 基于 `create_agent` 统一管理模型、工具、消息历史、同步调用和异步流式调用。 |
| Skills 渐进披露 | 启动时只扫描 `SKILL.md` 的 YAML 元数据；小 Agent 选中技能后才加载正文和 references，避免上下文膨胀。 |
| OpenCLI 封装 | 不把动态 registry 的大量命令硬编码成主 Agent 工具，而是以 `opencli` Skill + 审查 Bash 的方式调用。 |
| 动态 MCP | `backend/mcp_servers.json` 是 MCP server 的唯一配置源；启动时发现工具并转换为 LangChain tools。 |
| 分层 RAG | 文档生成 L1/L2 父块和 L3 叶子块；叶子块入 Milvus，父块保存在本地 DocStore，检索时自动向上合并上下文。 |
| 混合检索 | BGE-M3 dense embedding + BM25 sparse embedding + Milvus Hybrid Search + RRF 融合，可选接入 rerank API。 |
| 查询扩展 | 初始召回相关性不足时，LangGraph 自动选择 Step-back、HyDE 或 complex 策略再次召回。 |
| [GEPA 提示词优化](#gepa-提示词优化) | 根据公开样例的判分错误改写知识库相关性规则，对比候选，手动启用或恢复。 |
| `.doc` 兼容 | `.docx` 走 OpenXML；旧版二进制 `.doc` 在 Windows 优先使用 Word COM，并降级到 LibreOffice/antiword。中文路径会先复制到 ASCII 临时路径。 |
| 运行文件夹 | 可以选择服务所在电脑的本地文件夹，直接运行命令和编辑文件；也可以不选文件夹，使用独立的 `agent_workspace/sessions/<session-key>/`。下载产物保存在当前工作目录的 `deliverables/`。 |
| 工具权限 | 会话默认采用宽松权限，允许绝对路径、父目录访问、常规本地命令与 shell 组合；可切换为受限权限或 Docker 命令隔离，另可勾选命令与文件写入逐次审批。系统破坏类命令和高风险 OpenCLI 仍被拦截。 |
| 检索诊断 | 区分未命中、检索失败、部分分支失败和重排回退。无引用时也显示对应的检索状态。 |
| Goal 模式 | `/goal 完成条件` 保存会话目标。可选的交付检查通过后，独立判断器再评估目标的其余要求。 |
| 任务中心 | 按当前用户列出各会话的工作流，优先显示等待处理的任务。详情包含步骤验收结果、已提交的文件和检查点记录。 |
| 调用上限 | 每次请求共享 100 轮 Agent 模型调用预算。工具调用另有默认 250 次上限，工作流每次执行步骤时重置工具预算。 |
| Durable Plan-and-Execute | 默认在托管会话中为多步骤请求或带验收条件的普通请求启用工作流。每个 run 使用独立 `thread_id` 和 SQLite 检查点。选择本地文件夹或进入 Goal 模式时由主 Agent 直接执行。 |
| 分范围记忆（mem0） | 每个会话独立选择用户、项目、会话记忆的读取范围与默认写入范围。 |

## GEPA 提示词优化

知识库检索后，判分模型对**整批首轮片段**给出一次判断。判 `yes` 时直接用这批片段回答，判 `no` 时排除首轮结果并改写问题重新检索。[GEPA](https://github.com/gepa-ai/gepa) 根据判分错误改写相关性规则。主 Agent 的系统提示、工具权限和检索索引保持不变。

### 在控制台运行一次优化

1. 使用 Python 3.12–3.14 执行 `uv sync --frozen`，按[部署说明](#完整部署步骤)配置 `CHAT_API_KEY` 并启动服务。打开 **知识库 → GEPA 提示词优化**，核对判分模型 `GRADE_MODEL`、反思模型 `GEPA_REFLECTION_MODEL` 和当前判分规则。
2. 选择 1–10 轮，点「开始优化」并确认。**模型调用可能收费。** 首次可选 1 轮，最多调用 41 次。默认 3 轮最多 75 次。关闭页面后任务继续运行，重新进入可查看进度。点「停止优化」后不再发起新请求，已发出的请求可能仍会计费。
3. 展开候选查看规则、来源和验证分。候选内容有变化、验证集准确率严格提高、留出集准确率未下降且当前规则仍与起始版本一致时，才可点「启用最佳提示词」。任务完成不会自动切换规则。
4. 确认启用后，所有会话的后续检索立即使用新规则。点「恢复内置提示词」会移除 `data/grade_rule.txt`，回到随代码发布的默认规则。如需保留上一版自定义规则，请先另存。

每个服务进程同时只运行一项优化任务。请使用单进程部署，确保页面刷新后仍能查询同一任务。新任务开始或服务重启会清除上次评测结果，已启用的规则仍保存在本地。

### 如何解读分数和调用次数

优化使用 [32 道公开手册题](evals/manuals/cases.json)和[检索存档](evals/manuals/results.json)中混合检索加父块的前 5 个片段。配置的模型会收到判分规则、公开题目、片段或训练反馈。优化任务不读取会话历史或用户上传文档。

[样本构造脚本](evals/gepa_cases.py)按单证据、双证据、无答案分层。命中至少一条标注证据就应判 `yes`，例如 [M04](evals/manuals/RANKS.md#双证据) 只命中两条中的一条，也应保留。无答案题应判 `no`。无法解析的输出计为判错。

| 样本 | 用途 | 模型调用上限 |
| --- | --- | --- |
| 训练集 16 题 | 每轮取 4 题，将片段、判分、预期和反馈交给反思模型，用同一批题比较新旧规则。 | 每轮 4 次原规则判分、1 次反思、4 次新规则判分 |
| 验证集 8 题 | 起始规则先跑一遍。新规则在训练小批次上严格提高后，才进入整组验证。 | 起始 8 次，每轮最多再加 8 次 |
| 留出集 8 题 | 搜索结束后复核起始规则和验证集最佳规则。若起始规则胜出，只测一次。 | 总计最多 16 次 |

GEPA 根据逐题验证分维护 Pareto 前沿，从中选择下一轮要改写的规则。训练小批次全对时可跳过改写，因此实际调用次数可能低于 `24 + 17 × 轮数`。优化任务对每次模型请求设置 90 秒超时，关闭客户端自动重试。

验证集和留出集各 8 题，一道题就会让准确率变化 12.5 个百分点。分数只衡量这批题的证据判断，不能据此推断最终回答质量。[离线回归](evals/test_gepa_optimizer.py)使用真实 GEPA 引擎和固定模型响应，仅验证搜索与选优流程。

### 用 Python 优化其他文本

在仓库根目录运行下面的示例。它用固定的反思回复模拟一次按钮文案改写，无需密钥、网络或 Milvus，也不会修改知识库规则。

```python
from backend.prompt_optimizer import optimize_text

def evaluate(text, required):
    hit = required in text
    return float(hit), {"要求包含": required, "实际文案": text, "符合要求": hit}

result = optimize_text(
    "下载",
    train=["CSV"],
    validation=["下载 CSV"],
    test=["下载"],
    evaluate=evaluate,
    reflect=lambda prompt: "下载 CSV",
    rounds=1,
)
best = result["candidates"][result["best_index"]]
print(best["prompt"], best["validation_score"])  # 下载 CSV 1.0
```

接入自己的任务时，给 [`optimize_text`](backend/prompt_optimizer.py) 提供互不重叠的训练、验证和留出样本。`evaluate` 返回 0–1 分和反馈字典，`reflect` 接收包含训练反馈的提示词并返回候选文本。自定义函数的模型调用和费用由调用方控制。

在仓库根目录执行以下命令可离线检查样本划分、候选选择、调用预算和规则恢复。

```powershell
uv run --frozen python -B -m pytest -q evals/test_gepa_cases.py evals/test_gepa_optimizer.py backend/tests/test_prompt_optimization.py
```

## Goal 模式与循环熔断

在聊天框输入 `/goal 完成条件` 即可设定当前会话的目标并立即开始执行。例如：`/goal 修复登录测试，直到 pytest tests/auth 的退出码为 0`。主 Agent 完成一轮后，独立、无工具的判断器查看该轮对话和工具结果；条件未满足时，将缺口反馈给 Agent 继续执行。Goal 模式直接使用主 Agent，不经过 Plan-and-Execute 工作流。

输入 `/goal` 查看当前条件、状态、判断次数和最近原因；输入 `/goal clear` 清除。目标保存在会话元数据中，完成、无法完成或熔断后停止自动续轮。判断器出错时也会停止本次自动续轮，并保留目标供用户查看或继续。

在对话顶部展开「验收条件」即可为当次请求添加检查。`/chat` 和 `/chat/stream` 也接受可选的 `acceptance_checks` 数组。

| 条件 | 请求示例 | 通过标准 |
| --- | --- | --- |
| 文件可读取 | `{"kind":"file_exists","path":"report.md"}` | 在当前工作目录的 `deliverables/` 下打开并读取指定文件。 |
| 文件非空 | `{"kind":"file_nonempty","path":"report.md"}` | 至少 1 字节。只写空格也会通过。 |
| 表格包含列 | `{"kind":"table_columns","path":"results.csv","columns":["name","total"]}` | UTF-8 CSV、TSV 的表头，或 XLSX 首个工作表的首行，包含所有指定列名。 |
| 表格数据 | `{"kind":"table_data","path":"rows.csv","columns":["id","value"],"min_rows":2,"unique_by":"id"}` | 检查指定列与可选唯一键存在、表头无歧义、数据单元格非空。跳过全空行，`min_rows` 默认 1，最多扫描 100,000 行数据。 |
| 测试通过 | `{"kind":"test_exit_code","command":"pytest tests/test_report.py"}` | 验收器在步骤工作目录中按会话命令权限执行指定测试，取得退出码 0。 |

请求明确写出「生成 report.md」这类具名文件时，会自动添加 `file_exists`。API 显式传入数组时采用所列条件，空数组可关闭本次自动识别。工作流把检查分配到涉及该文件或测试的最后一个步骤，其余检查在最后一步执行。后续步骤提交前会复验先前已通过的条件。表格结构合格仍可能出现错误数值或合计，需用独立程序验证业务结果。

检查失败时，工作流停在该步骤。打开「任务中心 → 等我处理」，查看缺少的文件、列名或退出码，点击「重做此步骤」。同页可下载该运行已提交的文件，展开检查点记录查看恢复位置。Goal 的验收失败会保存在会话中，可在聊天卡片点击「重新执行并验收」，也可输入 `/goal retry`。执行仍使用当前请求，重新打开页面后可从已保存的工作流检查点继续。

每次聊天请求最多允许 **100 次 Agent 模型调用**，主 Agent、Goal 自动续轮和 Skills 子 Agent 共享计数。第 101 次调用前熔断。一次模型回复中调用多个工具仍只算一轮。规划、反思、Goal 判断器等独立模型调用不受该上限约束。`AGENT_TOOL_CALL_LIMIT` 单独限制工具调用次数，工作流每次进入步骤执行器都会重置。

托管工作流触发轮次上限后会保留本次用量和 `cycle_limit` 原因，停在“等我处理”。本步骤尚未验收的文件不会发布，也不会消耗新的自动重试次数。用户可以核实后重做或终止。

## 工具重试与历史分叉

| 操作 | 运行与文件如何变化 |
| --- | --- |
| `POST /runs/{run_id}/resume` | 原地继续同一次运行。提交当前 `checkpoint_id` 可防止重复操作，旧检查点返回 409。必需验收不允许跳过。 |
| `POST /runs/{run_id}/fork` | 传入历史 `checkpoint_id`，创建独立的 `run_id`、检查点线程和工作区，记录 `parent_run_id` 与 `fork_checkpoint_id`。创建时会把分叉起点发布为当前会话可见版本。`continue_run` 默认 `false`，设为 `true` 可继续执行后续节点。 |
| `POST /runs/{run_id}/rollback` | 与 `fork` 共用实现，同样返回子运行。源运行及其已提交文件的签名下载链接保留。 |

[工具封装](backend/tool_instrumentation.py)为每次调用生成独立的 `call_id`。托管步骤内的写操作按运行、步骤、工具名、规范化参数摘要及本次尝试中相同操作的出现次数查找持久回执。重试时插入读取不会改变写入的匹配位置，同一次尝试中两次相同写入仍会分别执行。`read_file`、`glob`、知识库检索等读取重新执行，避免复用旧数据。

工具已返回成功、随后模型超时，可以重放成功回执。若上次写入状态为 `started` 或 `unknown`，工作流会暂停并提示核对外部系统。**只有确认操作未发生后才点「核对后重试」**，API 需显式传 `{"action":"retry","checkpoint_id":"当前检查点 ID"}`。已执行或无法确认时应终止并人工对账。此时禁止用改写步骤、跳过或分叉绕开确认。

[工作区事务](backend/workspace_transaction.py)记录验收时的产物 SHA-256，发布前核对文件，内容变化时暂停并报告 `artifact_mismatch`。历史草稿若已被新尝试替换，应改从步骤执行前的检查点分叉。原运行和子运行共享会话的可见入口，各自的下载链接指向对应的提交版本。历史分叉可能重新执行外部操作。托管文件恢复无法撤销已发出的外部请求，也不涵盖本地项目目录或绝对路径写入。

## 运行指标与费用估算

`/chat` 响应与 `/chat/stream` 的 `metrics` 事件提供运行统计，工作流还可在 `GET /runs/{run_id}` 的 `state.metrics` 读取。任务中心展示模型与工具用量、重放次数及节点明细。新工作流的 `prepare_context` 包含图执行前的历史压缩。原地恢复累加，分叉从空计量开始。节点明细保留最近 128 条，总计覆盖已记录的所有节点。工作流的 `elapsed_ms` 汇总节点计时，人工等待时间不计入。

[计量模块](backend/run_metrics.py)通过模型回调和工具事件计数。`model_calls` 是跟踪到的模型调用，`reported_calls` 是提供有效 token 用量的调用。`tool_calls` 统计实际开始事件，成功回执重放单列为 `replayed`。这些指标不包含原始提示和工具参数。工具轨迹、会话历史和回执可能含敏感数据，分享前需脱敏。

按模型名在 `.env` 配置每百万输入和输出 token 单价，所有模型使用同一币种。下列数字为**虚构示例**，使用前请替换成实际报价。

```dotenv
MODEL_PRICES_PER_MILLION='{"deepseek-v4-flash":{"input":1.23,"output":4.56}}'
```

`estimated_cost` 按输入、输出 token 和对应单价估算。无模型调用、缺少用量、调用报错导致用量未知或缺少相应报价时显示 `null`。该值不覆盖外部工具收费，也不能用于供应商账单核销。

## 长期记忆（mem0）

**两种向量存储各自负责什么？** 上传的文档由 `milvus_writer.py` 写入 Milvus，`rag_utils.py` 读取文档向量与稀疏索引。跨会话偏好和事实由 `memory_service.py` 交给 mem0，使用 `MEM0_DIR/qdrant` 下的本地 Qdrant 和 `history.db`。本地记忆无需单独运行 Qdrant 容器。两条链路复用 BGE-M3，但文件、索引和备份各自独立。

主 Agent 通过 `backend/memory_service.py` 接入 mem0 记忆层。每个会话可以独立选择可读范围和默认写入范围：

- **分层上下文**：同一 `session_id` 下的真实对话历史持续加载，多步工作流也会携带该历史；历史过长时摘要早期内容，无需依赖长期记忆来串起当前对话。
- **轮后写入**：当前聊天路径只对具有长期价值的用户消息做后台记忆抽取，写入该会话配置的默认范围；默认是当前会话。用户可以在配置中心改为用户或项目范围。
- **上下文召回**：新一轮对话开始前，仅检索当前会话允许读取的用户、项目、会话 namespace，去重并限制注入长度；项目 namespace 同时包含用户 ID，避免同名项目串用。
- **本地化存储**：全部落在 `data/mem0/`（默认），包括本地 Qdrant 向量库与 SQLite 历史库；不依赖外部服务，模型使用项目已有的 `BAAI/bge-m3` 本地嵌入，DeepSeek 负责事实抽取。遥测默认关闭（`MEM0_TELEMETRY=False`）。
- **手动管理**：前端“记忆”面板可按当前会话允许的范围查看、新增、编辑、删除或清空记忆。原有 `/memory/{user_id}` 接口仍管理用户范围。

记忆配置已有代码默认值，通常不需要写入 `.env`。如需要覆盖，可使用 `MEMORY_ENABLED`、`MEM0_DIR`、`MEM0_MODEL` 和 `MEM0_TOP_K`。

> 安装说明：mem0 及其本地 Qdrant 依赖已纳入 `pyproject.toml` 和 `uv.lock`，使用 `uv sync --frozen` 即可按锁定版本安装。

## 会话资源隔离

`backend/session_resources.py` 持久化会话资源配置。`skill_resolver.py` 计算本轮可见的 Skill，`memory_scope.py` 计算 mem0 namespace，`resource_context.py` 组装本轮模型上下文。对话历史仍由 `ConversationStorage` 按 `user_id/session_id` 保存。

会话配置保存在 `data/session_resources.json`。配置中心可设置项目 ID、会话 Skill 清单、记忆读取范围和默认写入范围。`skills: null` 表示继承安装目录及用户/项目默认绑定，空数组表示禁用全部 Skill。用户与项目的 Skill 覆盖规则保存在 `data/skill_bindings.json`；按用户 → 项目 → 会话的顺序解析，项目绑定使用同一用户内的项目 ID。Skill 正文仍在调用 `load_skill` 时才加载，`read_skill_resource` 也会再次检查当前会话的可见清单。切换会话配置后，下一轮从持久化的用户/助手消息重新组装资源上下文；工作流的 `history` 字段保存本轮历史视图，规划和执行步骤会重新解析资源。此前助手的回答或对话摘要可能已经包含旧资源的信息，要求严格切换时应新建会话。

主要 API：

| 操作 | 路径 |
| --- | --- |
| 查看/替换会话资源配置 | `GET/PUT /sessions/{user_id}/{session_id}/resources` |
| 查看/替换用户 Skill 默认绑定 | `GET/PUT /skill-bindings/{user_id}` |
| 查看/替换项目 Skill 默认绑定 | `GET/PUT /skill-bindings/{user_id}/projects/{project_id}` |
| 管理当前会话授权范围的记忆 | `GET/POST/DELETE /memory/session/{user_id}/{session_id}/{scope}` |
| 编辑或删除范围内的一条记忆 | `PUT/DELETE /memory/session/{user_id}/{session_id}/{scope}/{memory_id}` |

`PUT /sessions/.../resources` 示例：

```json
{"project_id":"crm","skills":["pdf"],"memory_read_scopes":["user","project","session"],"memory_write_scope":"session"}
```

同一接口支持 `workspace_dir`、`permission_mode` 和 `approve_local_tools`。文件夹为已存在的绝对目录，传 `null` 或空白字符串使用托管会话目录。路径不影响记忆的 `project_id`。旧配置沿用宽松权限，未开启可选审批。

### 运行模式和一次性审批

| 模式 | 文件与命令行为 |
|---|---|
| `relaxed`（默认） | 允许访问本地路径并在主机上运行常规命令，仅用于可信任务。 |
| `restricted` | 文件工具检查工作目录，命令采用白名单，仍在主机上运行。 |
| `sandbox` | 仅托管目录，禁止外部 MCP 工具调用。命令和测试退出码验收使用一次性 Linux 容器，无宿主目录挂载，无外部网络。Docker 不可用时直接失败。 |

在配置中心选择 Docker 沙箱并保存会解除当前会话对本地文件夹的绑定。文件工具负责持久化，命令对临时副本的更改随容器销毁。开发机需预先缓存 `python:3.12-alpine`，自定义可信镜像可配置 `AGENT_SANDBOX_IMAGE`。详见[镜像、预算与验证方法](evals/ISOLATION.md)。

勾选“执行命令或写入文件前逐次确认”后，`bash`、写入和编辑工具会等待决策。MCP 工具调用和需要授权的 OpenCLI 操作始终要求确认。显式禁止的操作也不能通过审批放行。工具参数中的授权字段只表示模型判断，无法代替点击确认。浏览器会展示工具、会话、工作区及参数。请检查命令和文件内容，避免把凭据写进工具参数。常见密钥字段会在审批预览中隐藏，命令文本和其它工具日志可能包含明文。

API 客户端应为每次聊天或恢复生成新的随机 32 字节密钥，编码为 64 个小写十六进制字符。只通过 `X-Approval-Key` 请求头传递，避免写进 URL、持久化存储或访问日志。

1. 向 `POST /chat`、`POST /chat/stream` 或 `POST /runs/{run_id}/resume` 发起带该头的请求。
2. 并发请求 `GET /sessions/{user_id}/{session_id}/approvals`，使用相同请求头，核对返回的 `pending`。
3. 向 `POST /sessions/{user_id}/{session_id}/approvals/{id}` 发送同一请求头和 `{"approve":true}` 或 `{"approve":false}`。一次决策仅对应一个待执行调用。过期、串会话、通道不匹配或重复决策返回 409。

审批仅适用于单进程本地部署。待处理请求保留在内存中，90 秒未确认则拒绝。缺少通道时受保护的调用直接拒绝。审批密钥只绑定本次调用，无法替代用户身份认证。运行指标分开显示通过、未通过和等待耗时。并发等待按重叠时间合并，执行耗时扣除等待，工具累计耗时包含等待。

项目 Skill 绑定示例：`{"bindings":{"pdf":false,"code-review":true}}`。这仍是面向本地可信环境的逻辑隔离；`user_id` 来自请求参数，部署到多用户环境前必须增加身份认证，并由服务端确定用户和项目归属。

## 系统架构

### 总体组件

```mermaid
flowchart LR
  User[用户 / Vue 控制台] -->|HTTP + SSE| FastAPI[FastAPI 应用]
  FastAPI --> Chat[Chat 路由]
  FastAPI --> KBAPI[文档路由]
  FastAPI -->|手动启动| GEPA[GEPA 提示词优化]
  Samples[公开手册题与检索存档] --> GEPA
  GEPA -->|用户确认启用| Rule[知识库判分规则]
  FastAPI --> ConfigAPI[运行配置路由]
  FastAPI --> SessionAPI[会话与 Artifact 路由]

  Chat --> MainAgent[LangChain 主 Agent]
  MainAgent --> Core[固定工具: bash / read / write / edit / glob]
  MainAgent --> Review[review: 只审查不执行]
  MainAgent --> RAGTool[search_knowledge_base]
  MainAgent --> SkillGateway[load_subagent / delegate_to_skill_agent]
  MainAgent --> MCPTools[启动发现的 MCP tools]

  SkillGateway --> SkillAgent[skills_specialist]
  SkillAgent --> Catalog[Skill catalog]
  Catalog --> SkillBody[按需加载 SKILL.md / references]
  SkillAgent --> OpenCLI[OpenCLI 经审查 Bash 执行]
  SkillAgent --> SessionFS[当前会话工作区]

  RAGTool --> RAG[LangGraph RAG pipeline]
  Rule --> RAG
  RAG --> Embed[BGE-M3 dense + BM25 sparse]
  Embed --> Milvus[Milvus standalone]
  RAG --> ParentStore[parent_chunks.json]
  RAG --> Rerank[可选 rerank]

  Core --> Audit[bash_audit.json]
  MCPTools --> FailureLog[tool_failures.json]
  MainAgent --> History[data/customer_service_history.json]
  SessionFS --> Artifacts[Artifacts HMAC 下载]
  MainAgent -->|content / rag_step / tool_step / trace / metrics / artifacts| User
```

### 启动生命周期

`backend/app.py` 的 FastAPI lifespan 按以下顺序初始化：

1. 检查并恢复中断的工作区提交，在后台线程预热 BGE embedding 模型。
2. 校验模型实际输出维度是否等于 `MILVUS_DENSE_DIM`；不一致直接终止启动，避免向量维度污染集合。
3. 扫描 `AGENT_SKILLS_DIR`，建立 Skills catalog，并把元数据同步到 `backend/config.json`。
4. 读取 `backend/mcp_servers.json`，发现已启用 MCP server 的工具；失败只记录错误并继续启动。
5. 初始化 LangChain 主 Agent，把固定工具、Skills 工具、subagent 网关和已发现 MCP 工具装配到工具面。
6. 初始化工作流检查点服务。若启用记忆，启动后台预热任务。应用通过挂载的 `frontend/` 静态目录提供 Web 控制台。

推荐启动命令如下；它会正确触发 lifespan：

```powershell
uv run uvicorn backend.app:app --host 127.0.0.1 --port 8080
```

`main.py` 目前只是打印 LangChain 版本，不是 Web 服务入口。

### 对话与工具流程

1. 前端将 `message/user_id/session_id` POST 到 `/chat/stream`。
2. `ConversationStorage` 读取历史消息；历史过长时先摘要早期消息，并重置本轮 RAG/工具计数器。
3. 主 Agent 先自行判断是直接回答、查询知识库、使用本地工具、调用 MCP，还是委派给 `skills_specialist`。
4. `tool_instrumentation.py` 记录工具事件。直接执行时通过 SSE 队列发送，工作流在步骤执行节点返回后转发事件。
5. 主 Agent 的最终文本以 `content` 事件流式返回；模型节点变化时发送 `content_boundary`，前端将多个回答片段显示为独立消息块。
6. 正常执行结束时按需发送 `acceptance`、`trace`，保存消息和运行信息，再返回可用的 `metrics`、`artifacts` 和 `[DONE]`。

SSE 事件类型：

| 类型 | 含义 |
| --- | --- |
| `content` | 增量回答文本。 |
| `content_boundary` | 主 Agent 模型消息边界，前端开始新的回答片段。 |
| `rag_step` | 知识库召回、评分、改写、auto-merging 等阶段。 |
| `tool_step` | 工具开始、完成、失败或达到上限。`step.replayed=true` 表示重放已有回执。 |
| `workflow` | 运行 ID、状态、能否恢复及需要人工处理的中断。 |
| `plan` | 规划器拆解出的子任务清单与各自状态。 |
| `plan_step` | 规划、执行、反省、完成等阶段的进度标记。 |
| `execute` | 单个子任务状态变更（in_progress / done / failed）。 |
| `reflect` | 反省结论（continue / complete / stop）与计划调整说明。 |
| `acceptance` | 直接执行或 Goal 模式的验收结果。工作流的检查结果见 `execute.check_results` 与运行详情。 |
| `trace` | RAG 检索状态和引用片段。检索异常或空结果也可携带轨迹。 |
| `metrics` | `{"type":"metrics","metrics":{...}}`，含模型调用、用量、工具计数、计时及可选费用。 |
| `artifacts` | 直接执行返回会话交付文件，工作流返回当前运行已提交的产物。 |
| `error` | 流式过程中发生的模型或工具错误。 |
| `[DONE]` | 流结束标记。 |

### RAG/知识库流程

```mermaid
flowchart TD
  Upload[上传文件 <= 50MB] --> Stage[临时文件 staging]
  Stage --> Parse[DocumentLoader 解析]
  Parse --> Split[L1/L2/L3 分层切块]
  Split --> Parent[L1/L2 -> parent_chunks.json]
  Split --> Leaf[L3 叶子块]
  Leaf --> Dense[BGE-M3 dense]
  Leaf --> Sparse[BM25 sparse]
  Dense --> Write[MilvusWriter]
  Sparse --> Write

  Query[用户问题] --> Hybrid[Milvus dense+sparse hybrid search]
  Hybrid -->|检索失败| Unavailable[报告不可用]
  Hybrid --> RRF[RRF 融合]
  RRF --> Merge[auto-merging: L3 -> L2 -> L1]
  Merge --> Rerank[可选 rerank]
  Rerank -->|有片段| Grade[按当前规则对整批片段判分]
  Rerank -->|无片段| Expand[Step-back / HyDE / complex]
  Grade -->|yes| Answer[交给模型生成]
  Grade -->|no 排除首轮结果| Expand
  Grade -->|输出无法解析 保留首轮结果| Expand
  Grade -->|模型未配置或调用失败| Answer
  Expand --> Fusion[扩展召回与跨分支 RRF]
  Fusion --> Original[按原问题可选重排后交给模型]
```

同名文档更新时，先暂存并解析，按独立版本写入 `data/documents/.versions/<version>/<filename>`、Milvus 叶子块和本地父块。成功后更新 SQLite 活动版本指针，检索与文档列表按该指针过滤。切换前失败仍能使用旧版本，清理失败会登记为待处理。支持格式为 `.pdf`、`.docx`、`.doc`、`.pptx`、`.ppt`、`.xlsx`、`.xls`、`.csv`、`.txt`。

排查[判分规则](#gepa-提示词优化)是否生效时，同时看 `rag_trace.grade_score` 和 `rag_trace.grade_route`。模型输出无法解析时，`unknown` 配合 `rewrite_question` 表示保留首轮片段并扩展检索。未配置判分模型时，`unknown` 配合 `generate_answer` 表示直接使用首轮片段。模型调用异常时会记录 `error` 并保留首轮片段。

`rag_trace.retrieval_mode` 可以区分下面几种情况。

| 标记 | 含义与处理 |
| --- | --- |
| `hybrid` / `dense` | 有稀疏词项时走 Milvus 双路检索并用 RRF 融合。查询稀疏向量为空时只走 dense。 |
| `hybrid_empty` / `dense_empty` | 查询执行成功但没有相关片段，初次空召回可触发查询扩展。 |
| `failed` | 检索不可用，无法判断知识库是否有答案。初次检索失败时跳过问题改写。 |
| `partial` | 部分扩展分支出错，仍有可用证据。`retrieval_branches` 记录各分支状态。 |

扩展检索对可用分支执行 RRF，排除已被相关性判级明确否决的初始证据。可选重排以原问题为准。`rerank_attempted` 表示发起请求，`rerank_applied` 表示实际采用结果。收到 503、空结果或非法排名时保留原顺序并记录 `rerank_error`。

### 稀疏索引版本与迁移

[稀疏编码](backend/embedding.py)在新词表上默认使用 v2，保留 `E1001`、`STM32F103` 和 `v1.2.3` 等完整标识。文档侧只存饱和词频（BM25 的 `b=0`），查询侧按当前语料统计计算一次 IDF。新增文档后，旧文档的存储权重不依赖原批次的语料统计。已有 v1 词表继续使用 v1 编码，包含后续写入。若词表损坏或版本不支持，先恢复匹配的备份。

**已有集合切换到 v2 需要重建稀疏索引。** 词表中的词项编号必须与 Milvus 稀疏维度对应。保留旧词表和集合的配对，避免单独删除词表或直接改版本号。

使用[重建脚本](backend/rag_reindex.py)可复用原有 dense 向量。保持现有源库配置，在仓库根目录先预检。目标集合和词表路径均须尚未创建。

```powershell
.\.venv\Scripts\python.exe backend/rag_reindex.py --target-collection embeddings_bge_m3_v2 --target-state data/bm25_v2.json
```

1. 核对输出的源集合、目标、向量维度和 `active_leaf_count`。暂停文档写入，备份原配置、旧集合、词表、`data/document_versions.sqlite3`、`data/parent_chunks.json` 和源文件。
2. 在同一命令末尾加 `--apply`。脚本复制活动叶块并重建稀疏向量，核对数量和活动版本，再发布词表。失败时请保留旧配置，检查目标是否已部分写入。
3. 看到 `created: true` 后，按输出成对修改 `MILVUS_COLLECTION` 和 `BM25_STATE_PATH` 并重启。核对文档列表、相近型号检索和 `rag_trace.sparse_version=2` 后恢复写入。未新增写入时可成对切回旧配置。脚本不会自动切换应用或删除旧集合。

## 运行逻辑

下图展示一轮普通托管对话和多轮上下文传递。默认开启 `PLAN_EXECUTE_ENABLED` 时，多步骤任务或带验收条件的请求进入可恢复工作流，其余问题直接交给主 Agent。Goal 模式和选定本地文件夹的请求走直接执行。

### 端到端运行时序

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户/浏览器
    participant F as 前端 chat.js
    participant R as FastAPI /chat/stream
    participant A as 主 Agent (agent.py)
    participant W as 工作流 (workflow_graph)
    participant T as 工具层 (Core/MCP/RAG/Skill)
    participant S as ConversationStorage
    participant M as mem0 长期记忆
    participant X as 后台记忆写入

    U->>F: 输入消息
    F->>R: POST /chat/stream(message, user_id, session_id)
    R->>A: chat_with_agent_stream()
    A->>S: load(user_id, session_id) 读取历史
    S-->>A: 历史消息（超过条数或字符上限时摘要早期消息）
    A->>M: search_scoped_context 仅检索授权范围
    M-->>A: 带来源的相关记忆（仅本轮注入）
    alt 简单问答（未命中多步骤门控）
        A->>T: create_agent 按会话恢复上下文并处理新消息
        loop 工具调用（上限 AGENT_TOOL_CALL_LIMIT）
            T-->>A: tool_step / rag_step 事件
        end
        A-->>R: SSE content / content_boundary
    else 多步骤任务（plan-and-execute）
        A->>W: initial_workflow_state(history) + astream
        W->>W: 规划(重新解析资源) → 选择步骤 → 事务 → 执行步骤(重新解析资源)
        loop 每个子任务
            W->>T: execute_workflow_step(历史 + step 指令) → agent.ainvoke
            T-->>W: 步骤结果 / tool_events
        end
        W->>W: 校验 → 提交或补偿 → 反省 → 收尾
        W-->>A: SSE plan / execute / reflect / content
    end
    A->>S: save(历史 + 当前 + 回答) 持久化
    opt 用户消息具有长期记忆价值
        A->>X: 异步提交用户消息
        X->>M: 写入配置指定的 namespace（默认会话）
    end
    A-->>R: SSE trace(如有RAG) / metrics / artifacts / [DONE]
    R-->>F: 流式事件（text/event-stream）
    F-->>U: 渲染回答 + 工具/RAG 轨迹
```

### 多轮上下文流转

```mermaid
flowchart TD
    A[用户和会话 ID] --> B[读取原始对话]
    B --> C{历史超过 50 条或含本轮请求超过 50000 字符}
    C -->|是| D[摘要和用户约束摘录 + 近期对话]
    C -->|否| E[完整历史]
    D --> F{本轮执行方式}
    E --> F
    F -->|普通聊天| G{检查点与历史视图一致}
    G -->|是| H[沿用 thread_id 只提交新消息]
    G -->|否| I[用历史视图和新消息重建线程]
    H --> J[主 Agent 通过动态提示读取本轮资源]
    I --> J
    F -->|Goal 或直接验收| J
    F -->|工作流| K[按 run_id 保存进度 每步重新解析资源]
    J --> L[保存原始请求和最终回复]
    K --> L
    L --> B
```

[主 Agent](backend/agent_factory.py) 通过 LangChain [create_agent](https://docs.langchain.com/oss/python/langchain/agents) 配置[短期记忆](https://docs.langchain.com/oss/python/langchain/short-term-memory) 和[运行时上下文](https://docs.langchain.com/oss/python/langchain/context-engineering)。客户端继续传 `user_id` 和 `session_id`，无需管理检查点。

- **连续对话**　`/chat` 与 `/chat/stream` 共用 [SessionAgent](backend/chat_sessions.py)。服务端根据两个 ID 生成 `chat:` 开头的 `thread_id`。检查点与本轮历史的角色、内容和顺序一致时，只向 Agent 传入新增消息。模型仍能看到之前的对话。
- **历史与恢复**　`ConversationStorage` 保存完整对话和回复元数据。`InMemorySaver` 在普通聊天结束时保存对话历史视图和最终回复，最多保留 32 个空闲会话。重启、淘汰、历史修订或摘要变化后，从持久化历史重建。删除会话会清理对应线程。流式调用失败或中途取消时，未完成的回答不会成为下轮上下文。
- **临时资源**　工作目录、权限、Skill 目录和按范围召回的 mem0 记忆通过 `context_schema=SessionContext` 传入。`@dynamic_prompt` 在模型调用时注入这些信息，`@after_agent` 在保存普通聊天检查点前去掉工具中间消息。助手主动引用的内容仍会随回复保存。
- **长对话和任务**　历史超过 50 条，或连同本轮请求序列化后超过 50,000 字符时，沿用增量摘要、用户原话摘录和近期消息。Goal 续轮和直接验收使用各自的执行记录。工作流将历史视图存入 `WorkflowState.history`，用独立的 `run_id` 和 SQLite 检查点恢复。任务的最终回复会进入后续对话。

在项目根目录执行 `python -B -m unittest discover -s backend/tests -p "test_chat_sessions.py" -v`，可用离线模型通过 FastAPI 路由验证多轮对话、会话隔离、历史恢复、资源切换和异常清理。

## OpenCLI Skill 详解

### 为什么用 Skill 封装

OpenCLI 的 registry 是动态的，命令数量和参数会随版本、站点 adapter、浏览器扩展而变化。项目不把 1300+ 命令硬编码到主 Agent，而是把 OpenCLI 的使用规范、发现流程和安全边界封装到 `agent_workspace/skills/opencli`，由 `skills_specialist` 在需要时加载。

调用链是：

```text
主 Agent 判断需要网页/浏览器/下载能力
  -> delegate_to_skill_agent(完整任务)
  -> skills_specialist 阅读 catalog
  -> load_skill("opencli")
  -> read_skill_resource("opencli", "references/<name>.md")
  -> opencli list / --help 获取 live registry 与精确参数
  -> review / bash 进行权限审查和执行
  -> 返回证据、命令、权限级别和生成文件
```

### OpenCLI Skill 包结构

```text
agent_workspace/skills/opencli/
├── SKILL.md
├── agents/
│   └── openai.yaml
└── references/
    ├── app-control.md
    ├── browser.md
    ├── cli-surface.md
    ├── downloads.md
    ├── library-api.md
    ├── permissions.md
    ├── search-routing.md
    └── setup-and-doctor.md
```

| 文件 | 作用 |
| --- | --- |
| `SKILL.md` | 定义触发条件、发现优先工作流、Bash 执行要求、权限原则、浏览器 invariant 和结果报告格式。它要求先查 live registry，再读取精确 help，禁止凭记忆猜参数。 |
| `references/cli-surface.md` | 顶层 CLI、registry 查询、输出格式、通用参数、退出码和命令发现方式。 |
| `references/browser.md` | 浏览器 session、页面 `state`、refs 交互、extract、截图、网络请求和验证顺序。 |
| `references/search-routing.md` | 公开搜索、站点查询、热门/趋势和登录态网站之间的路由选择。 |
| `references/downloads.md` | 下载、导出、截图和缓存的落盘规则；要求输出到当前会话目录。 |
| `references/app-control.md` | Electron/CDP 和桌面应用控制，包括连接、窗口/页面状态和交互边界。 |
| `references/permissions.md` | OpenCLI 的 `read`、`write`、`P4` 等访问级别，以及哪些动作需要用户明确授权。 |
| `references/setup-and-doctor.md` | OpenCLI 安装、daemon、Browser Bridge、`opencli doctor` 和常见环境诊断。 |
| `references/library-api.md` | Node library/API exports 的查询方式，适合需要程序化调用而不是 CLI 的场景。 |
| `agents/openai.yaml` | Skill 在客户端中的展示名称、短描述和默认提示，不参与运行时工具执行。 |

### OpenCLI 的标准工作流

1. 初次或不熟悉的任务先运行 `opencli --version`、`opencli list -f json`。
2. 按意图、站点、`access`、`strategy` 和 `browser` 字段筛选，不把整个 registry 放入上下文。
3. 读取 `opencli <site-or-app> --help -f yaml` 和具体命令的 `--help -f yaml`。
4. 浏览器任务使用一个独立命名 session：先 `open/bind`，再读 `state`，使用返回的 refs 做一次交互，再读 `state` 验证。
5. 下载、导出、截图和缓存必须写入当前 `agent_workspace/sessions/<session-key>/`，并向主 Agent 返回相对路径。
6. 使用 `-f json` 执行并验证退出码和结果结构，最后报告实际命令、access 级别、验证结果和生成文件。

示例（手动诊断）：

```powershell
opencli doctor
opencli list -f json
opencli browser lcagent open https://www.bilibili.com
opencli browser lcagent state
```

### OpenCLI 权限与安全

- registry 标记为 `access=read` 的查询可声明 `opencli_access="read"`。若移除模型声明后策略要求审批，仍等待本次人工确认。
- 登录、刷新登录态、点击、输入、发布、发消息、关注、上传、删除、归档、支付、插件安装和任意 `eval` 属于副作用；只有委派任务明确要求时才允许，并设置 `user_authorized_side_effect=true`。
- P4 命令、高风险删除/上传/eval/auto-approve、公开 daemon（`0.0.0.0`/`--public`）会被 `bash_tool.py` 拒绝。
- 不输出 cookie、Authorization header、私有网络响应体或下载文件内容，除非用户明确要求。
- 不绕过验证码、付费墙、权限控制、浏览器风控或网站条款。

Windows 下 URL 中的 `&` 是 `cmd.exe` 的命令分隔符；通过 Bash 执行 OpenCLI 时必须把完整 URL 用引号包住。

## 目录与文件职责

### 顶层文件

| 路径 | 作用 |
| --- | --- |
| `pyproject.toml` | Python 项目元数据、Python 版本要求（>=3.12）、运行依赖和可选 `study` 依赖。 |
| `uv.lock` | uv 锁定的完整依赖版本，部署时由 `uv sync` 使用。 |
| `.env.example` | 环境变量模板；复制为 `.env` 后填写真实 Key，`.env` 不提交。 |
| `docker-compose.yml` | 启动 etcd、MinIO、Milvus standalone 和可选 Attu；不启动 FastAPI。 |
| `main.py` | 当前只打印 LangChain 版本，不是 Web 服务入口。 |
| `README.md` | 本项目架构、部署、运维和开发说明。 |
| `evals/` | 交付回放、模型配对、Milvus 检索、记忆与命令隔离实验、逐条结果和回归入口。 |
| `docs/agent-review/`、`docs/interviews/` | 故障复现实验、面试演示手卡与招聘调研资料。 |
| `agent_workspace/README.md` | Skill 包目录约定、运行工作区隔离和迁移来源说明。 |

### 后端入口、路由与数据模型

| 路径 | 作用 |
| --- | --- |
| `backend/app.py` | 创建 FastAPI 应用、lifespan 初始化、CORS、静态文件挂载和 uvicorn 入口。 |
| `backend/api.py` | 聚合聊天、配置、会话、工作流、Artifact 和文档等路由。 |
| `backend/schemas.py` | Pydantic 请求/响应模型，约束聊天、文档、MCP、Skill、会话和 Artifact 数据结构。 |
| `backend/routes_chat.py` | `/chat` 和 `/chat/stream`；将模型异常转换为 HTTP/SSE 错误。 |
| `backend/routes_documents.py` | 文档上传、列表、删除；扩展名/文件名/50MB 校验、staging、解析和 Milvus 写入。 |
| [`backend/routes_optimization.py`](backend/routes_optimization.py) | 管理 GEPA 任务、模型调用上限、停止请求、规则启用与恢复。 |
| `backend/routes_config.py` | MCP/Skill 增删、配置刷新和主 Agent 热重载。 |
| `backend/routes_sessions.py` | 历史会话列表、消息读取和会话删除；删除时同步清理会话工作区。 |
| `backend/routes_runs.py` | 工作流状态、检查点历史、人工恢复和回滚/分叉 API。 |
| `backend/routes_artifacts.py` | Artifact 列表和 HMAC token 校验后的安全下载。 |
| `backend/encoding_utils.py` | Windows stdout/stderr 编码保护和安全打印，减少中文/emoji 引起的 GBK 日志错误。 |

### Agent、工具与运行时

| 路径 | 作用 |
| --- | --- |
| `backend/agent.py` | 维护主 Agent 生命周期与会话锁，选择运行路径，共用普通和流式聊天的准备、收尾流程。 |
| `backend/agent_factory.py` | 装配模型、工具、中间件和规划器可见的工具目录。 |
| `backend/chat_sessions.py` | 生成对话线程 ID，管理短期检查点，通过动态提示注入本轮资源。 |
| `backend/chat_turn.py` | 保存单轮输入和结果，执行直接调用、Goal 及工作流步骤，聚合验收证据。 |
| `backend/chat_stream.py` | 将模型片段、工具进度及工作流更新转成 SSE，连接结束时回收后台任务。 |
| `backend/chat_history.py` | 转换消息角色、写入原始历史与回复元数据，异步提交长期记忆。 |
| `backend/goal_commands.py`、`goal_evaluation.py`、`goal_mode.py` | 分别处理目标指令和状态、独立判分、续轮与熔断。 |
| `backend/context_budget.py`、`context_compaction.py`、`tool_result_compaction.py` | 分别负责长度计算和分批摘要、历史压缩与约束引用、工具输出归档与模型重试。 |
| `backend/chat_models.py` | 主 Agent、RAG 判分和路由、查询扩展与 GEPA 共用的模型工厂。通过 `api_base` 为 ChatDeepSeek 设置服务地址。 |
| [`backend/prompt_optimizer.py`](backend/prompt_optimizer.py) | 提供通用 `optimize_text`，连接 GEPA、评分函数和反思模型，返回候选、父版本及分数。 |
| `backend/agent_prompt.py` | 主 Agent 和 Skills subagent 的系统提示词、委派原则、工具使用规范和安全要求。 |
| `backend/core_tools.py` | 主 Agent 固定工具：`bash`、`read_file`、`write_file`、`edit_file`、`glob`，以及只审查不执行的 `review`。 |
| `backend/workspace_tools.py` | 旧工作区工具兼容层：列出、读取和写入会话目录文件。新代码优先使用 `core_tools.py`。 |
| `backend/command_syntax.py` | 识别命令分隔符和 OpenCLI 操作类型，供执行前权限判断使用。 |
| `backend/bash_tool.py` | Bash 权限判定和执行入口；实现 deny/authorize/allow/default-deny、OpenCLI 访问级别和审计。 |
| `backend/local_runtime_service.py` | 在会话临时目录启动单条本地命令，设置 TMP/TEMP、超时、输出长度和环境变量过滤。 |
| `backend/runtime_context.py` | 当前 user/session 上下文、会话目录键、异步锁和会话目录删除。 |
| `backend/plan_execute.py` | 调用规划与反思模型，解析结构化响应。 |
| `backend/plan_routing.py`、`plan_prompts.py`、`plan_steps.py` | 分别判断多步任务、生成模型提示和步骤指令、管理计划数据和变更。 |
| `backend/workflow_graph.py` | 注册图节点和边，衔接事务边界与重试调度。 |
| `backend/workflow_execution.py` | 执行计划、选择步骤、调用执行器并处理反思。 |
| `backend/workflow_validation.py` | 判断错误能否重试，检查工具结果和交付物。 |
| `backend/workflow_effects.py` | 将步骤开始、提交和补偿结果转成图状态更新。 |
| `backend/workflow_recovery.py` | 控制人工恢复选项及工作流起止状态。 |
| `backend/acceptance_schemas.py` | 校验对话入口接收的文件路径、表格列、行数、唯一键及测试命令。 |
| `backend/acceptance.py` | 解析和执行文件、表格和测试检查，供直接执行、工作流及 Goal 复用。 |
| `backend/run_metrics.py` | 请求级及节点级模型与工具计量、费用估算、工作流累计。 |
| `backend/checkpoint_service.py` | 管理 SQLite 检查点生命周期、状态查询、恢复与分叉。 |
| `backend/checkpoint_snapshot.py` | 把内部检查点转换成公开响应，约束分叉时允许修改的字段。 |
| `backend/run_index.py` | 串行更新任务中心使用的持久化运行索引。 |
| `backend/workspace_transaction.py` | 管理步骤暂存、提交、回滚和中断恢复。 |
| `backend/workspace_versions.py` | 核对文件哈希、复制目录、原子写入元数据。 |
| `backend/workspace_fork.py` | 按检查点重建子运行目录，在子运行持久化后发布独立文件版本。 |
| `backend/tool_receipts.py` | 读写工具操作记录，兼容旧键，处理核对后重试。 |
| `backend/subagents.py` | 懒加载 `skills_specialist`，提供 `load_subagent` 和 `delegate_to_skill_agent` 两个主 Agent 网关。 |
| `backend/tool_instrumentation.py` | 为工具增加调用开始/结果/错误/上限事件，并把事件推送给 SSE。 |
| `backend/search_tool.py` | `search_knowledge_base` 知识库检索工具与检索状态格式化。 |
| `backend/agent_state.py` | 每轮工具调用预算（ContextVar）与最近一次 RAG trace 的共享可变状态。 |
| `backend/event_stream.py` | RAG 步骤与工具步骤的进程内事件总线，供 SSE 循环消费。 |
| `backend/skill_service.py` | Skill frontmatter 扫描、精确名称注册、catalog、正文/资源按需加载、路径隔离和用户 Skill 增删。 |
| `backend/runtime_catalog_service.py` | 刷新 Skills catalog、发现 MCP，并同步发现结果摘要。 |
| `backend/mcp_service.py` | 使用 `langchain-mcp-adapters` 连接 streamable HTTP/SSE/stdio MCP，展开环境变量，审查 stdio 命令并动态生成 LangChain tools。 |
| `backend/mcp_config_service.py` | `backend/mcp_servers.json` 的独立持久化、规范化、发现状态更新和公开 API 脱敏。 |
| `backend/config_service.py` | `backend/config.json` 的非 MCP 配置、Skills 元数据、Bash 默认权限合并和脱敏快照。 |
| `backend/redaction.py` | `config_service` 与 `mcp_config_service` 公共的密钥/URL/参数脱敏规则。 |
| `backend/settings.py` | 统一读取 `.env`、路径、模型、Milvus、RAG、OpenCLI、Skill、Artifact 和本地运行限制。 |
| `backend/ops_store.py` | `tool_failures.json` 和 `bash_audit.json` 的本地 JSON 列表存储；仅用于服务端诊断/审计。 |
| `backend/conversation_storage.py` | 将消息、时间戳、RAG trace 和 Artifact 清单保存到 `data/customer_service_history.json`。 |
| `backend/artifact_service.py` | 枚举会话 `deliverables/` 最终产物、生成/校验 HMAC capability token、阻止符号链接和路径逃逸。 |
| `backend/__init__.py` | Python 包标记，使 `backend` 可以作为模块运行。 |

### RAG 与文档解析

| 路径 | 作用 |
| --- | --- |
| `backend/document_loader.py` | 解析 PDF/Word/PPT/Excel/CSV/TXT，提取图片描述（配置 DashScope VLM 时），并生成 L1/L2/L3 分层块。 |
| `backend/word_document_reader.py` | `.docx` 段落/表格提取；`.doc` 依次尝试 Word COM、LibreOffice、antiword，并处理中文路径兼容。 |
| `backend/embedding.py` | 懒加载 BGE dense embedding、BM25 sparse embedding、词表统计和文档移除同步。 |
| `backend/milvus_client.py` | 创建/检查 Milvus collection、插入、查询、Hybrid Search、删除、超时和 `closed channel` 自动重连。 |
| `backend/milvus_writer.py` | 将叶子块生成向量并批量写入 Milvus。 |
| `backend/parent_chunk_store.py` | 将 L1/L2 父块保存到本地 `data/parent_chunks.json`，供 auto-merging 回溯。 |
| `backend/rag_state.py` | 定义 RAG 状态和内置规则。在线检索与 GEPA 评测共用提示词拼接和判分解析逻辑。 |
| [`backend/grade_rules.py`](backend/grade_rules.py) | 构造判分反馈，校验规则并原子保存已启用的版本。 |
| [`evals/gepa_cases.py`](evals/gepa_cases.py) | 从公开手册和已核验的检索存档生成判分标签，按题号划分三组样本。 |
| `backend/rag_pipeline.py` | 初始召回、相关性评分、查询改写、扩展召回和最终 trace 的 LangGraph 主图。 |
| `backend/rag_expanded.py` | 扩展分支召回、RRF 融合、按原问题重排及部分失败处理。 |
| `backend/rag_reindex.py` | 预检并按需在新集合和词表上重建稀疏索引。 |
| `backend/rag_utils.py` | dense+sparse 召回、Milvus hybrid 查询和 RRF 编排。 |
| `backend/retrieval_steps.py` | 父块 auto-merging、去重、可选 rerank API 调用和检索 metadata。 |
| `backend/query_expansion.py` | Step-back 问题/答案、HyDE 假设文档和扩展查询生成。 |

### 前端

前端是 Vue 3 CDN 单页应用，不需要单独的 Node 构建步骤。静态脚本按 `index.html` 中的顺序加载，在 `script.js` 挂载前完成组件注册。页面和组件测试使用相同的 Vue 3.5.47。

| 路径 | 作用 |
| --- | --- |
| `frontend/index.html` | 页面骨架、导航、输入栏、验收表单、审批对话框和脚本顺序。 |
| `frontend/script.js` | 将 `window.NebulaNestApp` 挂载到 `#app`。 |
| `frontend/js/app-core.js` | Vue 状态、视图切换、localStorage、会话初始化、基础 UI 方法。 |
| `frontend/js/chat.js` | 提交聊天请求、管理输入状态与取消操作。 |
| `frontend/js/chat-stream.js` | 读取 SSE，合并消息分段和进度事件。 |
| `frontend/js/session-history.js` | 加载、切换和删除历史会话。 |
| `frontend/js/tasks.js` | 任务查询、验收编辑、状态刷新与恢复请求。 |
| `frontend/js/components/chat-message.js` | 展示消息、工具与引用，发送重做和恢复事件。 |
| `frontend/js/components/run-details.js` | 聊天和任务中心共享的验收、指标与恢复控件。 |
| `frontend/js/components/run-context.js`、`task-center.js` | 分别显示当前任务上下文、跨会话任务列表及详情。 |
| `frontend/js/components/runtime-config.js`、`memory-panel.js` | 运行配置和记忆管理的表单、列表与交互事件。 |
| `frontend/js/knowledge.js`、`components/knowledge-panel.js` | 前者查询和删除文档，后者校验文件、上传并展示进度。 |
| [`frontend/js/components/prompt-optimization.js`](frontend/js/components/prompt-optimization.js)、`frontend/css/prompt-optimization.css` | 知识库中的 GEPA 页签、进度轮询、候选对比和启用确认。 |
| `frontend/js/config.js` | MCP/Skill 配置中心、刷新 catalog、添加/删除配置。 |
| `frontend/js/markdown.js` | 渲染 Markdown、净化 HTML 与高亮代码。 |
| `frontend/js/formatters.js` | 整理来源、工具调用分组、文件图标和大小。 |
| `frontend/style.css` | 样式入口，通过 `@import` 引入拆分后的 CSS。 |
| `frontend/css/base.css` | 全局变量、字体、基础控件和通用样式。 |
| `frontend/css/workspace.css` | 页面外壳、侧栏、顶部栏和工作区布局。 |
| `frontend/css/chat.css`、`messages.css`、`thinking.css` | 聊天排版、消息气泡和思考进度。 |
| `frontend/css/execution-plan.css`、`tool-calls.css`、`artifacts.css` | 计划状态、工具结果和交付物展示。 |
| `frontend/css/navigation.css`、`context-details.css` | 导航区域与上下文详情。 |
| `frontend/css/config-form.css`、`config-catalog.css`、`memory.css` | 配置表单、工具目录及记忆面板。 |
| `frontend/demo-agent-console.html`、`frontend/demo/` | 独立演示页及其样式和交互。复制演示页时一并保留同级 `demo/`。 |
| `frontend/css/trace-composer.css` | RAG/工具步骤、引用和 trace 卡片。 |
| `frontend/css/context.css` | 对话页右侧任务进度、引用来源和运行指标面板。 |
| `frontend/css/panels.css` | 知识库、配置中心、表格和卡片面板。 |
| `frontend/css/overlays.css` | toast、弹层、历史抽屉等覆盖层。 |
| `frontend/css/responsive.css` | 移动端和窄屏布局适配。 |

### 测试文件

| 路径 | 覆盖范围 |
| --- | --- |
| `backend/tests/test_agent_architecture.py` | 主 Agent 固定工具面、subagent 网关和架构约束。 |
| `backend/tests/test_artifacts.py` | Artifact token、路径隔离、符号链接和下载边界。 |
| `backend/tests/test_config_service.py` | 配置加载、默认 Bash 权限、脱敏和持久化。 |
| `backend/tests/test_document_loader.py` | 多格式文档解析、分层切块和 `.doc`/`.docx` 分流。 |
| `backend/tests/test_langchain_runtime.py` | LangChain 模型与工具装配，同步和异步客户端的实际服务地址、超时及重试设置。 |
| `evals/test_gepa_cases.py`、`evals/test_gepa_optimizer.py` | 样本隔离、判分标签、真实 GEPA 搜索、留出集复核和自定义文本任务。 |
| `backend/tests/test_prompt_optimization.py`、`backend/tests/test_rag_fallbacks.py` | 任务并发、取消、预算、启用条件、规则持久化与检索路由。 |
| `frontend/tests/page-components.test.cjs` | 从 Vue 页面入口验证调用预算、停止任务、候选展示和规则切换。 |
| `backend/tests/test_local_runtime_service.py` | 本地命令超时、输出截断、环境和会话目录。 |
| `backend/tests/test_routes_documents.py` | 文件名校验、50MB 限制、staging 和失败时保留旧源文件。 |
| `backend/tests/test_skill_service.py` | Skill frontmatter、catalog、正文/资源加载和路径逃逸防护。 |
| `backend/tests/test_tool_instrumentation.py` | 工具调用事件、结果分组和调用上限。 |
| `backend/tests/test_tool_replay.py`、`backend/tests/test_fork_transactions.py` | 重试顺序、未知副作用、分叉版本和下载一致性。 |
| `backend/tests/test_run_metrics.py`、`backend/tests/test_rag_reliability.py` | 用量计量、稀疏编码、检索异常和重排回退。 |
| `backend/tests/__init__.py` | 测试包标记。 |

### Skills 包

| Skill | 触发场景 | 包含内容 |
| --- | --- | --- |
| `agent-builder` | 设计 Agent、理解多 Agent/工具/Skill 机制或脚手架生成。 | `SKILL.md`、agent philosophy、最小 Agent、工具模板、subagent 模式、`scripts/init_agent.py`。 |
| `code-review` | 代码审查、Bug、安全、性能、可维护性检查。 | `SKILL.md`，包含审查清单、常见问题和输出格式。 |
| `mcp-builder` | 创建 MCP server、增加外部工具或接入 API。 | `SKILL.md`，包含 Python/TypeScript 模板、资源、测试和安全实践。 |
| `opencli` | 实时网站查询、浏览器/桌面控制、下载/导出、网络检查。 | `SKILL.md`、8 个 reference、`agents/openai.yaml`；详见上一节。 |
| `pdf` | 阅读、创建、合并、拆分或处理 PDF。 | `SKILL.md`，包含 pdftotext、PyMuPDF、pandoc、reportlab 等工作流。 |

新增 Skill 时，在 `agent_workspace/skills/<name>/SKILL.md` 开头提供：

```yaml
---
name: my-skill
description: What it does and when the specialist should use it.
---
```

其中 `name` 必须是精确可匹配的名称；用户通过配置中心新增的 Skill 名称限制为小写字母、数字和连字符。Skill 的 references/scripts 必须通过 `read_skill_resource` 读取，不能传入任意文件系统路径。

## 运行数据与持久化文件

| 路径 | 内容 | 是否提交 |
| --- | --- | --- |
| `data/documents/` | 上传后保存的原始文档。 | 否，通常加入 Git 忽略。 |
| `data/grade_rule.txt` | 已确认启用的知识库判分规则，恢复内置版本时移除。 | 否。 |
| `data/parent_chunks.json` | L1/L2 父块 DocStore。 | 否。 |
| `data/bm25_state.json` | 默认稀疏词表、编码版本和文档频率，需与对应集合一起备份。 | 否。 |
| `data/document_versions.sqlite3` | 活动文档版本指针和待清理记录。 | 否。 |
| `data/workflow_checkpoints.sqlite`、`data/workflow_runs.json` | 工作流检查点与运行索引。 | 否。 |
| `data/customer_service_history.json` | 按 user/session 保存的消息、RAG trace、Artifact 清单。 | 否。 |
| `data/tool_failures.json` | MCP、OpenCLI、Milvus、知识库等失败诊断记录。 | 否，不提供公开只读页面。 |
| `data/bash_audit.json` | Bash 权限决策、规则、命令摘要、用户/session 和退出码。 | 否。 |
| `backend/config.json` | Skills catalog、Bash 权限、发现时间和 Skill 错误。 | 可提交默认模板；运行时会更新。 |
| `backend/mcp_servers.json` | MCP server 配置和发现摘要；敏感值仅使用环境变量占位符。 | 可提交非敏感配置，生产密钥不得写入。 |
| `agent_workspace/sessions/<session-key>/` | 每个会话的脚本、下载、缓存和中间文件；其中 `deliverables/` 子目录存放交付给用户的最终产物。 | 否。 |
| `agent_workspace/sessions/.artifact_signing_key` | 未配置 `ARTIFACT_SIGNING_KEY` 时自动生成的本地下载签名密钥。 | 否，必须备份或在生产显式配置。 |
| `volumes/` | Docker 的 etcd、MinIO、Milvus 数据卷。 | 否。 |

## 部署前置条件

### 必需组件

- Windows 10/11、Linux 或 macOS。
- Python 3.12 或更高版本。使用 GEPA 0.1.4 时请选择 Python 3.12–3.14。
- [uv](https://docs.astral.sh/uv/)；用于创建虚拟环境和按 `uv.lock` 安装依赖。
- Docker Desktop 或 Docker Engine + Compose v2；仅用于 Milvus 依赖服务。
- 可访问模型服务的 API Key：至少需要 `CHAT_API_KEY`；如果使用高德 MCP，需要 `DASHSCOPE_MCP_API_KEY`。
- 可访问 Hugging Face 或已有本地缓存的 BGE-M3 模型。首次启动会下载并加载模型，CPU 环境可能需要数分钟。

### 可选组件

- Node.js 20+ 和 npm：仅在使用 OpenCLI CLI/Browser Bridge 时需要。
- OpenCLIApp 或 `@jackwener/opencli`：需要实时网页、用户浏览器登录态、下载或桌面自动化时安装。
- Microsoft Word + `pywin32`：Windows 解析传统二进制 `.doc` 的首选；`pyproject.toml` 会在 Windows 自动安装 `pywin32`。
- LibreOffice 或 antiword：没有 Microsoft Word 时解析 `.doc` 的降级方案。
- rerank API Key：需要远程 rerank 时配置；不配置也可使用基础混合检索。`.env.example` 提供 Jina 示例。
- DashScope VLM Key：需要解析 PDF/PPT 内嵌图片文字时配置 `DASHSCOPE_API_KEY`；纯文本文档不需要。

### 资源建议

- 仅 CPU：建议至少 8 GB 内存，首次 BGE-M3 加载和批量入库较慢。
- GPU：可将 `EMBEDDING_DEVICE` 改为 `cuda`，并确保 PyTorch/CUDA 环境与 sentence-transformers 匹配。
- Milvus、MinIO、etcd 的数据卷会持续增长；生产环境应规划磁盘、备份和 Docker 日志轮转。

## 完整部署步骤

以下命令以项目根目录 `D:\agent_console\Agent_Console`（Windows）或对应 Linux/macOS 路径为例。

### 1. 获取代码并安装 Python 依赖

```powershell
git clone <your-repository-url> agent-console
cd agent-console
uv sync
```

`uv sync` 会按 `pyproject.toml` 和 `uv.lock` 创建 `.venv` 并安装 FastAPI、LangChain、Milvus、文档解析和 embedding 依赖。若只做开发而不使用可选学习依赖，不需要安装 `study` extra。

### 2. 创建环境文件

```powershell
Copy-Item .env.example .env
```

至少填写：

```dotenv
CHAT_API_KEY=你的对话模型Key
```

`CHAT_MODEL` 和 `CHAT_BASE_URL` 已有可用默认值，仅在切换模型或服务商时覆盖。`.env.example` 只保留必填凭据、可选集成和少量常用覆盖项；完整默认值集中在 `backend/settings.py`。

共享 ChatDeepSeek 客户端按 `CHAT_BASE_URL` → `DEEPSEEK_API_BASE` → `https://api.deepseek.com` 的顺序使用第一个非空地址。修改后重启服务。使用自建网关时，请确认它同时支持判分模型与反思模型。

生产环境还应设置一枚长随机字符串：

```dotenv
ARTIFACT_SIGNING_KEY=替换为至少32字节的随机值
```

不要把 `.env`、API Key、cookie、Authorization header 或真实 MCP 凭据提交到仓库。

### 3. 启动 Milvus 依赖

```powershell
docker compose up -d
docker compose ps
```

Compose 会启动：

| 容器 | 用途 | 默认端口 |
| --- | --- | --- |
| `milvus-etcd` | Milvus 元数据 | 容器内部 2379 |
| `milvus-minio` | 对象存储 | API `9008`，控制台 `9081` |
| `milvus-standalone` | 向量数据库 | gRPC `19530`，健康检查 `9091` |
| `milvus-attu` | 可选管理界面 | `8083` |

等待 Milvus 健康后再启动应用：

```powershell
Invoke-WebRequest http://127.0.0.1:9091/healthz
```

Linux/macOS 可使用 `curl http://127.0.0.1:9091/healthz`。Docker Compose 只负责上述数据服务，不负责启动 FastAPI。

### 4. 安装并诊断 OpenCLI（可选）

```powershell
node --version
npm install -g @jackwener/opencli
opencli doctor
```

也可以安装 OpenCLIApp，让它管理 runtime、daemon 和浏览器登录态。若 `opencli` 不在 PATH，可在 `.env` 设置：

```dotenv
OPENCLI_BIN=C:\Users\<user>\AppData\Roaming\npm\opencli.cmd
OPENCLI_SESSION=lcagent
```

浏览器自动化还需要安装并连接 Browser Bridge 扩展。没有 OpenCLI 时，主 Agent、知识库、普通 MCP 和本地工具仍可使用，只是相关 Skill 任务会报告环境不可用。

### 5. 检查 MCP 配置

`backend/mcp_servers.json` 是 MCP 的 source of truth。默认示例包含高德地图 DashScope MCP：

```json
{
  "mcpServers": {
    "map": {
      "url": "https://dashscope.aliyuncs.com/api/v1/mcps/amap-maps/mcp",
      "transport": "streamable_http",
      "enabled": true,
      "headers": {"Authorization": "Bearer ${DASHSCOPE_MCP_API_KEY}"}
    }
  }
}
```

如果启用它，请在 `.env` 填写 `DASHSCOPE_MCP_API_KEY`。MCP 发现失败不会阻止应用启动，但会写入配置中的错误摘要和 `data/tool_failures.json`。

### 6. 启动 FastAPI

推荐从项目根目录启动：

```powershell
uv run uvicorn backend.app:app --host 127.0.0.1 --port 8080
```

或使用 `backend/app.py` 的直接入口：

```powershell
cd backend
..\.venv\Scripts\python.exe app.py
```

默认地址：<http://127.0.0.1:8080>。启动日志应依次看到 embedding ready、runtime catalog ready、主 Agent initialized。首次启动可能因模型下载、MCP 发现和 Milvus 建连而较慢。

若要让局域网设备访问，可绑定 `0.0.0.0`，但必须先在反向代理增加认证、HTTPS、限流和 CORS 策略；不要直接把 OpenCLI daemon 或没有认证的配置 API 暴露到公网。

### 7. 验证部署

```powershell
Invoke-WebRequest http://127.0.0.1:8080
Invoke-WebRequest http://127.0.0.1:8080/docs
Invoke-RestMethod http://127.0.0.1:8080/runtime-config
Invoke-RestMethod http://127.0.0.1:8080/documents
Invoke-RestMethod http://127.0.0.1:8080/prompt-optimization
```

浏览器打开 <http://127.0.0.1:8080>，依次检查：

1. 对话页能提交简单问题。
2. 知识库页能列出空文档列表。
3. 配置中心能看到 Skills catalog 和 MCP 发现状态。
4. 需要 OpenCLI 时，`opencli doctor`、Browser Bridge 和 `OPENCLI_BIN` 均正常。

### 8. 首次知识库入库

1. 打开「知识库 → 文档管理」，选择不超过 50MB 的文件。
2. 支持 PDF、`.docx`、`.doc`、PPT/PPTX、Excel/XLSX、CSV、TXT。
3. 点击“入库”，等待解析、embedding 和 Milvus 写入完成。
4. 在文档列表确认 chunk 数量，再回到对话页提问并检查引用片段。

传统 `.doc` 的部署注意：

- Windows 优先使用本机 Microsoft Word COM；安装 Microsoft Word 后重启服务即可。
- 若没有 Word，安装 LibreOffice（`soffice`）或 `antiword`，程序会按 Word → LibreOffice → antiword 顺序尝试。
- 上传的文件名必须是单层安全文件名，不能含路径分隔符、控制字符、Windows 保留名或尾随空格/句点。
- 若客户端上传的实际内容是 OpenXML，只是扩展名错误地写成 `.doc`，读取器会检测 `PK` 签名并按 `.docx` 解析。

## 配置说明

`backend/settings.py` 加载 `.env`。多数路径以项目根目录为基准，`BM25_STATE_PATH` 自定义相对路径以启动目录为基准，建议配置绝对路径。模型价格由 `backend/run_metrics.py` 读取。

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `CHAT_MODEL` | `deepseek-v4-flash` | 主 Agent 对话模型。 |
| `CHAT_API_KEY` | 空 | 主模型和查询扩展所需 Key。 |
| `MODEL_PRICES_PER_MILLION` | 空 | 每个模型每百万输入和输出 token 的单价映射，参见[计量示例](#运行指标与费用估算)。 |
| `CHAT_BASE_URL` | `https://api.deepseek.com` | OpenAI-compatible 模型服务地址。未设置时优先沿用 `DEEPSEEK_API_BASE`。 |
| `GRADE_MODEL` | `deepseek-v4-flash` | RAG 文档相关性评分模型。 |
| `GEPA_REFLECTION_MODEL` | 同 `CHAT_MODEL` | 手动优化知识库判分规则时用来分析错误、提出修改的模型。 |
| `QUERY_EXPANSION_MODEL` | `CHAT_MODEL` | Step-back/HyDE/路由模型。 |
| `AGENT_TOOL_CALL_LIMIT` | `250` | 单次 Agent 执行的工具调用上限；同时影响 LangGraph recursion limit，与 100 轮 Agent 循环熔断独立。 |
| `PLAN_EXECUTE_ENABLED` | `true` | 为托管会话中带检查条件或多步骤的普通请求启用持久化工作流。 |
| `PLAN_EXECUTE_MAX_STEPS` | `6` | 单次任务最多拆解/执行的子任务步数上限。 |
| `PLAN_EXECUTE_RESULT_MAX_CHARS` | `3000` | 反省时注入“上一步结果”的字符上限。 |
| `WORKFLOW_CHECKPOINT_PATH` | `data/workflow_checkpoints.sqlite` | LangGraph SQLite 检查点数据库。 |
| `WORKFLOW_MAX_RETRIES` | `4` | 瞬时基础设施错误的自动重试上限；按 1、2、4、8 秒基准退避，并增加 0–25% 随机扰动。 |
| `DASHSCOPE_MCP_API_KEY` | 空 | 高德地图 MCP 的授权 Key。 |
| `MCP_DISCOVERY_TIMEOUT` | `30` | 单个 MCP server 工具发现超时（秒）。 |
| `EMBEDDING_MODEL` | `BAAI/bge-m3` | dense embedding 模型。 |
| `EMBEDDING_DEVICE` | `cpu` | `cpu` 或可用的 `cuda`。 |
| `EMBEDDING_DIM` | `1024` | embedding 预期维度。 |
| `EMBEDDING_BATCH_SIZE` | `16` | 批量编码大小。 |
| `BM25_STATE_PATH` | 空 | 空值使用 `data/bm25_state.json`。新词表默认 v2，已有 v1 继续沿用。参见[索引迁移](#稀疏索引版本与迁移)。 |
| `MILVUS_HOST` | `127.0.0.1` | Milvus 主机。 |
| `MILVUS_PORT` | `19530` | Milvus gRPC 端口。 |
| `MILVUS_COLLECTION` | `embeddings_bge_m3` | Milvus collection 名称。切换 embedding 维度时应使用新集合并重新入库。 |
| `MILVUS_TIMEOUT` | `8` | Milvus 操作超时（秒）。 |
| `MILVUS_DENSE_DIM` | `EMBEDDING_DIM` | collection dense 字段维度，必须与模型实际输出一致。 |
| `AUTO_MERGE_ENABLED` | `true` | 是否将多个叶子块自动上卷为父块。 |
| `AUTO_MERGE_THRESHOLD` | `2` | 同一父块至少命中多少子块才合并。 |
| `LEAF_RETRIEVE_LEVEL` | `3` | 首先召回的叶子层级。 |
| `RERANK_MODEL` | 空 | 可选 rerank 模型；`.env.example` 示例为 `jina-reranker-v3`。 |
| `RERANK_BINDING_HOST` | 空 | rerank API 地址；`.env.example` 示例为 `https://api.jina.ai`，未以 `/v1/rerank` 结尾时会自动补上。 |
| `RERANK_API_KEY` | 空 | rerank API Key。三项同时存在才会调用 rerank。 |
| `MEMORY_ENABLED` | `true` | 是否启用自动记忆检索和写入；`.env.example` 中注释的 `false` 是关闭记忆的覆盖示例。 |
| `MEM0_DIR` | `data/mem0` | 本地记忆数据目录。 |
| `MEM0_MODEL` | `CHAT_MODEL` | 记忆抽取使用的对话模型。 |
| `MEM0_TOP_K` | `5` | 每轮注入的记忆条数上限。 |
| `OPENCLI_BIN` | 空 | OpenCLI 可执行文件路径；Windows 常为 `opencli.cmd`。 |
| `OPENCLI_SESSION` | `lcagent` | OpenCLI 浏览器 session 名称。 |
| `OPENCLI_TIMEOUT` | `75` | OpenCLI 单次命令超时（秒）。 |
| `OPENCLI_OUTPUT_MAX_CHARS` | `12000` | OpenCLI 输出截断上限。 |
| `BACKEND_TMP_DIR` | `agent_workspace/sessions` | 会话临时目录根。 |
| `AGENT_SKILLS_DIR` | `agent_workspace/skills` | Skill 包根目录。 |
| `SKILL_CATALOG_MAX_CHARS` | `8000` | 注入 Skills subagent 的 catalog 上限。 |
| `SKILL_CONTENT_MAX_CHARS` | `60000` | 单次 Skill 正文/资源读取上限。 |
| `WORKSPACE_FILE_MAX_CHARS` | `50000` | 单个文本文件读写上限。 |
| `ARTIFACT_SIGNING_KEY` | 空 | Artifact 下载 HMAC key；为空时在 `agent_workspace/sessions/.artifact_signing_key` 自动生成。 |
| `LOCAL_RUN_TIMEOUT` | `120` | 本地命令超时（秒）。 |
| `LOCAL_RUN_OUTPUT_MAX_CHARS` | `20000` | 本地命令 stdout/stderr 上限。 |
| `LOCAL_RUN_COMMAND_MAX_CHARS` | `8000` | 单条命令长度上限。 |

## 首次使用

### 对话

聊天页顶部点击“选择文件夹”，浏览本机磁盘或输入绝对路径，再点击“使用此文件夹”。主 Agent 和 Skills 小 Agent 的文件工具与命令会使用同一个选中目录；选择后可点击“不选文件夹运行”切回独立会话目录。每个会话分别保存文件夹和权限设置，刷新页面或切回历史会话会恢复它们。

配置中心的“当前会话资源”也支持直接填写文件夹路径和切换[三种权限与逐次审批](#运行模式和一次性审批)，点击“保存会话配置”后生效。任务运行期间不能修改这项配置。

直接在聊天框输入问题。需要知识库时可明确说“根据知识库回答”；需要网页/下载/浏览器时，主 Agent 会委派 OpenCLI Skill。最终下载文件保存在当前工作目录的 `deliverables/`，并显示在回答下方的 Artifact 卡片中。删除会话只清理应用管理的会话数据，不删除所选本地项目文件夹。切换文件夹后，原文件夹的产物下载链接会失效，切回原目录后可以再次获取。

本地文件夹模式直接修改项目，不使用会话 staging 的自动回滚。已有会话工作流需要先切回“不选文件夹运行”再恢复或回滚；宽松模式通过绝对路径操作的外部文件同样不属于会话事务回滚范围。

### 配置中心

- **MCP Servers**：添加 `streamable_http`、`sse` 或 `stdio` server；保存后立即发现工具并重载主 Agent。API 返回会脱敏 URL、headers、args 和 env。
- **Skills Catalog**：填写小写名称、描述和 `SKILL.md` 正文；保存后写入 `agent_workspace/skills/<name>/SKILL.md` 并刷新 catalog。
- **Bash 审查**：查看当前 deny/authorize/allow 规则。真正的审计明细仍只保存在服务端 `data/bash_audit.json`。

### 知识库回答的引用显示

前端在消息包含有效 RAG 引用片段时显示引用，标明文件名、文件类型、页码、检索来源和可用分数。检索失败、部分失败或空结果有独立提示。扩展检索采用最终证据，避免把被拒绝的初始片段当作引用。

## 主要 API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/chat` | 非流式对话，返回 `response`、`artifacts` 和可用的 `acceptance`、`workflow`、`metrics`、`rag_trace`。 |
| `POST` | `/chat/stream` | SSE 流式对话，事件见上文。 |
| `GET` | `/documents` | 列出 Milvus 中按文件聚合的文档和叶子 chunk 数。 |
| `GET` | `/prompt-optimization` | 查询可用性、当前规则和最近一次任务的进度或结果。 |
| `POST` | `/prompt-optimization/runs` | 以当前规则开始优化，提交 `{"rounds": 3}`，返回 `job.id`。 |
| `POST` | `/prompt-optimization/runs/{id}/cancel` | 提交 `{}` 停止当前任务。 |
| `POST` | `/prompt-optimization/runs/{id}/apply` | 提交 `{}` 启用当前任务的最佳规则。 |
| `POST` | `/prompt-optimization/reset` | 提交 `{}` 恢复内置判分规则。 |
| `POST` | `/documents/upload` | 上传并解析文档、生成向量、写入 Milvus。单文件上限 50MB。 |
| `DELETE` | `/documents/{filename}` | 删除同名 Milvus 向量和父块；当前接口不会自动删除 `data/documents` 下的原始文件。 |
| `GET` | `/sessions/{user_id}` | 获取用户会话列表。 |
| `GET` | `/sessions/{user_id}/{session_id}` | 获取会话消息、RAG trace 和历史 Artifact 清单。 |
| `DELETE` | `/sessions/{user_id}/{session_id}` | 删除会话历史及 `agent_workspace/sessions` 对应目录。 |
| `GET` | `/sessions/{user_id}/{session_id}/artifacts` | 使用 SSE 返回的 token 列出当前会话 `deliverables/` 最终产物。 |
| `GET` | `/sessions/{user_id}/{session_id}/artifacts/{path}` | 使用 HMAC token 下载会话文件。 |
| `GET` | `/runs` | 按可选 `user_id/session_id` 查询持久化工作流运行。 |
| `GET` | `/runs/{run_id}` | 获取当前工作流状态。 |
| `GET` | `/runs/{run_id}/checkpoints` | 获取该运行的检查点历史。 |
| `POST` | `/runs/{run_id}/resume` | 使用 `retry/modify/skip/abort` 恢复人工中断的运行。 |
| `POST` | `/runs/{run_id}/fork` | 从指定检查点新建子运行，可选继续执行，返回新运行状态。 |
| `POST` | `/runs/{run_id}/rollback` | `/fork` 的别名，保留源运行。 |
| `GET` | `/runs/{run_id}/artifacts/{step_id}/{artifact_path}` | 通过运行详情返回的签名链接下载已提交的版本。 |
| `GET` | `/runtime-config` | 查看脱敏后的 Skills、MCP、发现状态和 Bash 规则。 |
| `POST` | `/runtime-config/refresh` | 重新扫描 Skills、重新发现 MCP 并热重载主 Agent。 |
| `POST` | `/runtime-config/mcp` | 新增或更新 MCP server。 |
| `DELETE` | `/runtime-config/mcp/{name}` | 删除 MCP server 并热重载主 Agent。 |
| `POST` | `/runtime-config/skills` | 创建或覆盖用户 Skill。 |
| `DELETE` | `/runtime-config/skills/{name}` | 删除用户 Skill。 |
| `GET` | `/docs` | FastAPI Swagger 文档。 |

当前没有“运行回调”页面，也没有用于公开查看 `tool_failures.json`/`bash_audit.json` 的 API；这些文件仅供本机排障和审计。

## 安全边界

- 会话默认为 `relaxed`：允许常规本地命令、绝对路径、父目录访问及 shell 组合。配置中心可改为 `restricted`，恢复工作目录内的文件访问与 Bash 命令白名单。
- 两种模式都保留提权、关机、磁盘格式化、系统配置破坏、下载后直接执行和高风险 OpenCLI 的审查；OpenCLI 外部写操作仍须由用户明确要求，并使用独立命令进行审查。
- 会话下载限定在当前目录的 `deliverables/`，工作流下载限定在对应运行和步骤的已提交版本。拒绝绝对路径、`..` 和符号链接。下载链接含授权 token，分享日志前先隐藏链接。
- stdio MCP 会复用 Bash 审查，拒绝内联解释器代码和未使用 `--no-install` 的 `npx`；不要在配置中放远程安装命令。
- MCP URL、headers、args、env 通过 API 返回时会脱敏；真实密钥只应来自环境变量占位符。
- `ARTIFACT_SIGNING_KEY` 应在生产环境显式设置并安全保管；更换 key 会使旧下载链接失效。
- 当前 API 没有身份认证。公网/多用户部署必须增加 SSO、反向代理认证、HTTPS、CORS 白名单、限流和按用户隔离。
- 不要公开 OpenCLI daemon 端口，不要把 `backend/mcp_servers.json` 中的真实 token 提交到 Git。

## 常见问题与排障

### GEPA 无法启动或启用候选

- **「开始优化」不可用**　查看 `GET /prompt-optimization` 返回的 `unavailable_reason`。确认 Python 版本、GEPA 依赖、密钥和模型名。该接口只读本地状态，`available: true` 不保证密钥有效或模型服务可达。
- **启动后失败**　检查 `job.error`、模型服务地址和网关支持的模型名。失败的任务不会改动当前判分规则。
- **没有「启用最佳提示词」按钮**　先看两组分数及页面提示。验证集打平、留出集退步或规则内容相同都不能启用。若接口返回 409，刷新后核对当前任务和起始规则。

### 服务启动时报 embedding 维度不一致

检查 `EMBEDDING_DIM`、`MILVUS_DENSE_DIM` 和实际模型输出。BGE-M3 默认 1024 维；切换模型或维度时应设置新的 `MILVUS_COLLECTION` 并重新上传文档。

### 任务索引读取失败

先确认运行服务的用户对检查点目录有读写权限。任务列表索引损坏时，服务会停止改写该索引并保留文件。停止服务、备份现有数据后，核对索引与检查点，必要时从匹配的备份恢复。

### Milvus 报 `closed channel` 或连接失败

```powershell
docker compose ps
Invoke-WebRequest http://127.0.0.1:9091/healthz
```

确认 19530 没有被其他服务占用、Docker 卷可写，并等待 standalone 的 healthcheck 变为 healthy。客户端会对 `closed channel` 自动重连并重试一次。

### MCP 发现失败

检查 `DASHSCOPE_MCP_API_KEY`、`backend/mcp_servers.json` 的 `transport/url`、网络连通性和服务商开通状态。失败只影响该 MCP，不会阻止其他 Agent 能力启动；具体错误可看配置中心的脱敏摘要和 `data/tool_failures.json`。

### OpenCLI 返回 `OPENCLI_ERROR`

先运行 `opencli doctor`，再检查 daemon、Browser Bridge 扩展、`OPENCLI_BIN`、`OPENCLI_SESSION` 以及当前网页是否需要登录/验证码/权限确认。不要用同一失败参数无限重试。

### `.doc` 上传失败或提示 Package not found

`Package not found` 通常表示把旧版二进制 `.doc` 当成 `.docx`/ZIP 读取。当前代码已按扩展名分流并检测伪装的 OpenXML：

- Windows 安装 Microsoft Word 和 `pywin32`，重启服务后重试。
- 无 Word 时安装 LibreOffice 或 antiword。
- 确认上传内容确实是 `.doc`，若文档可以转换，优先另存为 `.docx`。
- 不要直接在 `data/documents` 中手工改名破坏文件格式；上传接口会先 staging，失败不会覆盖旧文件。

旧版二进制 `.ppt` 上传时会先转换为 `.pptx`：Windows 优先调用已安装的 Microsoft PowerPoint 和 `pywin32`，其余环境尝试 LibreOffice。若两者均不可用，请先另存为 `.pptx` 再上传。旧版 `.xls` 的兼容性仍取决于本机解析库和文件内容；无法解析时请先另存为 `.xlsx`。

### 上传成功但检索不到

检查 BGE 模型是否加载成功、Milvus 是否健康、上传响应中的叶子 chunk 数是否大于 0、`MILVUS_COLLECTION` 是否正确，以及 `data/parent_chunks.json` 是否可写。若切换过向量模型，创建新 collection 并重新入库。

### Windows 出现 `gbk codec can't encode`

设置 UTF-8 输出后重新启动：

```powershell
$env:PYTHONIOENCODING="utf-8"
uv run uvicorn backend.app:app --host 127.0.0.1 --port 8080
```

### 前端收不到 SSE

流式响应在收到 `[DONE]` 之前断开时，页面会保留已生成的文字并提示回答可能不完整。确认网络状态后可以重新提问。涉及文件或外部操作时，先到任务中心核对运行状态。

检查后端是否正常、`/chat/stream` 是否返回 `text/event-stream`、浏览器控制台是否有网络错误，以及反向代理是否关闭响应缓冲/压缩。Nginx 等代理应转发 `Connection: keep-alive` 并设置 `X-Accel-Buffering: no`。

### 端口冲突

FastAPI 默认 8080，Milvus 19530/9091，Attu 8083，MinIO 9008/9081。可以修改宿主端口映射，但 `.env` 中的 `MILVUS_PORT` 必须与实际暴露的 gRPC 端口一致。

## 开发与测试

### LangSmith 检索评测

用 LangSmith Python SDK 0.7.22 的 `Client.evaluate` 运行同一组 [32 道题](evals/manuals/cases.json)。本次通过 FastAPI 上传 [5 份技术文档](evals/manuals/README.md#五份原文)，在本地 BGE-M3 与 Milvus 上检索 91 个叶块。三种策略共 **96 次检索、432 项评分**。三组实验已从 LangSmith 回读并逐项校验，结果与两轮本地实测一致。可查看 [汇总 JSON](evals/langsmith_results.json)，或用 [评分器](evals/ls_metrics.py) 和归档排名离线复算。

| 方法 | Hit@5 | 全部证据找齐 | 逐题证据召回率均值 | 平均返回字符数 | 缺证据的题号 |
|---|---:|---:|---:|---:|---|
| 纯向量 | 24/24 | 21/24 | 93.75% | 968.0 | M02、M04、M06 |
| 混合检索 | 24/24 | 22/24 | 95.83% | 1079.9 | M04、M07 |
| 混合检索加父块 | 24/24 | 23/24 | 97.92% | 1831.2 | M04 |

**同样是 100% 命中，为什么仍有漏检？** [M04](evals/manuals/RANKS.md#双证据) 同时问版本何时切换、排障时检查哪个文件。三种策略都找到了版本指针，却都漏掉了 [`data/parent_chunks.json`](evals/manuals/troubleshooting.txt#L37)。这道题的 Hit@5 为 1，完整覆盖为 0，证据召回率为 50%。

父块合并让 [M07](evals/manuals/RANKS.md#双证据) 多找到一条内存限制，代价是平均返回字符数比混合检索增加约 70%。前三项指标按 24 道可答题统计，字符数按全部 32 题统计。另 8 道无答案题在三种策略下都返回了候选。实验未生成回答，不能据此推断回答准确率或拒答率。

```powershell
# 使用已安装项目依赖的 Python，无需密钥、向量库或模型
python -B evals/bench_langsmith.py
# 重建本地临时索引并重新检索，需要缓存的 BGE-M3 和 Milvus
python -B evals/bench_langsmith.py --live
```

[查看逐题证据和排名](evals/manuals/RANKS.md) · [复现实验、导出 JSONL 与可选的云端回读验证](evals/LANGSMITH.md)

### 可复现回归

在仓库根目录运行以下命令。先安装 Python 开发依赖，前端测试需要在 `frontend/` 安装 npm 依赖。详见[评测协议与原始记录](evals/README.md)。

```powershell
# 核对已保存的样本哈希、分母、逐条结果与调研索引
.\.venv\Scripts\python.exe -B evals/check.py
# 按相对 HEAD 的本地改动和新增文件选测
.\.venv\Scripts\python.exe -B evals/check.py --changed
# 同时执行前端、隔离后端、评测单测和 120 次交付回放
.\.venv\Scripts\python.exe -B evals/check.py --all
# 本地准备好 BGE-M3、spaCy、Milvus 和 Docker 镜像后，加跑检索、记忆和隔离测试
.\.venv\Scripts\python.exe -B evals/check.py --all --milvus --docker
```

全量检索检查连接 `127.0.0.1:19530`，需先准备本地模型和 Milvus。评测结果写入临时目录，不会覆盖仓库中的基线。若本次专门用 Compose 启动了测试容器，验证后在项目根目录执行 `docker compose down` 清理本次容器。保留已有数据卷。

### 语法检查

```powershell
uv run python -m compileall backend
node --check frontend/script.js
Get-ChildItem frontend/js, frontend/demo, frontend/tests -Recurse -File -Include *.js, *.cjs | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE) { throw "语法检查失败 $($_.FullName)" }
}
```

### 运行测试

```powershell
uv run python -m unittest discover -s backend/tests -p "test_*.py" -v
cd frontend
npm ci
npm test
```

测试覆盖 Agent 工具架构、Artifact token、配置服务、文档解析、LangChain runtime、本地运行限制、文档路由、Skill registry、工具 instrumentation，以及前端会话资源和 Markdown 安全渲染。涉及真实模型、Milvus、MCP 或 OpenCLI 的测试应在对应服务可用时运行；否则使用 mock/跳过外部集成测试。

### 代码约定

- 后端模块尽量保持职责单一、单文件不超过约 250 行；跨模块状态通过 service/context 传递。
- 新工具必须经过 `tool_instrumentation.py`，错误不能静默丢弃。
- 新 Skill 必须有有效 YAML frontmatter，并通过 `skill_service.py` 的精确名称加载。
- 业务代码不硬编码密钥；所有外部凭据走 `.env` 或受控的 MCP 环境变量占位符。
- `data/`、`volumes/`、`.env`、`.venv/`、`agent_workspace/sessions/` 和运行日志不提交版本库。
- 修改前端后同时更新对应 JS/CSS 模块，不把业务逻辑重新堆回 `index.html`。

## 版本与维护提示

- 更新 embedding 模型或维度时，使用新的 collection 名称并重新入库，避免新旧向量混用。
- 更新 OpenCLI 时先运行 `opencli doctor`，再让 Skill 通过 live registry 重新读取命令帮助；不要把旧 registry 快照写进提示词。
- 修改 MCP/Skills 配置后可调用 `/runtime-config/refresh`，无需重启即可重建主 Agent 工具面；修改 Python 代码仍需重启服务。
- 生产部署请备份 `data/`、`volumes/`、`backend/config.json`、`backend/mcp_servers.json`（不含密钥）和 `ARTIFACT_SIGNING_KEY`，并建立日志轮转与健康检查。
