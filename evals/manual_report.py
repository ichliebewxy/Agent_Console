"""Render the public question-by-question comparison from two saved local runs."""

import argparse

if __package__:
    from . import manual_scoring as scoring
else:
    import manual_scoring as scoring

LABELS = {"dense": "纯向量", "hybrid": "混合", "merged": "混合加父块"}


def link(name, phrase, sources):
    number = sources[name][: sources[name].index(phrase)].count("\n") + 1
    text = phrase.replace("|", "&#124;")
    return f"[{name} L{number}]({name}#L{number}) {text}"


def repeats(rankings, mode):
    """Count queries where the same source offset occurs twice in the Top5."""
    return [
        key
        for key, row in rankings.items()
        if len({tuple(span[:3]) for span in row[mode]}) != len(row[mode])
    ]


def overview(initial, current):
    yield "| 方法 | 至少一段 | 全部证据 | 双证据题找齐 | 无答案题返回候选 | 平均字符数 |"
    yield "|---|---:|---:|---:|---:|---:|"
    for mode, label in LABELS.items():
        data = current["summary"][mode]
        yield (
            f"| {label} | {data['hits_at_5']}/24 | {data['all_at_5']}/24 "
            f"| {data['multi_all_at_5']}/8 | {data['negatives_with_candidates']}/8 "
            f"| {data['mean_chars']} |"
        )
    yield ""
    yield "## 重叠切块带来的重复"
    yield ""
    yield "按同名文件的相同字符区间统计，一道题最多记一次。首轮纯向量直接取 5 条，复测先取 15 条再去重。两轮混合检索均取 15 条候选。"
    yield ""
    yield "| 方法 | 首轮有重复的题号 | 复测有重复的题号 |"
    yield "|---|---|---|"
    for mode, label in LABELS.items():
        old = "、".join(repeats(initial["rankings"], mode)) or "无"
        new = "、".join(repeats(current["rankings"], mode)) or "无"
        yield f"| {label} | {old} | {new} |"


def question_table(cases, sources, current):
    for size, title in [(2, "双证据"), (1, "单证据"), (0, "无答案")]:
        yield ""
        yield f"## {title}"
        yield ""
        if size:
            yield "| 题号 | 问题 | 标注的必要证据 | 纯向量 | 混合 | 混合加父块 |"
            yield "|---|---|---|---:|---:|---:|"
        else:
            yield "下列问题没有标注答案。右侧只展示第一条候选的开头，相关词不代表能回答问题。"
            yield ""
            yield "| 题号 | 问题 | 混合加父块的首条候选节选 |"
            yield "|---|---|---|"
        for case in cases:
            gold = case["evidence"]
            if len(gold) != size:
                continue
            row = current["rankings"][case["id"]]
            cells = [case["id"], case["query"]]
            if size:
                cells.append(
                    "<br>".join(link(file, text, sources) for file, text in gold)
                )
                for mode in LABELS:
                    ranks = scoring.evidence_ranks(gold, row[mode], sources)
                    cells.append("、".join(str(r or "缺") for r in ranks))
            elif row["merged"]:
                name, start, end, _ = row["merged"][0]
                text = (
                    sources[name][start:end][:55]
                    .replace("\n", " ")
                    .replace("|", "&#124;")
                    .replace("`", "&#96;")
                    .replace("[", "&#91;")
                    .replace("]", "&#93;")
                    .replace("*", "&#42;")
                )
                line = sources[name][:start].count("\n") + 1
                cells.append(f"[{name} L{line}]({name}#L{line}) {text}…")
            else:
                cells.append("无候选")
            yield "| " + " | ".join(cells) + " |"


def publish(check):
    cases, sources = scoring.inputs()
    first = scoring.verify(scoring.DATA / "initial.json")
    final = scoring.verify(scoring.DATA / "results.json")
    lines = [
        "# 技术文档检索逐题结果",
        "",
        "[实验说明](README.md) · [双证据](#双证据) · [单证据](#单证据) · [无答案](#无答案) · [原始排名](results.json)",
        "",
        "名次从 1 开始，按证据列的顺序排列。“缺”表示前五条没有找到该证据。同一片段可能同时包含两条证据。平均字符数按全部 32 题计算。",
        "",
        *overview(first, final),
        *question_table(cases, sources, final),
    ]
    path = scoring.DATA / "RANKS.md"
    content = "\n".join(lines) + "\n"
    if not check:
        path.write_text(content, encoding="utf-8", newline="\n")
    elif path.read_text(encoding="utf-8") != content:
        raise ValueError("Stale table. Run python evals/manual_report.py")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    publish(parser.parse_args().check)
