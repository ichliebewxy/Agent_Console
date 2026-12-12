"""Publish the frozen Milvus inputs and their archived ranks for GitHub readers."""

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path

if __package__:
    from . import bench_retrieval as bench
else:
    import bench_retrieval as bench

HERE = Path(__file__).resolve().parent
GROUPS = {
    "identifier": "标识符",
    "semantic": "语义改写",
    "multi_evidence": "多段证据",
    "unanswerable": "无答案",
}


def question_csv(samples, lines):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("id", "group", "query", "gold_chunk_ids", "gold_lines"))
    for item in samples:
        gold = item["gold"]
        writer.writerow(
            (
                item["id"],
                item["group"],
                item["query"],
                " ".join(gold),
                " ".join(str(lines[key]) for key in gold),
            )
        )
    return out.getvalue()


def ranks(gold, top):
    return "、".join(
        str(top.index(key) + 1) if key in top else "未命中" for key in gold
    )


def sample_page(rows, documents, lines):
    def passage(key):
        return f"[{key}](synthetic.txt#L{lines[key]}) {documents[key]}"

    links = " · ".join(f"[{title}](#{title})" for title in GROUPS.values())
    page = f"""# RAG 检索实验的 {len(rows)} 个问题和 {len(documents)} 段原文

{links} · [实验设置与复现](../README.md#本地-milvus-检索消融)

实验使用本地 BGE-M3 和 Milvus。题目与文档均为合成样本，文中的错误码和规则仅供测试。每次查询都检索同一份完整语料。只有正文参与建索引，问题和标注留作评测。

- [纯文本语料](synthetic.txt)按入库顺序排列，每行一段。脚本从原始样本的 `evidence` 字段直接写入各段正文，统一将文件名标为 `synthetic.txt`。这里按该顺序导出，点击下表中的证据编号可跳到对应行。
- [问题清单 CSV](questions.csv)列出题号、分组、题干、证据编号和原文行号。多段标注用空格分隔，无答案题的后两列留空。
- [原始样本](../retrieval_cases.json) · [五种方法的逐题前五名与耗时](../retrieval_results.json) · [入库与检索脚本](../bench_retrieval.py) · [导出脚本](../export_retrieval.py)

## 怎么读排名

数字是标注原文在该方法前五名中的位置，1 表示排第一。多段题按原文列的顺序逐段列出名次。命中任意一段就计入 Hit@5，完整作答可能需要两段。无答案题单列，不计入 45 道有答案题的分母。

**先看一组对照**　[多段证据](#多段证据)中的 MULTI01 问归档时间与保留期，[无答案](#无答案)中的 NEG03 问压缩算法。两题的混合检索前两名相同。[这两段原文](synthetic.txt#L31-L32)只提供了时间与保留期。""".splitlines()
    for group, title in GROUPS.items():
        negative = group == "unanswerable"
        page.extend(["", f"## {title}", ""])
        if negative:
            page.extend(
                [
                    "以下题目均无标注答案。首条候选仅供对照。实验未评估生成答案或拒答。",
                    "",
                    "| 题号 | 原问题 | 混合 v2 首条候选 |",
                    "|---|---|---|",
                ]
            )
        else:
            page.extend(
                [
                    "| 题号 | 原问题 | 标注原文 | 纯向量 | 混合 v2 |",
                    "|---|---|---|---:|---:|",
                ]
            )
        for row in rows:
            if row["group"] != group:
                continue
            result = row["results"]
            hybrid = result["hybrid_v2"]["top5"]
            cells = [row["id"], row["query"]]
            if negative:
                cells.append(passage(hybrid[0]) if hybrid else "无候选")
            else:
                gold = row["gold"]
                cells.extend(
                    [
                        "<br>".join(map(passage, gold)),
                        ranks(gold, result["dense"]["top5"]),
                        ranks(gold, hybrid),
                    ]
                )
            page.append("| " + " | ".join(cells) + " |")
    return "\n".join(page) + "\n"


def exports():
    samples, documents = bench.dataset()
    report = json.loads((HERE / "retrieval_results.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(
        bench.DATASET.read_text(encoding="utf-8").encode()
    ).hexdigest()
    if report["protocol"]["fixture"] or report["protocol"]["dataset_sha256"] != digest:
        raise ValueError("Expected a model run on the current retrieval dataset")
    for sample, row in zip(samples, report["cases"], strict=True):
        if any(sample[k] != row[k] for k in ("id", "group", "query", "gold")):
            raise ValueError(f"Sample mismatch for {sample['id']}")
    lines = {key: number for number, key in enumerate(documents, 1)}
    return {
        "synthetic.txt": "\n".join(documents.values()) + "\n",
        "questions.csv": question_csv(samples, lines),
        "README.md": sample_page(report["cases"], documents, lines),
    }


def publish(folder, *, check):
    for name, content in exports().items():
        path = folder / name
        if check:
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                raise ValueError(f"Stale {name}. Run python evals/export_retrieval.py")
        else:
            folder.mkdir(exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check without writing")
    publish(HERE / "retrieval", check=parser.parse_args().check)
