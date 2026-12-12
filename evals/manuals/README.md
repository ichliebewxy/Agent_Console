# 用项目技术文档测试检索

[逐题查看问题、原文和名次](RANKS.md) · [题目和标注](cases.json) · [首轮排名](initial.json) · [复测排名](results.json) · [运行脚本](../bench_manuals.py)

**为什么单看 Hit@5 不够？** [M04](RANKS.md#双证据) 同时问“同名文档替换在哪一步切换可见版本”和“排障时需要检查哪个父块文件是否可写”。三种方法都找到了[更新 SQLite 活动版本指针](retrieval.txt#L27)，都漏掉了[检查 `data/parent_chunks.json` 是否可写](troubleshooting.txt#L37)。这道题计为命中，仍缺一半证据。

## 结果

本机使用 BGE-M3 和 Milvus，上传 5 份技术文档，共 91 个叶块。问题由项目维护时根据文档编写，含 16 道单证据题、8 道双证据题和 8 道文档未提供答案的题。没有使用用户会话、客户资料或外部模型服务。

| 复测配置 | 至少命中一段 | 找齐全部证据 | 双证据题找齐 | 平均返回字符数 |
|---|---:|---:|---:|---:|
| 纯向量 | 24/24 | 21/24 | 5/8 | 968.0 |
| 混合检索 | 24/24 | 22/24 | 6/8 | 1079.9 |
| 混合检索加父块合并 | 24/24 | 23/24 | 7/8 | 1831.2 |

- **什么时候父块有用？** [M07](RANKS.md#双证据) 需要同时查容器内存和命令超时。混合检索只找到了超时，合并后的第一条就包含[相邻两行的两项限制](isolation.txt#L42-L43)。相较于不合并，全部 32 题的平均返回字符数增加约 70%。这里固定返回条数，未固定上下文长度。
- **什么时候重复切块会挤掉答案？** 首轮 [M03](RANKS.md#双证据) 的纯向量前五名有两条来自同一段记忆说明。复测取更多候选，按文件、页和完整正文去重，默认写入范围出现在第五名。首轮纯向量取 5 条，复测取 15 条再去重，两项变化共同作用。两轮混合检索均取 15 条，重复占位的题数从 2 道降到 0 道。
- **没有答案呢？** 三种方法对 8 道无答案题都返回了候选。比如文档说明如何启用审批，没写超时会发邮件给谁。本实验只测检索。使用相同问题生成回答的实验见[最终答案与拒答率](../ANSWERS.md)。

## 五份原文

从 [daffb66 版本](https://github.com/ichliebewxy/Agent_Console/tree/daffb661dc4bc24fd0236d660ce36535bacf90c3) 固定以下内容，按 UTF-8 文本上传，保留 Markdown 表格、代码和流程图源码。与[短句合成实验](../retrieval/README.md)分开建库和计分。这批公开材料用于回归和问题定位，题目与产品同源，样本很小，不能据此估计生产表现。

| 文件 | 仓库中的来源 | 叶块数 |
|---|---|---:|
| [运行、恢复和审批](runtime.txt) | [项目说明 L64–176](https://github.com/ichliebewxy/Agent_Console/blob/daffb661dc4bc24fd0236d660ce36535bacf90c3/README.md#L64-L176) | 43 |
| [检索与索引迁移](retrieval.txt) | [项目说明 L264–317](https://github.com/ichliebewxy/Agent_Console/blob/daffb661dc4bc24fd0236d660ce36535bacf90c3/README.md#L264-L317) | 14 |
| [故障排查](troubleshooting.txt) | [项目说明 L958–1011](https://github.com/ichliebewxy/Agent_Console/blob/daffb661dc4bc24fd0236d660ce36535bacf90c3/README.md#L958-L1011) | 10 |
| [记忆评测](memory.txt) | [完整实验说明](https://github.com/ichliebewxy/Agent_Console/blob/daffb661dc4bc24fd0236d660ce36535bacf90c3/evals/MEMORY.md) | 9 |
| [Docker 隔离](isolation.txt) | [完整验收说明](https://github.com/ichliebewxy/Agent_Console/blob/daffb661dc4bc24fd0236d660ce36535bacf90c3/evals/ISOLATION.md) | 15 |

## 从上传到计分

1. 复制后端源码到临时目录。在进程内通过 FastAPI 的 `POST /documents/upload` 上传 5 个 TXT，使用 `GET /documents` 核对活动版本的叶块数。题干和标注均不写入知识库。
2. 使用产品的三级切块，最大长度分别为 1200、600、300 个字符，重叠参数为 240、120、60。仅叶块写入随机命名的 Milvus 集合，父块保存在独立临时目录。
3. CPU 本地编码，使用 1024 维 BGE-M3。复测的三种配置均先取 15 条候选。混合检索使用稀疏 v2 与 RRF。当父块合并开启时，同一父块至少命中两个不同子块才上卷。最终最多保留 5 条。关闭查询扩展、在线重排和回答生成。
4. [评分器](../manual_scoring.py)按文件名和**完整标注短语**匹配。每条证据只记首次命中的名次，同一片段可以覆盖两条证据。不同文件里的相同短语不能替代指定来源。语义相同但缺少标注短语的片段也不计分。
5. 每个排名元素为 `[文件名, 起始字符, 结束字符, 层级]`，使用换行归一为 LF 的原文，起点从 0 开始、终点不包含在内。相同正文取首个对应区间。平均返回字符数按全部题目的片段长度总和除以 32 计算，未折算成 token。

## 复现

仓库根目录下，用 Python 即可核对归档数据与展示表，无需向量模型。

```powershell
python -B evals/bench_manuals.py --verify evals/manuals/results.json
python -B evals/manual_report.py --check
```

重跑需要项目依赖、已缓存的 `BAAI/bge-m3` 和本地 Milvus（127.0.0.1 端口 19530）。脚本为本次实验创建独立集合并在退出时清理。输出文件必须是新路径，避免覆盖既有实验。

```powershell
$out = Join-Path $env:TEMP ("agent-manuals-" + [guid]::NewGuid() + ".json")
.\.venv\Scripts\python.exe -B evals/bench_manuals.py --output $out
python -B evals/bench_manuals.py --verify $out
```

`evals/check.py --milvus` 会额外检查叶块数量、重复结果和三种检索方法的证据覆盖。若有意修改切块或更新语料，先审查逐题差异，再更新归档并运行 `python evals/manual_report.py` 生成展示表。
