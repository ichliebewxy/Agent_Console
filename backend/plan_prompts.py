"""Render planning, reflection and per-step instructions from the same task history."""

from acceptance import check_instructions
from plan_steps import Plan, PlanStep

PLAN_PROMPT = """你是任务规划器。把用户任务拆解为按顺序执行的子任务，让后续执行者能一步步完成。

要求：
1. 使用与用户任务相同的语言（中文任务则输出中文）。
2. 子任务要具体、可执行、边界清晰、彼此不重叠，且完整覆盖用户需求。
3. 每个子任务尽量小；最多 {max_steps} 个，能少则少。
4. 只输出一个 JSON 对象，不要输出任何其它文字或 Markdown 代码块。

JSON 格式：
{{"objective": "一句话总体目标", "steps": [{{"title": "子任务标题", "detail": "本子任务要做什么，以及完成/验收标准"}}]}}

对话上下文（本轮之前与用户已经确定的信息，规划时必须沿用，不要当成待确认项重复询问）：
{history}

用户任务：
{task}
"""


REFLECT_PROMPT = """你是任务执行的反省器。根据总体目标、当前计划、以及刚刚完成的子任务的实际结果，判断下面应该做什么，并在必要时调整后续计划。

只输出一个 JSON 对象，不要输出其它文字。

字段说明：
- decision: "continue"（还有子任务要做，继续）| "complete"（目标已达成，可结束）| "stop"（遇到无法解决的阻塞/失败，应停止）。
- adjustments: 需要对"尚未执行"的子任务做的调整，没有则填 []。每个元素为 {{"action": "add"|"modify"|"remove", "target_index": 目标子任务的1开始序号（modify/remove 需要；add 可省略）, "title": "标题", "detail": "说明"}}。
- reason: 一句话说明判断依据（可引用刚刚的结果或发现的问题）。

规则：
- 不要修改已经完成的子任务。
- 仅当新证据表明原计划需要增删改时，才在 adjustments 给出调整。
- 若刚完成的子任务暴露出新的必要步骤，用 add 追加。
- 若某个未执行子任务已不再必要，用 remove 删除；需要改写时用 modify。

总体目标：
{objective}

当前计划（含状态）：
{plan}

刚刚完成的子任务结果：
{last_result}
"""


def format_history(history) -> str:
    """把序列化的会话历史转成给规划器看的一小段纯文本上下文。"""
    if not history:
        return "（无）"
    lines = []
    for item in history:
        if not isinstance(item, dict):
            continue
        role = str(item.get("type") or "ai")
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        if role == "human":
            lines.append("用户：" + content)
        elif role == "system":
            lines.append("系统：" + content)
        else:
            lines.append("AI：" + content)
    return "\n".join(lines) if lines else "（无）"


def prior_results_text(plan: Plan, limit: int = 1200) -> str:
    parts = []
    for s in plan.steps:
        if s.status == "done" and s.result:
            parts.append(
                "【" + s.title + "】" + "\n" + (s.result or "").strip()[:limit]
            )
    return "\n\n".join(parts) if parts else "（暂无已完成步骤）"


def build_step_instruction(plan: Plan, step: PlanStep, index: int, total: int) -> str:
    return f"""【总体目标】
{plan.objective}

【当前子任务】(第 {index}/{total} 步)
标题：{step.title}
要求：{step.detail or "（无额外说明）"}{check_instructions(step.acceptance_checks)}

【已完成步骤的结果】(仅供参考，不要重复执行)
{prior_results_text(plan)}

请只完成“当前子任务”，完成后用简洁的文字报告：做了什么、结果如何、是否遇到阻碍。需要调用工具/检索时，按系统提示正常使用。"""
