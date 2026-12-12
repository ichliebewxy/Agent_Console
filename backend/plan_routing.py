"""Use request phrasing to decide whether planning is useful before calling a model."""

import re

_TASK_WORDS = (
    "帮我",
    "请",
    "编写",
    "写一个",
    "开发",
    "实现",
    "制作",
    "创建",
    "生成",
    "构建",
    "搭建",
    "安装",
    "配置",
    "部署",
    "分析",
    "对比",
    "调研",
    "整理",
    "汇总",
    "总结",
    "提炼",
    "修复",
    "优化",
    "重构",
    "测试",
    "验证",
    "调试",
    "下载",
    "爬取",
    "抓取",
    "采集",
    "转换",
    "导出",
    "导入",
    "翻译",
    "设计",
    "拆分",
    "分步",
    "步骤",
    "依次",
    "逐个",
    "build",
    "create",
    "write",
    "implement",
    "develop",
    "make",
    "install",
    "deploy",
    "analyze",
    "compare",
    "research",
    "summarize",
    "fix",
    "test",
    "download",
    "scrape",
    "crawl",
    "convert",
    "export",
    "design",
)

_CONNECTORS = (
    "然后",
    "接着",
    "之后",
    "最后",
    "再",
    "并且",
    "同时",
    "以及",
    "还有",
    "先",
    "第一步",
    "then",
    "and then",
    "first",
    "finally",
    "also",
    "next",
)

_EXPLICIT_PLAN_MARKERS = ("分步", "一步步", "逐个完成", "step by step", "plan")


def is_multi_step_task(text: str) -> bool:
    """Cheap, deterministic check for whether a turn warrants plan-and-execute."""
    t = (text or "").strip()
    if not t:
        return False
    # Explicit "do it step by step" requests always override the length gate.
    if any(m in t for m in _EXPLICIT_PLAN_MARKERS):
        return True
    if len(t) < 20:
        return False

    separators = "。！？!?;；\n\r"
    sentences = [
        s for s in re.split("[" + re.escape(separators) + "]+", t) if s.strip()
    ]
    sentence_count = len(sentences) or 1

    kw_count = sum(1 for w in _TASK_WORDS if w in t)
    connector_count = sum(1 for c in _CONNECTORS if c in t)
    is_question = t.rstrip().endswith(("？", "?", "吗", "呢"))

    if is_question and sentence_count <= 1 and kw_count <= 1:
        return False
    if kw_count >= 3:
        return True
    if connector_count >= 2 and kw_count >= 1:
        return True
    return sentence_count >= 2 and kw_count >= 1 and len(t) >= 50
