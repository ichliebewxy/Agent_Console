"""Run the actual /kb retrieval and answer path against an isolated Milvus index."""

from contextlib import contextmanager

from langsmith import tracing_context

if __package__:
    from . import bench_manuals, manual_scoring
else:
    import bench_manuals
    import manual_scoring


@contextmanager
def live_index():
    _, sources = manual_scoring.inputs()
    archive = manual_scoring.verify(manual_scoring.DATA / "results.json")
    with bench_manuals.manual_index(sources) as leaves:
        if leaves != archive["leaves"]:
            raise ValueError("The index does not match the published manuals")
        yield


def target(model):
    from kb_turn import strict_lookup

    _, sources = manual_scoring.inputs()
    archive = manual_scoring.verify(manual_scoring.DATA / "results.json")

    def answer(inputs):
        key = inputs["case_id"]
        with tracing_context(enabled=False):
            decision, trace = strict_lookup(inputs["question"], model=model)
        record = {"method": "lexical", "answer": decision.text, **decision.trace()}
        if trace.get("retrieval_mode") not in ("failed", "partial"):
            first = [
                bench_manuals.location(doc, sources)
                for doc in trace["initial_retrieved_chunks"]
            ]
            if first != archive["rankings"][key]["merged"]:
                raise ValueError(f"Initial ranking changed for {key}")
        if trace.get("followup_queries"):
            record["followup_queries"] = trace["followup_queries"]
            record["ranking"] = [
                bench_manuals.location(doc, sources)
                for doc in trace["retrieved_chunks"]
            ]
        return record

    return answer
