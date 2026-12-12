# Agent 开发面经与项目改进

调研窗口为北京时间 **2026-11-13 至 2026-12-12**，含首尾共 30 个自然日。资料截至 12 月 12 日采集时，后续发帖不在这份快照中。

[合并索引与去重明细](catalog.md) · [逐篇摘要数据](nowcoder.json) · [牛客站内候选清单](edge_candidates.csv) · [面栈关联题数据](mianstack.json) · [改进后实验](../../evals/README.md)

**站内检索记录**　12 月 12 日在已登录的 Edge 中搜索[牛客 Agent 面经](https://www.nowcoder.com/search/all?query=Agent+%E9%9D%A2%E7%BB%8F&type=all&subType=818)，选择“面经”和“最新”，另查[Agent 面经话题](https://www.nowcoder.com/creation/subject/bdbbe1dc5f2d4396b09a261d2871ad01)。搜索结果第 7 页进入 11 月 12 日及更早的记录，继续核对第 8 页。前 8 页共读取 159 张带正文链接的卡片，按显示日保留 140 个不同的原帖链接。候选清单保存页码、卡片序号、显示日期和链接，未保存账号信息。显示日期可能为编辑日，结果还包括弱相关岗位和重复发布。候选清单与下文逐篇核验有重合，不参与加总。搜索结果会随时间和排序变化，不能证明已穷尽站内所有文章。

**一个由面经触发的改动**　[蔚森智能两轮面试复盘](https://www.nowcoder.com/feed/main/detail/9885ed76dc5f46b0aee12f98cb2ea8aa)提到循环无法结束以及错误结果的发布控制。现在工作流触发 Agent 轮次上限后，任务中心能显示等待处理的步骤和 `cycle_limit`，已写入暂存区的文件不会提前发布。可运行[普通与流式接口回归](../../backend/tests/test_delivery_acceptance.py)，检查人工恢复后的下载结果。

**怎么筛选候选清单**　CSV 中的 `topic` 是题目概括，`display_date` 为卡片显示日，`verified_publish_date` 仅填逐篇核实的首发日。按 `coverage` 可筛出 33 条仅在逐篇整理中出现的记录、22 条两边都有的记录、9 条仅在面栈索引中的记录，以及 76 条只作检索线索的记录。55 条逐篇核实的站内候选里有 5 条显示日与首发日不同。下文另有 11 条逐篇核实记录来自其他检索途径。

## 用一次任务演示回答五个问题

以下问题是按原帖概括的面试方向，演示方法针对本仓库设计。建议固定一份输入，在正常执行、故障、恢复三种情况下保留日志和最终产物。

| 面试追问 | 在 Agent Console 展示什么 | 结论边界 |
|---|---|---|
| [腾讯 WXG](https://www.nowcoder.com/feed/main/detail/41d30b472f9047d19092caafc3016e3c?sourceSSR=enterprise)问到现场运行，[快手](https://www.nowcoder.com/feed/main/detail/b6173ec419ba488aaeee2875ac5d1cd1?sourceSSR=enterprise)追问怎样发现交付遗漏 | [通过 HTTP 演示交付](../agent-review/demo_delivery.py)，让执行器声称成功但漏写文件，展示服务端拦截、重做和下载 | 说明哪些节点采用模拟输出。文件存在和格式合格只能证明已检查的条件 |
| [度小满](https://www.nowcoder.com/discuss/957293317790629888?sourceSSR=post)和[科大讯飞](https://www.nowcoder.com/feed/main/detail/f42d0f8b3a264cb98bd07e55dc1a9e78?sourceSSR=dynamic)都问到有副作用的工具 | 在[工具重试测试](../../backend/tests/test_tool_replay.py)中改变调用顺序，比较已有成功回执、同参有意重复、写入结果未知三种情况。用[分叉测试](../../backend/tests/test_fork_transactions.py)说明两个版本的下载内容 | 超时后要先判断外部动作是否可能落地。跨服务的唯一执行保证仍依赖下游支持 |
| [字节](https://www.nowcoder.com/feed/main/detail/15088f2c0fd545b9bc37bd9becf58c90?sourceSSR=users)问检索设计，[科大讯飞](https://www.nowcoder.com/feed/main/detail/36f79403b25b4ae8afa08de37625bba5)追问如何回归 | 对照[检索测试](../../backend/tests/test_rag_reliability.py)中的空命中、服务不可用、重排失败。另准备带数字版本号的文档，对比召回顺序 | 故障分类正确与真实查询集上的召回率是两项指标，分别验证 |
| [北京新质数数据](https://www.nowcoder.com/feed/main/detail/68f9aca0e9054b44956f26e20d868bce?sourceSSR=%E5%85%B6%E4%BB%96)问多次摘要后如何保留条件 | 对照[上下文压缩](../../backend/tests/test_context_compaction.py)和[记忆作用域](../../backend/tests/test_memory_scopes.py)，切换会话检查新指令、历史事实和任务状态 | 用实际样例检查条件保留和信息串用，不由窗口长度推断任务成功率 |
| [字节全栈实习](https://www.nowcoder.com/feed/main/detail/406c2c0d878f4e2fb354b63d9a701bb8)追问用量和评测 | 用[节点计量](../../backend/run_metrics.py)核对模型请求、已上报用量的请求数、工具耗时和回放次数，搭配[交付验收](../../backend/acceptance.py)判断成功 | 缺价格或用量时保留未知值。估算费用需说明币种和单价来源，单次运行无法估计 P95 |

一篇[自述面试官视角的社招观察](https://www.nowcoder.com/feed/main/detail/54bc9599ebe7475aa03b8f649ceb0f3e)也提出了超时后的重复操作、历史压缩、故障定位和成本问题。[12 月 12 日的多场总结](https://www.nowcoder.com/feed/main/detail/b174205da4a9472bb3592f8c7d1ec506?sourceSSR=subject)可以补充评测与任务状态的思路。两篇都作为背景阅读，不进入下文统计。

### 从面栈索引补查的三道题

三篇原帖在面栈中都有收录。以下练习适合改进后验证边界情况。

1. [11 月 19 日 · 字节三面](https://www.nowcoder.com/discuss/953075892136259584?sourceSSR=post)涉及晚到的旧版本覆盖新版。先提交新分支，再恢复旧分支，分别核对下载内容和当前可见版本。一个任务的重试次数不能代替文档版本号。
2. [11 月 20 日 · 通联数据](https://www.nowcoder.com/feed/main/detail/3c3aa9c2e44f4861a496c04b70cc4c21)追问如何定位到原文证据。用同名文档的两个版本和重复段落做样本，验证引用能否定位到对应版本、父块与原句。若目前只能定位文档或片段，明确记录差距。
3. [12 月 2 日 · 实习转正](https://mianstack.com/interview/mj-nc-2026-2645/)同时涉及混合召回、改写时机和效果下降的归因。固定文档与标注，先判断证据是否进入候选集，再检查排序、上下文与最终回答。给每阶段保留一条失败样例。

## 如何选取及复核

- **逐篇整理**　按日期、公司和“Agent 开发 / AI 应用 / 大模型应用 / RAG / 工具调用 / 面经”等组合检索牛客动态与讨论帖。保留有具体技术追问的候选人复盘及按公司或场次整理的问题清单，包括涉及 Agent 工程的后端、全栈、测开等岗位。按页面创建时间转为北京时间，单列编辑时间。面试日期只在原文给出且时间可以判定时记录，月日按发帖年份理解，矛盾处保留备注。页面后来可能编辑或下架。
- **站内补查**　复查牛客“Agent 面经”话题及按最新排序的[站内检索候选记录](edge_candidates.csv)。列表显示日可能反映后续编辑，仅用于筛查。纳入逐篇摘要前按原帖创建时间和正文复核，未核实的候选不计入逐篇统计。比如 [12 月 10 日小红书 PE 实习](https://www.nowcoder.com/feed/main/detail/e487c15772684c56b2debec8cd2f33c8)同时涉及断点恢复、工具调用准确率和优化前后的对照，适合用来检查简历中的数字是否经得起追问。
- **排除示例**　[11 月 12 日初发、之后编辑的帖子](https://www.nowcoder.com/feed/main/detail/6cc04f7329d94320841b22b3e7951125)、[模拟面试宣传](https://www.nowcoder.com/discuss/958315267099037696?sourceSSR=post&weFlow=true)、[仅有流程时间线的帖子](https://www.nowcoder.com/feed/main/detail/74b5e086e1064f079c1521376e239d69?sourceSSR=post)均未进入逐篇整理。个人经历与题单均无法独立核验，岗位名沿用作者或平台描述。
- **面栈扩展索引**　[采集脚本](index_mianstack.py)读取 AI 应用开发工程师栏目公开的前四页。80 条中剔除 1 条求助帖，第五页起需登录，公开条目的标注日期覆盖 11 月 16 日至 12 月 9 日。按页面可见关联题标题匹配关键词，保存题号和题号集合指纹。部分[面栈详情页](https://mianstack.com/interview/mj-nc-2026-3656/)只公开题目的一部分。未匹配到标签时，无法据此判断整场面试没有考查该主题。
- **抽查局限**　面栈索引也包含[岗位观察](https://www.nowcoder.com/feed/main/detail/a8088d4704bc42c7b735383949961e09)、[秋招合集](https://www.nowcoder.com/feed/main/detail/a229f1c65f154d0cb9d5d9ce06cfdbd1)，以及采集时[原帖正文无法核实](https://www.nowcoder.com/feed/main/detail/186c14e6a41d4ff0aa51c629b9033489)的条目。保留平台索引供追溯，单独统计关键词，避免把 79 条都视为面试实录。
- **去重**　面栈所列原帖均来自牛客。合并时以牛客原帖路径为键，忽略跟踪参数和末尾斜杠。两个渠道的同一原帖在[合并索引](catalog.md)只列一行。另有[11 月 21 日](https://www.nowcoder.com/feed/main/detail/5b615567138b4c6495fb7b5c8060249b)和[11 月 30 日](https://www.nowcoder.com/feed/main/detail/55b818da8aea49879f5d52451b671015)两篇字节面经，队列幂等、缓存断点、对话轮数、检索指标及算法追问顺序高度重合。合并索引保留两个链接并标为同组，逐篇摘要只计前一篇。不同题号集合也可能源自同一内容。
- **剔除重发**　补查时发现两条腾讯算法面经，[12 月 11 日 13 时 04 分](https://www.nowcoder.com/feed/main/detail/da2cfd972143420ab04189e4a0e51159)与[13 时 05 分](https://www.nowcoder.com/feed/main/detail/85e0b157870e4b5bb3fafd5efc422ea6)的问题正文相同。另一例是[11 月 22 日 Agent Harness 二面](https://www.nowcoder.com/feed/main/detail/a21e7f5fd44d4b328ec48f6a613cd397)和[12 月 9 日的题解版](https://www.nowcoder.com/discuss/960160839963545600?sourceSSR=post)，核心题目高度重合。两组均仅收录较早的链接，不重复扣除。未沿用后者给出的公司名。
- **统计范围**　按文章多选标注主题，每个主题每篇最多计一次。来源组由公开账号及重合线索保守归并，用匿名代号表示，组数不能等同于独立候选人数。长文、连发和转载会放大部分题点，两个渠道的计数分别展示。公开搜索有索引延迟，无法保证覆盖全网或据此估计企业出题概率。

仓库只保存链接、元数据、自行归纳的题点及练习建议。验证无需联网，在仓库根目录运行 `python docs/interviews/verify_nowcoder.py`，可重新计算两个来源的覆盖、日期范围、标签与去重结果，并检查 Markdown 是否与快照相符。改动快照后用 `--write` 重建表格及合并索引。`index_mianstack.py` 会联网并覆盖原快照，动态目录顺序会变，复核历史数据时无需运行。

## 逐篇整理的题点分布

<!-- nowcoder:begin -->
逐篇整理 66 篇，面栈收录 79 条，两者共有 26 个原帖链接。只在逐篇整理中出现 40 篇，只在面栈索引中出现 53 条。合并后有 **119 个原帖链接**，将已知的高度重复内容合并后标为 **118 组**。 组数用于去重，不能据此推算独立面试场次。

下表仅统计逐篇整理的 **66 篇**，其中 47 篇有个人经历或场次背景，19 篇以问题整理为主。19 篇明确标注至少一次窗口内的面试日。

按发帖账号保守合并为 36 组，最多的一组占 12 篇。同一作者会连发多轮面经，优先参考跨组出现的题点。

| 题点 | 涉及文章数 | 涉及来源组数 |
|---|---:|---:|
| 规划与协作 | 38 | 20 |
| 评测与回归 | 31 | 18 |
| 失败与恢复 | 27 | 20 |
| 后端与交付 | 27 | 22 |
| 记忆与上下文 | 25 | 15 |
| 工具与协议 | 25 | 17 |
| 检索与证据 | 24 | 15 |
| 性能与成本 | 18 | 12 |
| 隔离与权限 | 12 | 10 |

## 按首次发布时间倒序排列

日期均为 2026 年，精确到分钟的发布时间、另行编辑时间、面试日期与标签见 JSON。面试日为空表示正文未注明可靠日期。项目练习是针对本仓库提出的建议。

| 发布 | 面试日 | 原文 · 分类 | 追问摘要 | 项目练习 |
|---|---|---|---|---|
| 12-12 | 12-01、12-03 | [蔚森智能｜AI 应用两轮](https://www.nowcoder.com/feed/main/detail/9885ed76dc5f46b0aee12f98cb2ea8aa?sourceSSR=post) · 复盘 | 如何证明接过真实数据，任务循环得不到结果时怎么停，错误结果能否交付？ | 模拟反复调用和违反约束的结果，检查停止原因、失败状态及产物是否可见。 |
| 12-11 | — | [人马文化｜AI 开发转正实习一面](https://www.nowcoder.com/feed/main/detail/bf0ffd919e684f93aa736dc7bc7d6e31) · 复盘 | 怎样保证 Agent 输出符合 JSON 结构，如何排查已上线服务的问题？ 原文 12-10 也可能指沟通日期。 | 让执行器分别返回非 JSON、漏字段和错类型，说明哪一层校验及如何定位。 |
| 12-11 | 12-09 | [北京新质数数据｜FDE 实习](https://www.nowcoder.com/feed/main/detail/68f9aca0e9054b44956f26e20d868bce?sourceSSR=%E5%85%B6%E4%BB%96) · 复盘 | 节点之间传输的 JSON 无效时如何处理，多次摘要丢信息怎么办，怎样介绍 RAG 实现？ | 准备一次格式不合法的模型输出和一次多轮压缩后保留关键条件的回归。 |
| 12-11 | — | [腾讯｜算法岗一二面及 HR 面](https://www.nowcoder.com/feed/main/detail/da2cfd972143420ab04189e4a0e51159) · 题单 | 允许 Agent 改哪些配置，提案无效如何回滚，消融实验怎样控制样本组成？ 同日另一账号发布相同题单，仅计较早一篇。 | 固定任务分层和模型配置，只改变一项策略，保留基线与可恢复版本。 |
| 12-11 | 12-07 | [回响科技｜后端一面](https://www.nowcoder.com/discuss/960851626812600320) · 复盘 | AI 编码前如何约束行为，团队规范 Skill 和事后审查各承担哪些职责？ | 展示一项技能说明和一处服务端准入检查，尝试跳过提示后检查服务端是否仍然拦截。 |
| 12-11 | 12-09 | [埃迪希｜后端二面](https://www.nowcoder.com/discuss/960851051337314304?sourceSSR=post) · 复盘 | 如何用实际运行说明 Agent 框架的优势，横向比较性价比时依据哪些指标？ | 在相同验收条件下比较两种执行策略，报告成功数、每次成功的已知费用与未上报用量的次数。 |
| 12-10 | — | [小红书｜社区互动 PE 全栈实习](https://www.nowcoder.com/feed/main/detail/e487c15772684c56b2debec8cd2f33c8) · 复盘 | 长程任务与多 Agent 有何区别，故障由谁判断，工具调用准确率的基线和优化过程是什么？ | 对同一组任务先跑基线再改工具描述，分别报告选对工具、参数合法及最终交付的比例。 |
| 12-10 | — | [虾皮｜数据基础设施后端](https://www.nowcoder.com/feed/main/detail/9e98c0ee3dfd40a5b6bddd38421d4327) · 复盘 | 不同执行器都有记忆，平台还应存什么，如何按任务隔离，自动评测如何推动修改？ | 用相同输入切换会话和项目，展示记忆命中、错用的反例及回归结果。 |
| 12-10 | — | [未具名公司｜AI 应用一面·工具与纠错](https://www.nowcoder.com/feed/main/detail/8e1b513f99054bebbdcfdb4cefd5991c?sourceSSR=%E5%85%B6%E4%BB%96) · 题单 | 知识库如何更新，模型如何选工具，工具返回后还有哪些失败，何时改用流程编排？ | 对比旧版和新版文档，注入工具成功后写回失败的例子。 |
| 12-10 | — | [眼镜厂｜后端与实时交互](https://www.nowcoder.com/discuss/960515503464652800) · 题单 | Agent 语音和普通事件流怎样选传输协议，双端分连不同实例时如何共享会话和进度？ | 展示 SSE 中断后的状态查询路径，说明单进程锁对多实例同步的限制。 |
| 12-10 | — | [小红书｜跨境电商 AI 全栈](https://www.nowcoder.com/feed/main/detail/0aa496b4322f4cde8eba5a986f9b97c9) · 复盘 | 为什么选择这个 Agent 框架，哪些模块由自己设计，分布式调用怎样避免重复执行？ | 拿一处亲手修复的重放错误，画出框架和项目自有的状态、回执与测试边界。 |
| 12-10 | 12-09 | [B-up｜多模态 Agent 实习一面](https://www.nowcoder.com/feed/main/detail/92181e7f3e35406a90809e52ea8b3004?sourceSSR=post) · 复盘 | 如何阻止依赖未就绪时执行，重试如何避免重复计费，异构资料怎样入库？ | 设计含依赖和失败重试的通用任务，记录实际写入次数与调用成本，区分顺序执行和并行能力。 |
| 12-09 | — | [未具名公司｜AI 应用一面·记忆与检索](https://www.nowcoder.com/feed/main/detail/b9c48e5ae5054493a2cf0dc5bebc65f1?sourceSSR=%E5%85%B6%E4%BB%96) · 题单 | 何时退出循环，怎样检查摘要漏项，怎样区分模型、检索和工具延迟？ | 准备含多个约束的长会话回放，分开报告各阶段耗时和成功率。 |
| 12-08 | 12-08 | [哔哩哔哩｜数据平台部一面](https://www.nowcoder.com/feed/main/detail/74770f9698074de8a4e806910d9ddcc0) · 复盘 | 追加需求并发到达会重复建任务吗，如何阻止过期结果交付，执行环境怎样隔离？ | 并发提交两个版本，延迟旧版本完成，核对可见版本及对应文件，解释工作区和沙箱的差异。 |
| 12-06 | — | [腾讯 TEG｜Agent 开发](https://www.nowcoder.com/feed/main/detail/bd069489487a41e7a43191a0faba6c90?sourceSSR=post) · 题单 | 如何评估评分细则的稳定性，怎样减少投机得分，自建循环与现成框架有何取舍？ | 保留一条格式正确但交付错误的样例，比较模型判分与服务端断言。 |
| 12-06 | 12-01、12-02 | [快手｜测试开发一二面](https://www.nowcoder.com/feed/main/detail/b6173ec419ba488aaeee2875ac5d1cd1?sourceSSR=enterprise) · 复盘 | 如何定义恢复结束，标识和内容指纹如何配合，验收器能否发现漏项及无依据内容？ | 在重试、超时、漏字段和缺证据四种输入上检查行为与验收，展示原始分母。 |
| 12-05 | — | [蚂蚁｜Agent 一面·上下文与工具](https://www.nowcoder.com/feed/main/detail/f8e19f0ec3aa4143a6bcf2ced44a3ae2?sourceSSR=post) · 题单 | 模型输出夹杂说明怎么办，工具描述和参数结构如何影响选择，何时查记忆或知识库？ | 注入格式错误与超长输入，同时验证工具选择、结构校验和上下文截断。 |
| 12-04 | — | [未具名公司｜AI Agent 后端开发实习](https://www.nowcoder.com/feed/main/detail/2e3b4cdae3f744bd8d8f789968a4a889?sourceSSR=post) · 题单 | MCP 如何加载，如何避免相似技能冲突，并发写文件和不可信内容有什么风险？ | 对两个近似技能检查选择结果，再核对可用工具范围及并发写的最终文件。 |
| 12-04 | 12-04、12-08 | [万兴科技｜AI 应用实习一二面](https://www.nowcoder.com/feed/main/detail/8740a3d8bf8644b7991b87dd7035e23f?sourceSSR=post) · 复盘 | 三级记忆值得付出缓存成本吗，检索怎样优化，错误重试如何追踪？ 编辑后补充二面。 | 对同一长任务记录上下文长度、检索命中和重试次数，说明每次保留信息的理由。 |
| 12-04 | — | [小红书｜Agent 二面](https://www.nowcoder.com/feed/main/detail/37a6706cba234b39a5725d5f7a1cc61b) · 题单 | 多条记忆冲突时如何筛选，何时写入，生成后的文件信息如何保留在对话中？ | 对照旧记忆、新请求与已提交文件的实际版本。 |
| 12-03 | — | [FunPlus｜AI Agent 开发一面](https://www.nowcoder.com/discuss/958040388311224320) · 题单 | 召回不准怎么排查，如何校验外部工具参数、流程选择和最终产物？ | 分开验证检索、工具参数与发布文件，说明执行权限由哪一层控制。 |
| 12-02 | 12-02 | [北京晒响科技｜开发实习](https://www.nowcoder.com/feed/main/detail/2e561c5ee2a84f9388875eee8aa4dc6f) · 复盘 | 如何说明主 Agent 和多个子 Agent 的组织方式、会话归属与上下文传递？ | 用实际工具清单和一次委派解释子 Agent 看见哪些信息，不夸大并行协作规模。 |
| 12-02 | 12-02 | [字节｜AI 应用开发一面](https://www.nowcoder.com/feed/main/detail/69d8aa465048412e9d16d2765aecbcba) · 复盘 | 实际写过哪些技能，如何说明 token 开销并验证代码交付符合要求？ | 并列展示技能目录字符数和模型实际 token 记录，不将两者等同。 |
| 12-01 | — | [南威软件、兜乐科技｜实习复盘](https://www.nowcoder.com/feed/main/detail/d91f417fcc5d4e73973cccf0be1af11c?sourceSSR=post) · 复盘 | 怎样检验辅助生成代码的质量，怎样说明内容生成 Agent 真实落地程度？ 同一篇中复盘两家公司，按一篇计。 | 把可运行的测试、明确的失败样本与未验证场景分开。 |
| 12-01 | — | [腾讯 WXG｜Agent 开发一面](https://www.nowcoder.com/feed/main/detail/41d30b472f9047d19092caafc3016e3c?sourceSSR=enterprise) · 复盘 | 能否当场运行项目并说明部署、模块取舍和消息重复处理边界？ | 准备可一键复跑的本地演示，区分本地回执复用和下游写入保证。 |
| 12-01 | — | [度小满｜Agent 应用研发一二三面](https://www.nowcoder.com/discuss/957293317790629888?sourceSSR=post) · 复盘 | Agent 循环有哪些阶段，自动提交会怎样重复，SSE 如何工作？ | 在工具成功后注入超时，并插入一次读取，比较两种路径的写入计数。 |
| 11-30 | 11-23 | [字节抖音｜Agent 实习](https://www.nowcoder.com/feed/main/detail/b35b738e72b544afa0ab6053aeac4a70) · 复盘 | 软约束和硬约束怎样落地，如何区分模型与工具报错，为什么按需加载技能参考资料？ | 固定工具返回值，分别演示模型异常、参数错误和成功回执，核对技能加载前后的上下文。 |
| 11-30 | 11-30 | [北京英华汇科技｜全栈实习](https://www.nowcoder.com/feed/main/detail/1689a6a984524e7b9ed72ba167345e62?sourceSSR=post) · 复盘 | 什么情况应暂停交由人处理，多人并发接管如何分配，混合检索怎样融合？ | 演示流程转入人工确认，区分已有暂停机制与多人任务派发，再给出两路召回结果。 |
| 11-29 | — | [盒子科技｜AI 应用开发](https://www.nowcoder.com/discuss/956574481277779968?sourceSSR=dynamic) · 题单 | MCP 与 Function Calling 如何分工，怎么选择向量模型和处理下游并发限制？ | 画一条从发现、绑定、校验到执行的工具调用链，单列查询嵌入与检索耗时。 |
| 11-29 | — | [腾讯｜大模型算法一二面](https://www.nowcoder.com/feed/main/detail/c46b16d3177a446fa0b04e19dfc2eb6c) · 题单 | 规划、反思和直接行动的取舍是什么，压缩丢信息怎么办，嵌入与重排各解决什么？ | 分开跑直接执行、工作流和检索消融，保留失败样本。 |
| 11-28 | — | [网易｜全栈开发一面](https://www.nowcoder.com/discuss/956305816615690240) · 题单 | 流式生成为何选 SSE，功能权限和数据范围如何分别校验？ | 演示客户端断开、重新加载和会话资源范围，标明单机权限边界。 |
| 11-27 | — | [字节｜Agent 一面](https://www.nowcoder.com/feed/main/detail/15088f2c0fd545b9bc37bd9becf58c90?sourceSSR=users) · 题单 | 长工具任务如何返回进度，历史记忆与当前指令冲突怎么处理，何时用父子块？ | 准备记忆冲突样例、父子块证据链和一次真实工具轨迹。 |
| 11-26 | — | [字节飞书｜一面](https://www.nowcoder.com/feed/main/detail/aa8cc4a7185b48d49ba092932aaa782a?sourceSSR=post) · 复盘 | 会话、任务和工具调用如何关联，请求变多怎样定位瓶颈，怎样避免把中间状态当答案？ | 用一次运行串起事件标识、工具耗时和最终消息，模拟中途断开并重新加载。 |
| 11-26 | — | [字节｜Agent 开发一面](https://www.nowcoder.com/feed/main/detail/969f6111a30e477ca30e1823b1a399e7?sourceSSR=post) · 题单 | 任务在哪个阶段还能取消，如何证明耗时优化有效，怎样公平比较两种执行策略？ | 分别在模型响应前、工具执行后触发停止，检查回执和状态，再报告同一任务集的成功数和耗时。 |
| 11-26 | — | [面壁智能｜模型评测实习二面](https://www.nowcoder.com/feed/main/detail/1cee5bf1915d42f091054916b4022650) · 复盘 | 怎样验证输出信息是否正确，重组 Agent 架构后是否与其他系统对照？ | 对同一输入采用相同验收规则，保留失败样本并标注框架和模型配置。 |
| 11-26 | — | [评测服务公司｜测试岗](https://www.nowcoder.com/discuss/955424955120812032?sourceSSR=home) · 复盘 | 怎样选评测维度、验证工具调用、隔离执行环境并组织供判断器使用的证据？ | 用只读测试输入和结构化结果展示哪些字段可判分、哪些需要人工确认。 |
| 11-25 | — | [阿里｜AI 应用二面](https://www.nowcoder.com/feed/main/detail/531e51eb636e43c68aa4aa1c59b36265?sourceSSR=users) · 题单 | 多 Agent 如何通信，动态流程如何替换固定流程，长期记忆如何抽取及淘汰？ | 用同一任务解释直答、委派、工作流的选择，并追踪记忆来源。 |
| 11-24 | — | [多益｜AI 应用开发一面](https://www.nowcoder.com/discuss/954797826817458176?sourceSSR=post) · 复盘 | 如何拆任务、隔离子任务上下文并处理失败，CLI 与 MCP 有何区别？ | 让单个工具失败后恢复，核查已完成的准备步骤是否重跑。 |
| 11-22 | — | [小红书｜社区工程 Agent 一面](https://www.nowcoder.com/feed/main/detail/ffa23b02ce2048c4a8db2cb2e3fd28ce?sourceSSR=subject) · 复盘 | 规则与模型结果冲突如何处理，评测集规模如何确定，如何理解尾延迟？ | 同时看独立判分、样本数量、分组通过率和 P95。 |
| 11-22 | — | [TikTok TNS｜大模型算法实习](https://www.nowcoder.com/feed/main/detail/5cb6d44dc1f643779d651ffe614f2d16?sourceSSR=post) · 题单 | 标注 Agent 如何优化提示，样本和评测真值从哪里得到，如何定义难样本？ | 给评测集补充来源、人工核对方法和困难样本分层，留出独立检查集。 |
| 11-22 | — | [未具名公司｜Agent Harness 算法二面](https://www.nowcoder.com/feed/main/detail/a21e7f5fd44d4b328ec48f6a613cd397) · 题单 | 重复调用何时应停，用户驳回如何续跑，检查点存什么，任务成功率和成本如何埋点？ 后续题库整理版标为 DeepSeek，原帖未明示公司。 | 对同一任务注入循环、拒绝、重启三种状态，核对轨迹、检查点和最终判分。 |
| 11-21 | — | [蚂蚁｜Agent 应用一面](https://www.nowcoder.com/feed/main/detail/94b9da3ece204c8396942853fd5b9a33?sourceSSR=users) · 复盘 | 怎样取舍固定节点与模型决策，如何发现选错工具、参数填错或漏调？ | 对同一输入比较可用工具集、实际轨迹、必需动作覆盖和总耗时。 |
| 11-21 | — | [华为｜AI 应用三面](https://www.nowcoder.com/feed/main/detail/6003e1c10fc14b82a8c4a759983784d2) · 复盘 | 结构化结果如何由代码和模型分工产生，单次处理多少上下文，个人负责哪部分？ | 把模型生成、工具读取、结果校验及上下文长度分别展示。 |
| 11-21 | 11-20 | [华为｜AI 应用多轮](https://www.nowcoder.com/feed/main/detail/a7dc754c8dda42c6baba7b9d30b4c38c) · 复盘 | LangChain 与 LangGraph 如何分工，记忆如何组织，RAG 如何减少无证据回答？ 日期来自标题，未对每轮分别标注。 | 结合一条有引用的答复和一次无命中的反例解释选择。 |
| 11-21 | — | [字节｜大模型三面](https://www.nowcoder.com/feed/main/detail/5b615567138b4c6495fb7b5c8060249b) · 题单 | 为何选多 Agent，任务队列如何去重，窗口阈值由何而来，怎样结合 MRR 和轨迹定位错误？ 与 11-30 的字节开发岗题单高度重合，保留较早记录。 | 展示同一逻辑写入在重试顺序变化下的结果，以及按首个有效证据排名算分。 |
| 11-21 | — | [华为｜AI 应用二面](https://www.nowcoder.com/feed/main/detail/7b44dd2283784075b0c060119de05805?sourceSSR=post) · 复盘 | 多 Agent 之间怎样协调，单步约束如何减少幻觉，如何比较优化前后的错误率？ | 选一个错误案例固定模型输出，比较有无执行前检查时能否进入下一步。 |
| 11-20 | 11-19 | [通联数据｜项目面](https://www.nowcoder.com/feed/main/detail/3c3aa9c2e44f4861a496c04b70cc4c21?sourceSSR=post) · 复盘 | 为什么使用重排，引用能否定位到句子，具体任务用哪种框架实现？ | 构造同文档多段相近内容，验证返回的是支持结论的段落及正确版本。 |
| 11-20 | 11-16 | [科大讯飞｜平台项目二面](https://www.nowcoder.com/feed/main/detail/0d53d7c1b74744ce9446d91a1fe6ddcf?sourceSSR=subject) · 复盘 | 为什么选 RAG，工作流如何编排，记忆存哪里，循环出错如何纠正？ | 说明工作流检查点、会话历史和长期记忆的生命周期差异。 |
| 11-20 | — | [华为｜AI 应用一面](https://www.nowcoder.com/feed/main/detail/dc5adbfe1fda4a53a6229acba2fe113e?sourceSSR=dynamic) · 复盘 | Agent 如何获取实时信息，怎样降低回答中的无根据断言，流程能否固化？ | 演示资料过期、证据为空或服务不可用时的不同处理。 |
| 11-19 | 11-19 | [字节｜AI 全栈实习一面](https://www.nowcoder.com/feed/main/detail/406c2c0d878f4e2fb354b63d9a701bb8) · 复盘 | 如何说明 Agent 的实际用量与评测，为什么不将原始长输入直接交给模型？ | 按模型和阶段显示 token 用量，把未知费用与零费用分开。 |
| 11-19 | 11-17 | [BOSS 直聘｜数据开发二面](https://www.nowcoder.com/feed/main/detail/5d94ac1ad32c41e3842dae77cd1e4b54?sourceSSR=%E5%85%B6%E4%BB%96) · 复盘 | 如何证明自动化监控有效，如何为文档检索的权限范围设计覆盖充分的测试？ | 按用户、项目、会话组合做可见和不可见的反向测试，标明共享知识库限制。 |
| 11-19 | 11-16 | [BOSS 直聘｜数据开发一面](https://www.nowcoder.com/feed/main/detail/96b5c8bd74e842309e991654c9a9b2de) · 复盘 | 知识库召回如何验证，如何解释定制现有框架的取舍？ | 跟踪问题、召回的原文、工具选择和最后产物，区分召回与执行错误。 |
| 11-19 | 11-16 | [科大讯飞｜工具可靠性二面](https://www.nowcoder.com/feed/main/detail/f42d0f8b3a264cb98bd07e55dc1a9e78?sourceSSR=dynamic) · 复盘 | 有副作用的工具执行中如何取消，确认后的参数如何锁定，如何解释 SSE 断线和 P95 变慢？ | 重放超时写入，对比操作标识、回执、执行版本和延迟分布。 |
| 11-19 | 11-12 | [科大讯飞｜一面](https://www.nowcoder.com/feed/main/detail/36f79403b25b4ae8afa08de37625bba5) · 复盘 | 混合召回的理由是什么，如何分开持久状态与本轮上下文，如何回放历史任务验证工具描述变化？ 面试在窗口前，仅按发帖日收录。 | 固定测试样本并对比检索结果、调用轨迹与外部判分。 |
| 11-18 | — | [快手｜Java 开发实习一二面](https://www.nowcoder.com/feed/main/detail/9c0692fce96346bba6cd745917f0943c?sourceSSR=post) · 复盘 | 现场实现 Agent 工具调用模块，如何独立验收 AI 写的代码和测试？ | 从需求定义正反例，故意移除参数检查，确认独立测试能稳定发现该问题。 |
| 11-17 | — | [绿盟｜AI 研发一二面](https://www.nowcoder.com/feed/main/detail/02005c06ed934bd293e40eda31517b4b) · 复盘 | 传统 RAG 哪里容易失效，如何改进，流式回答为什么采用 SSE？ | 同时展示检索空命中和服务故障，说明前端如何区分。 |
| 11-17 | — | [半导体公司｜Agent 记忆面试](https://www.nowcoder.com/discuss/952128712667901952?sourceSSR=dynamic&weFlow=true) · 复盘 | 压缩何时触发，用户偏好如何抽取和更新，如何说明存储与检索选型的依据？ | 用同一用户的两次冲突偏好说明更新策略，回放摘要、原始记录和召回结果。 |
| 11-16 | — | [滴滴｜AI 应用与 Java 后端二面](https://www.nowcoder.com/feed/main/detail/68dd246542734742bceccc8f771dba3f) · 复盘 | 模型变强后还有哪些规则不能省，运行耗时如何拆分，怎样把关 AI 生成的改动？ | 分开统计规划、执行、验收时长，展示原有条件在重做后仍然有效。 |
| 11-16 | — | [滴滴｜AI 应用与 Java 后端一面](https://www.nowcoder.com/feed/main/detail/2201dc2f401148b8b314002fc9184f0e?sourceSSR=dynamic) · 复盘 | 输入如何统一，不同来源的规则怎样制定和验证，哪些环节需要 Agent？ | 用表格列缺失或文件为空的样本解释独立验收的价值。 |
| 11-16 | — | [科大讯飞｜后端与 Agent 二面](https://www.nowcoder.com/feed/main/detail/745d905b852a4e6a9a236e533fa62995?sourceSSR=dynamic) · 复盘 | 多智能体怎样分工，如何处置缺失输入，更强模型还需要哪些外部机制？ | 展示同一输入的完整路径，说明哪些约束必须由运行时代码执行。 |
| 11-15 | — | [科大讯飞｜后端与 Agent 一面](https://www.nowcoder.com/feed/main/detail/e5abd2dc95934bf58177525b5736f290) · 复盘 | 预算受限时如何规划，重启恢复时怎样避免重复操作，如何判断拆分多个 Agent 的收益？ 编辑后正文给出的面试时间晚于初发，不推断面试日期。 | 比较同一任务开关工作流时的通过率、工具调用次数及重复写入计数。 |
| 11-15 | 11-12 | [无量星图｜AI 应用工程师一面](https://www.nowcoder.com/feed/main/detail/89adf7e2f94145b1ac718cb00e8e1121) · 复盘 | 有限上下文里如何兼顾短期和长期记忆，记忆串用户怎么办，如何调工具继续对话？ 面试在窗口前，仅按发帖日收录。 | 让两个用户输入冲突的偏好，检查检索范围、工具结果及最终回答。 |
| 11-14 | — | [字节｜后端与 Agent 三面](https://www.nowcoder.com/feed/main/detail/2f9a0b6dc0d34384b6c7f1719b6ed462) · 复盘 | 如何把效果指标追溯到实际业务，CLI 配合技能与结构化能力各适合什么任务？ | 给出基线、两次运行差异和一条无法自动验收的反例。 |
| 11-14 | — | [乐其｜Agent 开发一面](https://www.nowcoder.com/feed/main/detail/d4d71b2d04844652b1ed6bf27d8d5060?sourceSSR=post) · 题单 | 智能体项目基于什么开源实现，亲自做过哪些修改，具体解决什么问题？ | 用一组相同输入演示修改前后的差别，在代码中标出框架默认行为与自有逻辑。 |
| 11-14 | — | [字节｜后端与 Agent 二面](https://www.nowcoder.com/feed/main/detail/41d9a80535a0460bb8967a4ff0d1384b?sourceSSR=subject) · 复盘 | 参数约束与执行后的规则断言如何配合，任务如何异步持久化和避免重复领取？ 编辑后正文给出的面试时间晚于初发，不推断面试日期。 | 展示执行前校验、执行后独立验收和重试的状态变化。 |
| 11-14 | — | [字节｜后端与 Agent 一面](https://www.nowcoder.com/feed/main/detail/a3a5ae8345fc402c98cb8bf125e0b499?sourceSSR=subject) · 复盘 | 更大的上下文是否总是有利，消息确认时机与可靠性怎样权衡？ 编辑后正文给出的面试时间晚于初发，不推断面试日期。 | 对照上下文压缩前后的保留字段，并区分任务已受理、已执行、已发布。 |
<!-- nowcoder:end -->
