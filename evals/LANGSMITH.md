# 用 LangSmith 比较技术文档检索

[实测表](../README.md#langsmith-检索评测) · [机器可读结果](langsmith_results.json) · [逐题原文与名次](manuals/RANKS.md) · [运行入口](bench_langsmith.py)

## 这次测了什么

2026-12-12 使用 LangSmith Python SDK 0.7.22、本机 BGE-M3（CPU）和 Milvus 2.5.14。固定 [5 份公开原文和分块参数](manuals/README.md)，每次重建一个临时集合。先经 FastAPI 上传和核对 91 个叶块，再按三种策略分别执行 `Client.evaluate`。三个目标使用同一份 [32 题标注](manuals/cases.json)，不把题目和标注写入检索库。

- `dense` 只取向量候选。为避免重叠切块挤占名次，先取 15 条再去重。
- `hybrid` 用向量、稀疏检索和 RRF 融合结果，保留叶块。
- `merged` 在混合检索基础上启用父块合并。同一父块下至少命中两个不同子块才上卷。

每种策略最多返回 5 条。检索目标只接收题号和问题，评分器额外接收参考证据。按文件名与完整短语判定命中，不接受其他来源的同名短语。该规则可复算，可能漏计语义正确的改写。问题与项目文档同源，样本较小，不能由此推断线上表现。

## 如何复现

从仓库根目录运行，使用已安装项目依赖的 Python 3.12。默认路径通过 SDK 回放 [已保存的 Top 5 原文区间](manuals/results.json)，不读取项目的密钥，不需要网络、模型或 Milvus。

```powershell
python -B evals/bench_langsmith.py
python -B -m pytest -q evals/test_langsmith.py evals/test_ls_metrics.py evals/test_ls_remote.py
```

如需从文档上传开始实测，先缓存 `BAAI/bge-m3` 并启动本地 Milvus（127.0.0.1，端口 19530）。每次从新进程运行，脚本会在退出时清理临时集合。输出路径必须是新文件。

```powershell
$prefix = Join-Path $env:TEMP ("rag-" + [guid]::NewGuid())
python -B evals/bench_langsmith.py --live --output "$prefix.json" --details-jsonl "$prefix.jsonl"
```

`--output` 只写汇总。用 `--details-jsonl` 可逐题检查三种方法的分值与 `evidence_ranks`，名次从 1 起，顺序与标注一致，未命中为 `null`。例如 M04 的三组名次均为 `[1, null]`。结果文件可供人工审查，不能当成云端 Experiment 的回执。

## 怎样读评分

| 键 | 每种策略的样本数 | 计算方法 |
|---|---:|---|
| `hit_at_5` | 24 | 至少命中一个标注短语记 1 |
| `all_at_5` | 24 | 全部必要证据都出现记 1 |
| `evidence_recall_at_5` | 24 | 每题命中证据数除以该题证据总数，再对题目取均值 |
| `negative_has_candidates` | 8 | 无答案题仍返回候选记 1，不衡量最终是否拒答 |
| `context_chars` | 32 | 返回正文字符数之和，重复内容照计，未折算成 token |
| `distinct_top5` | 32 | 同一文件中不存在完全相同的返回正文记 1 |

单证据和双证据题共 24 道，各记 5 项。8 道无答案题各记 3 项。每种策略共 144 项，三组共 432 项。缺失、不适用和得零分分别处理。任一问题漏跑、重复、失败或评分与本地复算不一致都会中止生成报告。

## 可选的 LangSmith 工作区记录

**只导入题集**时，先导出 JSONL。按命令输出的数据集名创建数据集，选择 `case_id`、`question` 为输入，`evidence` 为输出，保留嵌套数组和空数组。若只想浏览逐题成绩，可将上面的详细结果单独导入另一个数据集，把三种方法也设为输出。不要将成绩写回题集。

```powershell
python -B evals/bench_langsmith.py --dataset-jsonl "$prefix-cases.jsonl"
```

**记录原生实验**时，在运行进程中配置 [LangSmith API 密钥](https://docs.langchain.com/langsmith/create-account-api-key) `LANGSMITH_API_KEY`。有多个工作区时显式设置 `LANGSMITH_WORKSPACE_ID`，按所在区域设置 `LANGSMITH_ENDPOINT`。只有 `--upload` 才从项目根目录的 `.env` 读取上述三项，优先使用进程环境变量。不要把密钥、带账号标识的控制台链接或私有运行日志提交到仓库。

```powershell
python -B evals/bench_langsmith.py --upload
```

1. 根据五份正文和题集的 SHA-256 指纹确定数据集名。同名时先按题号逐条核对输入和参考输出。题集不一致会停止，不会覆盖或自动修补远端数据。
2. 重新执行本地检索，并以 `agent-console-rag-dense`、`agent-console-rag-hybrid`、`agent-console-rag-merged` 为前缀分组。上传范围包括公开问题、参考证据、命中的公开正文及其来源和层级、运行与评分记录。不会请求生成模型。工作区的用量和保留策略仍然适用。
3. 上传后回读每组 32 个目标运行，核对题目关联、输入、输出与 144 项评分。索引延迟时仅重查，全部通过才报告 `remote_verified=true`。若中途中断，先检查工作区已有记录，再决定是否重跑。再次执行会创建新实验。
4. 仓库中的汇总来自 `--upload`，`remote_verified=true`。本次三个实验的目标运行和分数已经回读，均与两轮 `--live` 本地实测一致。为保护工作区隐私，公开报告省略账号地址和运行 ID。离线回放和 `--live` 的 `remote_verified` 均为 `false`。

CI 通过 SDK 离线回放校对汇总、逐题名次和 README 表格。模拟测试覆盖远端索引延迟、错误分值、题集变动和运行错配。

设计参考 LangSmith 官方的 [评测快速入门](https://docs.langchain.com/langsmith/evaluation-quickstart)、[RAG 评测](https://docs.langchain.com/langsmith/evaluate-rag-tutorial)、[代码评分器](https://docs.langchain.com/langsmith/code-evaluator-sdk) 与 [本地评测](https://docs.langchain.com/langsmith/local)。
