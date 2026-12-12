"""Validate the two 30-day snapshots and regenerate their Markdown indexes offline."""

import argparse
import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
FIRST, LAST = date(2026, 11, 13), date(2026, 12, 12)
START = "<!-- nowcoder:begin -->"
END = "<!-- nowcoder:end -->"
TAGS = {
    "工具与协议",
    "检索与证据",
    "规划与协作",
    "评测与回归",
    "记忆与上下文",
    "失败与恢复",
    "性能与成本",
    "隔离与权限",
    "后端与交付",
}
RELATED = {
    "/feed/main/detail/55b818da8aea49879f5d52451b671015": "/feed/main/detail/5b615567138b4c6495fb7b5c8060249b",
}
# Identical question lists were omitted from the handwritten index before merging.
REPOSTS = {
    "/feed/main/detail/85e0b157870e4b5bb3fafd5efc422ea6": "/feed/main/detail/da2cfd972143420ab04189e4a0e51159",
    "/discuss/960160839963545600": "/feed/main/detail/a21e7f5fd44d4b328ec48f6a613cd397",
}


def key(link):
    url = urlsplit(link)
    path = url.path.rstrip("/")
    if (
        url.scheme != "https"
        or url.hostname != "www.nowcoder.com"
        or not path.startswith(("/feed/main/detail/", "/discuss/"))
    ):
        raise ValueError(f"Unexpected Nowcoder post URL {link}")
    return path


def validate(rows):
    paths = set()
    questions = set()
    for i, row in enumerate(rows, 1):
        path = key(row["url"])
        if path in paths:
            raise ValueError(f"row {i}: duplicate or malformed URL")
        paths.add(path)
        created = datetime.fromisoformat(row["published_at"])
        if (
            not FIRST <= created.date() <= LAST
            or created.date().isoformat() != row["date"]
        ):
            raise ValueError(f"row {i}: publication date outside the snapshot")
        if row["edited_at"] and datetime.fromisoformat(row["edited_at"]) < created:
            raise ValueError(f"row {i}: edit before creation")
        if any(date.fromisoformat(d) > LAST for d in row["interview_dates"]):
            raise ValueError(f"row {i}: future interview")
        if row["source_type"] not in {"复盘", "题单"} or not row["author_group"]:
            raise ValueError(f"row {i}: missing source type or group")
        tags = row["tags"]
        if not tags or len(tags) != len(set(tags)) or set(tags) - TAGS:
            raise ValueError(f"row {i}: missing, unknown or repeated tags")
        if not row["focus"] or not row["demo"] or row["focus"] in questions:
            raise ValueError(f"row {i}: missing or repeated notes")
        questions.add(row["focus"])
    for later, earlier in (RELATED | REPOSTS).items():
        if later in paths or earlier not in paths:
            raise ValueError(
                f"Expected only the first copy in the manual index: {earlier}"
            )
    if not rows or rows != sorted(
        rows, key=lambda row: row["published_at"], reverse=True
    ):
        raise ValueError("Expected nonempty Nowcoder snapshot in descending date order")


def catalog(rows, stack):
    validate(rows)
    manual = {key(row["url"]): row for row in rows}
    indexed = {key(row["original"]): row for row in stack}
    if (
        not stack
        or len(indexed) != len(stack)
        or len({row["source"] for row in stack}) != len(stack)
    ):
        raise ValueError("Empty or repeated link in Mianstack snapshot")
    for path, row in indexed.items():
        if (
            not FIRST <= date.fromisoformat(row["date"]) <= LAST
            or not row["source"].startswith("https://mianstack.com/interview/")
            or row["basis"] != "关联题"
            or row["count"] < 1
            or set(row["tags"]) - TAGS
        ):
            raise ValueError(f"Check Mianstack metadata for {path}")
        hits = set()
        for ids in row["tags"].values():
            if not ids or len(set(ids)) != len(ids):
                raise ValueError(f"Empty or duplicate topic hit for {path}")
            hits.update(ids)
        if len(hits) > row["count"]:
            raise ValueError(f"More linked questions tagged than listed for {path}")
        if path in manual and manual[path]["date"] != row["date"]:
            raise ValueError(f"Publication dates disagree for {path}")
    dates = {p: r["date"] for p, r in (indexed | manual).items()}
    if not (RELATED.keys() | set(RELATED.values())) <= dates.keys():
        raise ValueError("A linked repost or its source is missing")
    paths = sorted(dates, key=lambda p: (dates[p], p), reverse=True)
    groups = {}
    for p in paths:
        groups.setdefault(RELATED.get(p, p), len(groups) + 1)
    overlap = len(manual.keys() & indexed.keys())
    summary = (
        f"逐篇整理 {len(rows)} 篇，面栈收录 {len(stack)} 条，"
        f"两者共有 {overlap} 个原帖链接。只在逐篇整理中出现 {len(rows) - overlap} 篇，"
        f"只在面栈索引中出现 {len(stack) - overlap} 条。"
        f"合并后有 **{len(paths)} 个原帖链接**，"
        f"将已知的高度重复内容合并后标为 **{len(groups)} 组**。"
    )
    lines = [
        "# 原帖与面栈关联题对照",
        "",
        "[返回调研说明、逐篇摘要及练习](README.md)",
        "",
        summary,
        "",
        (
            "同一组号标记内容高度相似的原帖。发布日期相同、公司相同、同一作者发帖或提到相同技术点均不足以合并。"
            "一个链接可能包含多家公司或多轮，多个链接也可能指向同一经历。组数仅用于排查重复。"
        ),
        "",
        "## 面栈关联题的关键词统计",
        "",
        (
            f"面栈页面可见的关联题按篇内题号去重后，合计 {sum(r['count'] for r in stack)} 次关联。"
            "同一题可以出现在不同帖子里，也可能匹配多个主题。下表按命中至少一题的面栈条目计数，"
            "保留重发在该平台各自的关联关系。关键词可能漏判或误判，包括仅在题中偶然提及的概念。"
        ),
        "",
        "| 主题 | 命中条目数 |",
        "|---|---:|",
    ]
    counts = Counter(t for r in stack for t in r["tags"])
    lines.extend(f"| {tag} | {count} |" for tag, count in counts.most_common())
    lines.extend(
        [
            "",
            "## 按发布日期查找原帖",
            "",
            (
                "有逐篇摘要时采用原帖创建日期和整理后的短标题，其余采用面栈页面的日期和职位标签。"
                "点击短标题可查看牛客原帖，点击关联题数可查看面栈详情。横线表示该索引中没有对应记录。"
            ),
            "",
            "| 组号 | 发布 | 牛客原帖 | 逐篇摘要分类 | 面栈关联题 |",
            "|---:|---|---|---|---|",
        ]
    )
    for p in paths:
        item, entry = manual.get(p), indexed.get(p)
        label = item["label"] if item else f"{entry['company']}｜{entry['role']}"
        link = item["url"] if item else entry["original"]
        kind = item["source_type"] if item else "—"
        related = f"[{entry['count']} 题]({entry['source']})" if entry else "—"
        group = groups[RELATED.get(p, p)]
        mark = "（近似重发）" if p in RELATED else ""
        lines.append(
            f"| {group:02d} | {dates[p][5:]} | [{label}]({link}){mark} | {kind} | {related} |"
        )
    return "\n".join(lines) + "\n", summary


def render(rows, summary):
    counts = Counter(tag for row in rows for tag in row["tags"])
    kinds = Counter(row["source_type"] for row in rows)
    groups = Counter(row["author_group"] for row in rows)
    with_interview = sum(
        any(FIRST <= date.fromisoformat(d) <= LAST for d in row["interview_dates"])
        for row in rows
    )
    lines = [
        START,
        summary + " 组数用于去重，不能据此推算独立面试场次。",
        "",
        (
            f"下表仅统计逐篇整理的 **{len(rows)} 篇**，其中 {kinds['复盘']} 篇有个人经历或场次背景，"
            f"{kinds['题单']} 篇以问题整理为主。{with_interview} 篇明确标注至少一次窗口内的面试日。"
        ),
        "",
        (
            f"按发帖账号保守合并为 {len(groups)} 组，最多的一组占 {max(groups.values())} 篇。"
            "同一作者会连发多轮面经，优先参考跨组出现的题点。"
        ),
        "",
        "| 题点 | 涉及文章数 | 涉及来源组数 |",
        "|---|---:|---:|",
    ]
    for tag, count in counts.most_common():
        authors = {row["author_group"] for row in rows if tag in row["tags"]}
        lines.append(f"| {tag} | {count} | {len(authors)} |")
    lines.extend(
        [
            "",
            "## 按首次发布时间倒序排列",
            "",
            (
                "日期均为 2026 年，精确到分钟的发布时间、另行编辑时间、面试日期与标签见 JSON。"
                "面试日为空表示正文未注明可靠日期。项目练习是针对本仓库提出的建议。"
            ),
            "",
            "| 发布 | 面试日 | 原文 · 分类 | 追问摘要 | 项目练习 |",
            "|---|---|---|---|---|",
        ]
    )
    for row in rows:
        held = "、".join(d[5:] for d in row["interview_dates"]) or "—"
        note = f" {row['notes']}" if row["notes"] else ""
        lines.append(
            f"| {row['date'][5:]} | {held} | [{row['label']}]({row['url']}) · "
            f"{row['source_type']} | {row['focus']}{note} | {row['demo']} |"
        )
    return "\n".join([*lines, END])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Refresh tables only.")
    args = parser.parse_args()
    rows = json.loads((HERE / "nowcoder.json").read_text(encoding="utf-8"))
    stack = json.loads((HERE / "mianstack.json").read_text(encoding="utf-8"))
    listing, summary = catalog(rows, stack)
    path = HERE / "README.md"
    original = path.read_text(encoding="utf-8")
    if original.count(START) != 1 or original.count(END) != 1:
        raise ValueError("Markdown table markers are missing or duplicated")
    result = original.split(START)[0] + render(rows, summary) + original.split(END)[1]
    for target, content in ((path, result), (HERE / "catalog.md", listing)):
        if args.write:
            target.write_text(content, encoding="utf-8", newline="\n")
        elif not target.exists() or target.read_text(encoding="utf-8") != content:
            raise SystemExit(f"{target.name} is stale. Regenerate with --write.")
    print(summary)


if __name__ == "__main__":
    main()
