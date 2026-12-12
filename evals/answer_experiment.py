"""Evaluate generated text. Grade only after the target returns its final answer."""

from unittest.mock import patch

if __package__:
    from . import answer_metrics, answer_models, ls_results
else:
    import answer_metrics
    import answer_models
    import ls_results


def run(client, examples, method, passages, *, model=None, archive=None, upload=False):
    if upload and archive is not None:
        raise ValueError("Upload only newly generated answers")
    reviews = {}

    def replay(inputs):
        return archive[inputs["case_id"]]["output"]

    def metrics(inputs, outputs, reference):
        key = inputs["case_id"]
        case = {"id": key, "evidence": reference["evidence"]}
        return answer_metrics.score(case, {**outputs, **reviews[key]})

    def evaluate_answer(inputs, outputs, reference_outputs):
        key = inputs["case_id"]
        reviews[key] = (
            archive[key]["review"]
            if archive is not None
            else answer_models.review(
                model, inputs["question"], outputs, reference_outputs
            )
        )
        values = metrics(inputs, outputs, reference_outputs)
        return [
            {
                "key": metric,
                "score": value,
                "comment": reviews[key]["reason"] if metric == "task_success" else None,
            }
            for metric, value in values.items()
        ]

    target = (
        replay if archive is not None else answer_models.target(method, passages, model)
    )
    with patch("langsmith.env.get_git_info", return_value={}):
        results = client.evaluate(
            target,
            data=examples,
            evaluators=[evaluate_answer],
            experiment_prefix=f"agent-console-answers-{method}",
            metadata={
                "method": method,
                "top_k": 5,
                "retrieval": "milvus" if method == "lexical" else "merged",
                "generator": "deepseek-flash",
                "judge": "deepseek-flash",
            },
            description=(
                "实时 Milvus 混合检索、证据复核与按需稀疏叶块补检。"
                if method == "lexical"
                else "最终答案与拒答率，固定 Milvus Top 5。裁判只读问题、评分标准和答案。"
            ),
            max_concurrency=3 if model and method != "lexical" else 0,
            blocking=True,
            upload_results=upload,
        )
        checked = ls_results.collect(results, examples, method, score_fn=metrics)
    if upload:
        ls_results.confirm_upload(client, results.experiment_id, checked)
        print(f"Verified {results.experiment_name} · {results.url}", flush=True)
    by_id = {ex.inputs["case_id"]: output for ex, output, _ in checked.values()}
    return {
        ex.inputs["case_id"]: {
            "output": by_id[ex.inputs["case_id"]],
            "review": reviews[ex.inputs["case_id"]],
        }
        for ex in examples
    }
