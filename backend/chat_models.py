"""Shared LangChain chat-model factory.

Every chat model in the project targets an OpenAI-compatible DeepSeek endpoint
and differs only by model name, temperature, and usage tracking. A single
factory keeps those calls consistent across the main Agent, the RAG grader and
router, and the query-expansion helpers.
"""

from langchain.chat_models import init_chat_model
from run_metrics import UsageCallback
from settings import CHAT_API_KEY, CHAT_BASE_URL, CHAT_MODEL


def build_chat_model(
    model_name: str = CHAT_MODEL,
    *,
    temperature: float = 0.0,
    stream_usage: bool = True,
    timeout: float | None = None,
    max_retries: int | None = None,
):
    """Build a DeepSeek-backed LangChain chat model."""
    options = {}
    if timeout is not None:
        options["timeout"] = timeout
    if max_retries is not None:
        options["max_retries"] = max_retries
    return init_chat_model(
        model=model_name,
        model_provider="deepseek",
        api_key=CHAT_API_KEY,
        # ChatDeepSeek builds both clients from api_base, not the inherited base_url.
        api_base=CHAT_BASE_URL,
        temperature=temperature,
        stream_usage=stream_usage,
        callbacks=[UsageCallback(model_name)],
        **options,
    )
