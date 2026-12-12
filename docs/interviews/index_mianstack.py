"""Index public metadata and topic tags only. No accounts or post bodies saved."""

import hashlib
import json
import re
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from lxml import html

HERE = Path(__file__).resolve().parent
WINDOW = ("2026-11-13", "2026-12-12")
BASE = "https://mianstack.com"
TOPICS = {
    "工具与协议": r"mcp|function.?call|tool.?call|工具|插件|技能|skills?",
    "检索与证据": r"\bRAG\b|知识库|向量|检索|rerank|召回|切块|分块|切片|embedding|milvus|混合搜索",
    "规划与协作": r"多[个 ]?(智能体|agent)|multi.?agent|langgraph|工作流|workflow|任务拆|规划|编排|react模式|子任务|路由",
    "评测与回归": r"评测|评估|指标|准确率|正确率|召回率|成功率|benchmark|回归|bad.?case|测试集|评判|评价标准|效果怎么|如何验证",
    "记忆与上下文": r"上下文|记忆|对话历史|压缩|context|memory|长文本|多轮",
    "失败与恢复": r"幂等|失败|重试|兜底|重放|恢复|降级|中断|重连|超时|checkpoint|持久化|容错|重复执行",
    "性能与成本": r"成本|时延|延迟|耗时|性能|吞吐|并发|限流|首字|token.{0,6}(消耗|开销|用量|预算)",
    "隔离与权限": r"安全|权限|鉴权|注入|隔离|沙箱|隐私|泄露|越权|授权|敏感",
}


def fetch(session, url):
    time.sleep(0.6)
    r = session.get(url, timeout=12)
    r.raise_for_status()
    return r


def entries(session):
    seen = set()
    # The fifth page requires authentication. Stay within the four public pages.
    for page in range(1, 5):
        path = "/api/interview-catalog?job=ai-app" + (
            f"&page={page}" if page > 1 else ""
        )
        data = fetch(session, BASE + path).json()
        if page != data["page"] or not data["items"]:
            raise ValueError(f"unexpected page {page}")
        dates = []
        for item in data["items"]:
            date = item["metadata"][0]
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                continue
            dates.append(date)
            if WINDOW[0] <= date <= WINDOW[1] and item["id"] not in seen:
                seen.add(item["id"])
                yield item
        if (dates and min(dates) < WINDOW[0]) or page == data["pages"]:
            return


def summarize(session, item):
    url = urljoin(BASE, item["url"])
    d = html.fromstring(fetch(session, url).content.decode("utf-8"))
    orig = d.xpath(
        '//p[@class="interview-source-byline"]//a[contains(., "原帖")]/@href'
    )
    questions = {}
    for a in d.xpath(
        '//ol[contains(@class,"interview-timeline")]//a[@data-question-link]'
    ):
        text = "".join(a.xpath(".//strong/text()"))
        if text:
            questions[a.get("data-question-link")] = text
    basis = "关联题"
    if not questions:
        basis = "列表预览"
        questions = {q["id"]: q["title"] for q in item["preview"]}
    tags = {}
    for label, pattern in TOPICS.items():
        hits = [k for k, v in questions.items() if re.search(pattern, v, re.IGNORECASE)]
        if hits:
            tags[label] = hits
    return {
        "date": item["metadata"][0],
        "company": item["company"] or "未注明",
        "role": item["heading"],
        "source": url,
        "original": orig[0].split("?")[0] if orig else None,
        "basis": basis,
        "count": len(questions),
        "tags": tags,
        "fingerprint": hashlib.sha256(
            "\n".join(sorted(questions)).encode()
        ).hexdigest()[:16],
    }


def main():
    rows = []
    with requests.Session() as s:
        for item in entries(s):
            if "面经" not in item["heading"]:
                continue
            try:
                row = summarize(s, item)
            except requests.HTTPError as e:
                if e.response.status_code not in (404, 410):
                    raise
                print("Skipped", item["id"])
                continue
            rows.append(row)
            (HERE / "mianstack.json").write_text(
                json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            print(
                len(rows),
                row["date"],
                row["company"],
                row["basis"],
                row["count"],
                flush=True,
            )


if __name__ == "__main__":
    main()
