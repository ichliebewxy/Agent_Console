# 技术文档检索逐题结果

[实验说明](README.md) · [双证据](#双证据) · [单证据](#单证据) · [无答案](#无答案) · [原始排名](results.json)

名次从 1 开始，按证据列的顺序排列。“缺”表示前五条没有找到该证据。同一片段可能同时包含两条证据。平均字符数按全部 32 题计算。

| 方法 | 至少一段 | 全部证据 | 双证据题找齐 | 无答案题返回候选 | 平均字符数 |
|---|---:|---:|---:|---:|---:|
| 纯向量 | 24/24 | 21/24 | 5/8 | 8/8 | 968.0 |
| 混合 | 24/24 | 22/24 | 6/8 | 8/8 | 1079.9 |
| 混合加父块 | 24/24 | 23/24 | 7/8 | 8/8 | 1831.2 |

## 重叠切块带来的重复

按同名文件的相同字符区间统计，一道题最多记一次。首轮纯向量直接取 5 条，复测先取 15 条再去重。两轮混合检索均取 15 条候选。

| 方法 | 首轮有重复的题号 | 复测有重复的题号 |
|---|---|---|
| 纯向量 | S10、M03、M05、M06、N07、N08 | 无 |
| 混合 | M06、N07 | 无 |
| 混合加父块 | M06、N07 | 无 |

## 双证据

| 题号 | 问题 | 标注的必要证据 | 纯向量 | 混合 | 混合加父块 |
|---|---|---|---:|---:|---:|
| M01 | Agent 模型的调用上限是多少？触发上限时未通过验收的工作流文件会发布吗？ | [runtime.txt L21](runtime.txt#L21) 100 次 Agent 模型调用<br>[runtime.txt L23](runtime.txt#L23) 本步骤尚未验收的文件不会发布 | 1、4 | 1、2 | 1、2 |
| M02 | 从过去的检查点做 rollback，源文件下载地址还在吗？子运行用量从哪开始算？ | [runtime.txt L31](runtime.txt#L31) 源运行及其已提交文件的签名下载链接保留<br>[runtime.txt L41](runtime.txt#L41) 分叉从空计量开始 | 2、缺 | 1、2 | 1、2 |
| M03 | 会话记忆默认写入哪里？压缩后补充用户原话最多能用多少字符？ | [runtime.txt L60](runtime.txt#L60) 默认是当前会话<br>[memory.txt L19](memory.txt#L19) 最多再用 2,000 个序列化字符 | 5、2 | 2、1 | 2、1 |
| M04 | 同名文档替换在哪一步切换可见版本？排障时需要检查哪个父块文件是否可写？ | [retrieval.txt L27](retrieval.txt#L27) 成功后更新 SQLite 活动版本指针<br>[troubleshooting.txt L37](troubleshooting.txt#L37) `data/parent_chunks.json` 是否可写 | 1、缺 | 1、缺 | 1、缺 |
| M05 | 稀疏索引迁移后要成对修改哪些配置？BGE-M3 默认输出多少维？ | [retrieval.txt L54](retrieval.txt#L54) 成对修改 `MILVUS_COLLECTION` 和 `BM25_STATE_PATH`<br>[troubleshooting.txt L5](troubleshooting.txt#L5) BGE-M3 默认 1024 维 | 5、1 | 3、2 | 3、2 |
| M06 | 切换到 Docker 沙箱会怎样处理已选的本地目录？沙箱快照最多能放多少个目录项？ | [runtime.txt L101](runtime.txt#L101) 解除当前会话对本地文件夹的绑定<br>[isolation.txt L40](isolation.txt#L40) 输入上限为 512 个目录项 | 2、缺 | 1、2 | 1、2 |
| M07 | 容器最多能用多少内存，命令时间上限怎样计算？ | [isolation.txt L42](isolation.txt#L42) 192 MiB 内存<br>[isolation.txt L43](isolation.txt#L43) 取 `LOCAL_RUN_TIMEOUT` 和 120 秒中的较小值 | 1、2 | 缺、1 | 1、1 |
| M08 | 首次检索服务故障是否还会改写问题？只有部分扩展分支失败时 trace 的状态值是什么？ | [retrieval.txt L35](retrieval.txt#L35) 初次检索失败时跳过问题改写<br>[retrieval.txt L36](retrieval.txt#L36) `partial` &#124; 部分扩展分支出错 | 2、2 | 1、1 | 1、1 |

## 单证据

| 题号 | 问题 | 标注的必要证据 | 纯向量 | 混合 | 混合加父块 |
|---|---|---|---:|---:|---:|
| S01 | Goal 要重做上一次验收失败的任务，聊天框里输入哪条命令？ | [runtime.txt L19](runtime.txt#L19) 也可输入 `/goal retry` | 1 | 1 | 1 |
| S02 | 工作流恢复时传的检查点过期，会返回哪个 HTTP 状态？ | [runtime.txt L29](runtime.txt#L29) 旧检查点返回 409 | 3 | 5 | 1 |
| S03 | 交付物在验收之后、发布之前被修改，暂停原因叫什么？ | [runtime.txt L37](runtime.txt#L37) 内容变化时暂停并报告 `artifact_mismatch` | 1 | 1 | 1 |
| S04 | 工作流运行的节点耗时会算上人工处理花掉的时间吗？ | [runtime.txt L41](runtime.txt#L41) 人工等待时间不计入 | 1 | 1 | 1 |
| S05 | 当前打开的待审批工具一直没人点确认，多久后会自动拒绝？ | [runtime.txt L111](runtime.txt#L111) 90 秒未确认则拒绝 | 1 | 1 | 1 |
| S06 | 查询的词都没在稀疏词表中出现，这时检索走哪条路？ | [retrieval.txt L33](retrieval.txt#L33) 查询稀疏向量为空时只走 dense | 1 | 1 | 1 |
| S07 | 重排服务返回 503 时，原先的候选名次会怎样？ | [retrieval.txt L38](retrieval.txt#L38) 收到 503、空结果或非法排名时保留原顺序 | 1 | 1 | 1 |
| S08 | 旧版词表继续追加文档，编码版本会自动升级吗？ | [retrieval.txt L42](retrieval.txt#L42) 已有 v1 词表继续使用 v1 编码，包含后续写入 | 1 | 1 | 1 |
| S09 | Milvus 客户端遇到 closed channel，程序自己会再试几次？ | [troubleshooting.txt L14](troubleshooting.txt#L14) 自动重连并重试一次 | 1 | 1 | 1 |
| S10 | 前端收不到流式回复，Nginx 应该把哪个缓冲相关的响应头设成 no？ | [troubleshooting.txt L50](troubleshooting.txt#L50) `X-Accel-Buffering: no` | 1 | 1 | 1 |
| S11 | 旧二进制 Word 文件上传出错，没安装 Word 有什么替代方案？ | [troubleshooting.txt L29](troubleshooting.txt#L29) 无 Word 时安装 LibreOffice 或 antiword | 3 | 2 | 2 |
| S12 | 压缩实验里那条超长用户原话放不下，具体怎么处理？ | [memory.txt L19](memory.txt#L19) 整条放不下就跳过，避免截断后改变原意 | 2 | 2 | 1 |
| S13 | 记忆纠错实验把哪个项目编号改成了哪个新编号？ | [memory.txt L21](memory.txt#L21) 将项目编号 P21 更正为 P44 | 1 | 1 | 1 |
| S14 | 记忆实验怎么确保用户偏好没有被污染进历史消息？ | [memory.txt L21](memory.txt#L21) 确认注入内容未写进对话历史 | 1 | 3 | 3 |
| S15 | 沙箱验收中，程序伪造了通过标记，验收器实际读到的退出码是多少？ | [isolation.txt L33](isolation.txt#L33) 验收记录退出码 7，判定失败 | 3 | 1 | 1 |
| S16 | 容器命令的输出限制按字符还是字节计算？ | [isolation.txt L43](isolation.txt#L43) **字节**，再按 UTF-8 解码 | 2 | 2 | 2 |

## 无答案

下列问题没有标注答案。右侧只展示第一条候选的开头，相关词不代表能回答问题。

| 题号 | 问题 | 混合加父块的首条候选节选 |
|---|---|---|
| N01 | Goal 判断器每调用一次固定扣多少钱？ | [runtime.txt L17](runtime.txt#L17) 请求明确写出「生成 report.md」这类具名文件时，会自动添加 &#96;file_exists&#96;。API 显式传… |
| N02 | 审批超时后系统会给哪个邮箱发通知？ | [runtime.txt L35](runtime.txt#L35) 工具已返回成功、随后模型超时，可以重放成功回执。若上次写入状态为 &#96;started&#96; 或 &#96;unknown&#96;，… |
| N03 | Milvus 生产集群要跨几个可用区部署？ | [runtime.txt L53](runtime.txt#L53) ## 长期记忆（mem0）  &#42;&#42;两种向量存储各自负责什么？&#42;&#42; 上传的文档由 &#96;milvus_writer.… |
| N04 | 知识库支持的 PDF 最高版本号是多少？ | [retrieval.txt L40](retrieval.txt#L40) ### 稀疏索引版本与迁移  &#91;稀疏编码&#93;(backend/embedding.py)在新词表上默认使用 v2… |
| N05 | 记忆评测的参与用户平均年龄是多少？ | [memory.txt L1](memory.txt#L1) # 长对话压缩与跨会话记忆评测  &#91;固定样本&#93;(memory_cases.json) · &#91;逐项结果&#93;(mem… |
| N06 | 项目删除后几天才能恢复记忆？ | [runtime.txt L62](runtime.txt#L62) - &#42;&#42;本地化存储&#42;&#42;：全部落在 &#96;data/mem0/&#96;（默认），包括本地 Qdrant 向量库与 SQLi… |
| N07 | 当前沙箱镜像每周哪一天自动更新？ | [runtime.txt L101](runtime.txt#L101) 在配置中心选择 Docker 沙箱并保存会解除当前会话对本地文件夹的绑定。文件工具负责持久化，命令对临时副本的… |
| N08 | BGE-M3 在 A100 上部署需要多少显存？ | [memory.txt L23](memory.txt#L23) 指标仅反映这些合成样本上的输入可见性。评测用固定摘要和输入捕获器代替在线模型，未测试回答是否遵守约束、自动记忆… |
