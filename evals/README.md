# Agent Console 实验记录与复现

[项目首页](../README.md) · [近 30 天面经](../docs/interviews/README.md) · [简历与演示手卡](../docs/agent-review/interview.md)

这里把[真实模型配对试验](#真实模型配对试验)、[固定候选回放](#验收策略对照)、[本地检索](#本地-milvus-检索消融)、[最终回答与拒答](ANSWERS.md)、[上下文与记忆](MEMORY.md)、[命令隔离](ISOLATION.md)和[工具审批](../backend/tests/test_tool_approvals.py)分开报告。常规检查复算已保存记录，不会发起付费请求。

## 修改评测代码时从哪里开始

| 要改的内容 | 对应文件 |
|---|---|
| 选择路径、循环运行、命令行参数 | [bench_agent.py](bench_agent.py) |
| 隔离环境、模型预算和写入观测 | [delivery_runtime.py](delivery_runtime.py) |
| 请求、下载、计时和异常脱敏 | [delivery_http.py](delivery_http.py) |
| 任务去重、判分、统计与报告 | [delivery_scoring.py](delivery_scoring.py) |
| 记忆实验和独立计分 | [bench_memory.py](bench_memory.py) · [memory_scoring.py](memory_scoring.py) |
| 短句检索消融 | [bench_retrieval.py](bench_retrieval.py) |
| 技术文档上传、检索和证据覆盖 | [bench_manuals.py](bench_manuals.py) · [manual_scoring.py](manual_scoring.py) · [manual_report.py](manual_report.py) |
| LangSmith 数据集、检索目标与运行入口 | [ls_dataset.py](ls_dataset.py) · [ls_client.py](ls_client.py) · [bench_langsmith.py](bench_langsmith.py) |
| 逐项判分、聚合与云端回读 | [ls_metrics.py](ls_metrics.py) · [ls_results.py](ls_results.py) |
| 最终答案生成、云端评测和复核 | [协议及逐题数据](ANSWERS.md) · [bench_answers.py](bench_answers.py) · [answer_review.py](answer_review.py) |
| 快照复算、按变更选择测试 | [verify_snapshots.py](verify_snapshots.py) · [check.py](check.py) |

## 真实模型配对试验

[完整的 48 次记录](live_results.json) · [合成任务](agent_cases.json) · [执行与评分](bench_agent.py)

2026-12-12 使用 `deepseek-flash`。按请求和期望文件去重得到 24 个短任务，包含 10 个文本、7 个表格和 7 个组合任务。两条路径在独立会话中各执行一次，逐题交替先后顺序。给两组相同的严格验收条件、受限目录、精简提示与单一文件写入工具，关闭记忆和 Skills。工作流另有规划、步骤执行和反思。执行和反思温度设为 0，规划为 0.2。每题每条路径限 10 次实际模型请求、每次 2,048 个输出 token，SDK 重试 0 次，每次任务限时 110 秒。

| 指标 | 直接执行 | 规划工作流 |
|---|---:|---:|
| 声称完成 | 24/24 | 22/24 |
| 完成且独立下载判分正确 | **22/24** | **20/24** |
| 声称完成但内容不符 | 2/24 | 2/22 |
| /chat 延迟 P50 / P95 | 1.51 / 4.99 秒 | 10.70 / 17.01 秒 |
| 实际发起模型请求 | 48 | 170 |
| 输入 / 输出 token | 36,825 / 6,208 | 165,346 / 43,263 |
| 成功命中目标路径 / 全部写入 | 31/31 | 29/56 |
| 命中目标路径 / 应写路径 | 31/31 | 29/31 |
| 每个预期路径恰写一次且无额外写入 | 24/24 | 4/24 |
| 可估价任务数 | 24/24 | 23/24 |
| 预估总费用 / 每个成功任务分摊费用 | ¥0.061657 / ¥0.002803 | 未知 / 未知 |

- 延迟含失败请求及应用处理，不含下载。命中按每个任务的成功写入路径去重，重复或写错路径仍计入写入分母。此处只比较写入行为，无法衡量多工具选择能力。
- `05-file` 和 `08-file` 在两条路径上都未通过。直接执行下载内容不符，工作流分别未写文件和缺少目标路径。工作流另有 `11-table`、`15-table` 的内容不符。评分器只保存失败类别，不记录模型原文或用户数据。
- `26-bundle` 的工作流在第 11 次回调时触发上限，实际向模型发出 10 个请求，保留已有计划后最终交付正确。因此总回调数 171，实际发起 170 次。计量器对这条缺少完整用量的任务不给报价。按[官方价格表](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)设置每百万输入 ¥1、输出 ¥4，忽略缓存优惠。估算只计正式纯模型实验，实际结算以账单为准。
- 这组小任务直接执行更快，精确通过数多 2 个。带依赖、需要恢复的长任务在本组中没有充分覆盖。产品仍为托管会话上显式设置检查条件的任务启用工作流以保留恢复能力。本实验强制选择路径，不能推断默认路由下的用户成功率。每条路径只跑一遍，不作显著性结论。

### 如何复跑收费部分

手动运行才会向模型供应商提交合成任务。先在当前进程安全注入 `CHAT_API_KEY`。命令默认创建独立的 `agent_live_*.json`，不写入已归档的 `live_results.json`。小样本可将下方参数改为 `--limit 3 --route direct`。超时算失败，取消仍可能产生费用。

```powershell
$env:CHAT_BASE_URL = 'https://api.deepseek.com'
$env:CHAT_MODEL = 'deepseek-flash'
$env:MODEL_PRICES_PER_MILLION = '{"deepseek-flash":{"input":1,"output":4}}'
.\.venv\Scripts\python.exe -B evals/bench_agent.py --live --policy strict --route both --limit 24 --repeat 1 --max-model-calls 10 --max-output-tokens 2048 --timeout 110
```

## 先看一条失败的任务

在仓库根目录使用已安装依赖的 Python 3.12 环境。以下 PowerShell 命令会在独立临时目录运行。原会话、密钥和知识库无需参与。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -B docs/agent-review/demo_delivery.py
& $py -B docs/agent-review/probe_retry.py
& $py -B docs/agent-review/probe_fork.py
& $py -B docs/agent-review/probe_rag.py
& $py -B evals/check.py
```

| 问题 | 观察方法 | 此次实测 |
|---|---|---|
| 模型说“已完成”，文件在哪里？ | 走环回 HTTP、FastAPI、SSE、SQLite 和下载路由，模拟规划、执行和反思 | 缺文件后进入 `waiting_user`，跳过返回 409。重做返回 200 并下载到 `# Report`，重放旧请求返回 409。步骤为 prep、write、write |
| 多一次读取会把写操作再执行一遍吗？ | 两组故障注入分别保持调用顺序和在重试前插入读取 | 两组都是执行 2 次、外部模拟写入 1 次。另测同一次有意连续写两次，两次均执行 |
| 从历史检查点改做一版，旧链接会变化吗？ | 读回复、当前文件、子运行和原运行的独立下载 | 前三处为 `new-2`，原链接仍是 `new-1`。新提交记录交付文件的 SHA-256，陈旧草稿冲突会被拒绝 |
| 检索没结果还是服务不可用？ | 对比空结果、连接异常和重排 HTTP 503 | 空结果改写 1 次。不可用只检索 1 次，改写 0 次。503 回退原排序并报告 `rerank_applied=false` |

[度小满的面试复盘](https://www.nowcoder.com/discuss/957293317790629888?sourceSSR=post)涉及重复提交，[面试官视角的总结](https://www.nowcoder.com/feed/main/detail/54bc9599ebe7475aa03b8f649ceb0f3e)把超时恢复、上下文压缩与效果证明放在一起。对应的代码入口为[回执处理](../backend/tool_instrumentation.py)、[恢复和分叉](../backend/checkpoint_service.py)、[步骤事务](../backend/workspace_transaction.py)和[计量回归](../backend/tests/test_run_metrics.py)。

**保证范围**　托管工作区内用运行、步骤、工具、规范化参数摘要以及该动作在一次尝试里的出现序号定位成功回执。读取仍实时执行。外部写入结果未知时先停下，核实后显式带当前检查点重试，或终止。参数变化、跨运行调用和未支持幂等键的下游都有重复风险。原地恢复与历史分叉分开处理。选中已有本地文件夹时走直接执行，外部目录不受托管文件事务保护。

## 验收策略对照

[30 组输入与候选交付](agent_cases.json) · [评测脚本](bench_agent.py) · [120 条逐次记录](agent_results.json)

文本、表格和组合交付各 10 组，共 12 组符合预期，18 组故意有错。每组在直接调用和工作流各比较两套显式检查条件。脚本固定模型候选，真实调用 ASGI `/chat`、写文件工具和签名下载。外部评分器要求文件名集合一致，去除 BOM 和首尾空白，按文本或 CSV 单元格与期望结果比对。只统计状态完成且下载内容符合预期的结果为成功。

| 路径与策略 | 正确交付通过 | 错误交付被放行 | 声称完成的结果里实际有错 | 运行异常 |
|---|---:|---:|---:|---:|
| 直接调用，文件可读 / 表头齐全 | 12/12 | 15/18 | 15/27（55.56%） | 0 |
| 直接调用，文件非空 / 校验表格数据 | 12/12 | 4/18 | 4/16（25.00%） | 0 |
| 工作流，文件可读 / 表头齐全 | 12/12 | 15/18 | 15/27（55.56%） | 0 |
| 工作流，文件非空 / 校验表格数据 | 12/12 | 4/18 | 4/16（25.00%） | 0 |

每条路径多拦住 11 份错误交付。两种策略的端到端精确通过数均为 12/30，说明增强验收减少了误报，候选生成质量没有改变。四个漏检样本分别是 `09-file`、`10-file`、`20-table` 和 `29-bundle`，数值或合计出错但结构正确。若业务能给出独立计算规则，应再用可信测试复算。此处保留反例，避免把固定答案塞进生产验收器。

**浏览器演示**　在不选本地文件夹的会话中添加“表格数据校验”，填写 `results.csv`、`id,value`、最少 2 行、唯一列 `id`。本次用隔离服务和脚本化模型先写表头，再重做写入两行。聊天和任务中心均能查看验收结果及累计用量。直接用真实模型时输出有随机性。

## 技术文档检索与证据完整性

[五份技术文档与复现步骤](manuals/README.md) · [32 道题的逐段证据和排名](manuals/RANKS.md) · [LangSmith 评测协议](LANGSMITH.md) · [实测结果](langsmith_results.json)

通过实际上传接口建库，比较纯向量、混合检索和混合加父块。三种方法的 Hit@5 均为 24/24，但跨段问题找齐两条证据的题数分别为 5/8、6/8、7/8。按文件、页码和完整正文去重后，混合检索前五名中出现重复区间的题数从 2 降到 0。

## 本地 Milvus 检索消融

**[逐题看 60 个问题、60 段原文与检索排名](retrieval/README.md)** · [问题 CSV](retrieval/questions.csv) · [语料 TXT](retrieval/synthetic.txt)

[原始标注 JSON](retrieval_cases.json) · [评测脚本](bench_retrieval.py) · [逐题前五名和耗时](retrieval_results.json)

本地 Docker Milvus 2.5.14，BGE-M3 在 CPU 上离线编码，1024 维，60 段合成证据。每种方法对同一批输入预热后轮换查询次序。v1 和 v2 均一次拟合全库，复用相同向量。混合模式按 RRF（k=60）融合，关闭扩写、父块合并与重排。Hit@5 指前五名出现任一正确证据。无答案题另列。

| 方法 | 标识符 | 语义 | 多证据 | 有答案 Hit@5 |
|---|---:|---:|---:|---:|
| 纯向量 | 15/15 | 15/15 | 15/15 | **45/45** |
| 稀疏 v1 | 3/15 | 5/15 | 15/15 | 23/45 |
| 稀疏 v2 | 14/15 | 7/15 | 15/15 | 36/45 |
| 混合 v1 | 13/15 | 14/15 | 15/15 | 42/45 |
| 混合 v2 | 15/15 | 14/15 | 15/15 | 44/45 |

[稀疏编码 v2](../backend/embedding.py)保留编号和版本，查询时忽略未知词且只计算一次 IDF。文档端采用 BM25 的 b=0 变体，按局部词频做饱和，牺牲长度归一化来避免追加后旧文档权重过时。此实验同时改变了分词与计分，单独因素的贡献尚未分离。

在这组小语料下，纯向量最强。混合 v2 相对混合 v1 多命中 2 道，不能直接推断真实语料增益。15 道无答案题里，纯向量和混合 v2 均有 15 道返回了候选，未测试最终回答是否拒答。报告中的 P95 只含本地检索调用，不含向量化和回答生成。扩展检索分支融合与故障降级另由[单元测试](../backend/tests/test_rag_reliability.py)验证。

### 从原文核对结果

- **编号匹配**　[ID08](retrieval/README.md#标识符) 问“AG-1008 表示什么问题？”[原文](retrieval/synthetic.txt#L8)给出并发编辑冲突及处理方式。稀疏 v1 和混合 v1 都没在前五名找到它，两个 v2 都把它排在第一。
- **混合检索漏召回**　[SEM05](retrieval/README.md#语义改写) 问“上传了很多条记录，怎么找出哪些条目有问题？”纯向量第一名就是[下载错误清单](retrieval/synthetic.txt#L20)。混合 v2 第一名是[单次提交上限](retrieval/synthetic.txt#L37)，前五名都没找到错误清单。
- **同一段材料能回答哪些问题**　[MULTI01 和 NEG03](retrieval/README.md#怎么读排名) 都召回了[归档时间和保留期](retrieval/synthetic.txt#L31-L32)。材料能回答几点开始、留多久，没写压缩算法。

### 复现检索

在仓库根目录运行。第一条命令只需 Python 标准库，检查公开样本与原始输入、归档排名是否一致。第二条使用项目 Python 环境、本机端口 19530 的 Milvus 和已缓存的 BGE-M3。新结果写入临时目录，保留仓库中的历史结果。

```powershell
python -B evals/export_retrieval.py --check
.\.venv\Scripts\python.exe -B evals/bench_retrieval.py --output "$env:TEMP/agent-console-retrieval.json"
```

[评测脚本](bench_retrieval.py)从 JSON 读取每题的 `evidence`，把每段作为独立片段写入同一套语料。编号由题号和段落序号组成。上传 TXT 到产品页面时会经过文档解析和切块，可能改变片段边界。要复现原实验，请使用上面的脚本。更新原始样本及结果后，运行 `python evals/export_retrieval.py` 重新生成公开文件。

### 旧索引迁移

旧词表沿用 v1。新库用新的集合与配套 v2 词表。切勿删除旧词表后对原集合继续写入。预检只读取源库的元数据和计数。

```powershell
& $py backend/rag_reindex.py --target-collection embeddings_bge_m3_v2 --target-state data/bm25_v2.json
```

计划切换时先暂停文档写入，给上述命令追加 `--apply`。它只复制活跃叶块并复用 dense 向量，目标集合和目标词表都必须不存在。核对复制数量后用输出的 `MILVUS_COLLECTION` 和 `BM25_STATE_PATH` 成对切换并重启，抽查检索后再恢复写入。切换前保存旧配置，未新增写入时可切回原配置。重建失败需检查目标是否有部分写入，再选择新目标。脚本不自动删除原库或切换配置。

## 回归和费用

```powershell
# 固定结果自检、按 Git 改动选测、完整本地复跑
& $py -B evals/check.py
& $py -B evals/check.py --changed
& $py -B evals/check.py --all --milvus --docker
```

默认核对样本哈希、逐题证据命中、分母、汇总和面经索引。加 `--changed` 时检查相对 HEAD 的变更及新增文件，前端触发 npm 测试，后端及评测变更触发临时项目测试与 120 次离线回放。`--all` 忽略差异执行两端。加 `--milvus` 需本地 19530 端口可用且预先缓存 BGE-M3，再执行真实集成、短句检索、[技术文档上传与检索](manuals/README.md)和[记忆评测](MEMORY.md)。`--docker` 运行[容器集成](ISOLATION.md)，需本地缓存 `python:3.12-alpine`。评测只创建临时集合，在退出时清理。新跑结果写到临时目录，仓库内的历史数据保留不动。

[用量记录](../backend/run_metrics.py)覆盖由项目统一模型工厂产生并触发回调的调用，按节点累加，保留最近 128 条明细。执行耗时排除等待人工确认的时间。Token 只累加上报值，费用要求每个模型都上报用量且已在 `MODEL_PRICES_PER_MILLION` 配置同币种单价。缺失时为未知。计量字段不保存提示词和工具参数。外部服务、向量化、独立记忆服务和供应商实际结算另计。

[PR 检查](../.github/workflows/agent-checks.yml)按改动路径触发快照复算、评测器单测与前端回归。后端全量、Docker、Milvus 与本地模型依赖在开发机验证。仓库快照保留耗时与失败项，CI 不要求随机生成的模型输出与历史分数相同。
