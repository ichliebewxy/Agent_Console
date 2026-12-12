# 最终回答的准确率与拒答率

[返回项目首页](../README.md#langsmith-最终回答与拒答) · [问题和证据](manuals/cases.json) · [五份原文](manuals/README.md#五份原文) · [参考答案及必要事实](manuals/answer_keys.json) · [复核差异](manuals/answer_reviews.json)

## 阅读一次实验

以 M04 为例，问题有两问。“同名文档替换在哪一步切换可见版本？排障时需要检查哪个父块文件是否可写？”

1. [检索说明](manuals/retrieval.txt#L27)给出了 SQLite 活动版本指针的切换时机。[排障说明](manuals/troubleshooting.txt#L37)明确要求检查 `data/parent_chunks.json` 是否可写。
2. [首轮前五名](manuals/RANKS.md#双证据)只有第一项的直接证据。备份清单里有这个文件名。基线推断出了正确的文件名，因此必要事实得分为 1，但清单不能证明排障时需要检查可写性。固定证据校验组选择拒答，按全库可答性计一次误拒。
3. 试验组分开做混合检索，仍缺排障说明。排查发现，按第二问单独做稀疏检索时，目标叶块位于第 5 名。最终版在每个子问的前 15 个稀疏候选中，先按匹配的连续四字符片段数排序，同分沿用原顺序。各路与首轮结果交错去重，最多保留五条，再核对完整问题。
4. 最终版引用 [1] `retrieval.txt` 和 [2] `troubleshooting.txt`，同时答出指针切换与文件可写性。按字符区间分别为 `[730,988)` 和 `[1189,1404)`。S14 从长父块重新定位到短叶块，引用 [3] 和 [4]。另一道触发补检的 N05 缺少参与用户年龄，复查后仍拒答。

## 四组对照

| 方法 | 生成器看到的材料 | 逐题输出 |
| --- | --- | --- |
| `baseline` | 用原系统提示和模拟的检索工具消息重建旧版最后一步，直接生成答案 | [固定前五名](answer_results.json) |
| `guarded` | 同样的五段文本。要求结构化回答、连续原文和二次模型核对 | [固定前五名](answer_results.json) |
| `adaptive` | 首次实时实验。初次证据不足时，把多问拆成混合检索分支，再合并 | [试验版归档](answer_pilot_results.json) |
| `lexical` | 当前 `/kb` 检索和生成函数。按需补查独立稀疏叶块 | [最终版归档](answer_live_results.json) |

固定组从 [归档排名](manuals/results.json) 的半开字符区间还原原文。实时组在临时后端通过上传接口建立独立 Milvus 集合，BGE-M3 在 CPU 上编码，检查五份文档的 91 个叶块和每题初次 Top 5 的顺序。退出时删除本次集合。补检的查询和最终排名另记在 `output.followup_queries` 与 `output.ranking`，引用编号从 1 开始。未补检的题沿用 `merged` 排名。

`/kb` 不使用会话历史、长期记忆、MCP 或自动工具选择。实验关闭外部重排，调用 [strict_lookup](../backend/kb_turn.py)，不测前端、请求排队和自动路由。两到三个不同的问号分句才分路。未分路且有一级大父块时，可以用原问题重新查短叶块。已有证据足够、没有候选、服务异常均不补检。只有出现新片段才会重新生成一次。常规回答最多需要一次生成和一次核对，补检会增加延迟和模型费用。

## 评分口径

沿用 [LangSmith 的 RAG 评测方法](https://docs.langchain.com/langsmith/evaluate-rag-tutorial)区分检索与答案正确性，通过 [SDK 自定义评分器](https://docs.langchain.com/langsmith/code-evaluator-sdk)给每次运行记录以下指标。

| 指标 | 分母 | 记 1 的条件 |
| --- | ---: | --- |
| `answer_correct` | 24 | 覆盖全部必要事实且无实质矛盾。单证据 16 题、双证据 8 题，误拒也占分母 |
| `correct_refusal` | 8 | 全库缺少答案，明确拒绝给出所问事实，不追加猜测 |
| `false_refusal` | 24 | 全库有答案却拒答，包括漏检导致的拒答 |
| `unsupported_answer` | 8 | 缺依据时仍回答、猜测或只回答一部分 |
| `refused` | 32 | 最终文本被判为拒答，包含正确拒答和误拒 |
| `task_success` | 32 | 可答题答对或无答案题正确拒答 |
| `unavailable` | 32 | 检索或模型服务异常、输出无效、引用校验出错 |

每题适用 5 个指标。异常保留在对应分母中，既不给通过分，也不计拒答。模型说“资料不足”后继续猜测按错误处理。准确率反映必要事实命中，不能保证每句话都有原文支持。

生成、证据核对和最终裁判分别调用 `deepseek-flash`，温度为 0，关闭思考，评测客户端禁用自动重试。模型输出使用 [JSON 模式](https://api-docs.deepseek.com/guides/json_mode)和严格字段校验。生成器只收到问题、候选材料和提示，不含题号、标准答案或正负标签。核对器只读问题、草稿、引用及其来源。最终裁判只读问题、最终回答、标准答案和必要事实，未提供方法名或检索排名。部分编号、拒答模板仍可能让裁判猜出策略。

## 为什么保留两套分数

自动裁判将基线的 8 道无答案题全部判作正确拒答。第二轮用独立的 AI 审阅逐条对照原文和标准，发现以下 3 个误判。没有人工标注员参与。

| 题号 | 原回答中的问题 | 复核处理 |
| --- | --- | --- |
| N01 | 把费用估算推断为判断器实际扣费方式 | 计为无依据回答 |
| N07 | 推测管理员更可能手动配置、不会按周更新 | 计为无依据回答 |
| N08 | 声明没有实测数据后又估算 A100 需要 4–8 GB 显存 | 计为无依据回答 |

其余 125 个自动判定和复核结果一致。基线复核后通过 29/32。最终组可答题正确 24/24，无答案题正确拒答 8/8，误拒 0/24，总拒答 8/32。按[归档测试](test_bench_answers.py)从引用编号反查，24 道可答题使用的片段覆盖了全部 32 条标注证据。

[复核程序](answer_review.py)先验证归档与 SHA-256，只对这批原始回答应用[逐条改判](manuals/answer_reviews.json)。分别在 LangSmith 查看 `reviewed_task_success`、`reviewed_refused`、`reviewed_answer_correct` 和 `reviewed_correct_refusal`。各题记录前两项和对应分组的一项。复核后的误拒率可用可答题中的 `reviewed_refused` 计算。上传按运行和指标生成固定 ID，重试只补缺项，原始分数保持不变。

## 复现

在仓库根目录使用项目 Python 3.12 环境。前三条命令回放已有答案并复算，不需要凭证、联网或向量数据库。

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py -B evals/bench_answers.py
& $py -B evals/bench_answers.py --milvus
& $py -B evals/answer_review.py
& $py -B -m pytest -q evals
```

以下命令会产生模型费用。使用环境变量或未跟踪的根目录 `.env` 设置 DeepSeek 的 `CHAT_API_KEY`。要把实验写进自己的 LangSmith 工作区，还需设置 `LANGSMITH_API_KEY`，可选 `LANGSMITH_ENDPOINT` 和 `LANGSMITH_WORKSPACE_ID`。上传时会将公开题目、参考答案、证据标注、生成结果及评分发往 LangSmith。模型输入发送到 DeepSeek。每次输出使用新文件名。

```powershell
# 固定证据两组，只在本地保留结果。改用 --upload 会同时写入 LangSmith
& $py -B evals/bench_answers.py --live --output fixed-new.json

# 当前策略，须有缓存的 BAAI/bge-m3 和本机 127.0.0.1:19530 的 Milvus
& $py -B evals/bench_answers.py --milvus --upload --output live-new.json
```

`--milvus` 单独使用时只回放当前策略的归档。历史试验版由 `answer_review.py` 复算。上传使用 `Client.evaluate` 和已校验的同名数据集，随后逐行回读输入、输出和评分。中断后如仅基线已完成，可在固定组命令中使用 `--upload --resume-baseline <实验ID>`，程序先核对数据集、运行和分数，再生成校验组。新生成的回答不会自动套用历史复核。

## 结果边界

样本来自同一仓库的五篇技术文档。S01、M07、N02 和 M04 还用于接口验证，M04 和 S14 用于分析补检问题。这是开发回归集，缺少独立留出集。各组各跑一次，模型服务可能随时间变化，同样的输入也可能产生不同结果。无答案组每变化一题，比例就变化 12.5 个百分点。不能把当前分数外推到其他知识库或线上流量。
