"""Centralized runtime configuration."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or "").strip()


def env_bool(name: str, default: bool = False) -> bool:
    value = env(name)
    if not value:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    try:
        return int(env(name, str(default)))
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(env(name, str(default)))
    except ValueError:
        return default


def env_path(name: str, default: Path) -> Path:
    configured = env(name)
    path = Path(configured).expanduser() if configured else default
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


CHAT_MODEL = env("CHAT_MODEL", "deepseek-v4-flash")
CHAT_API_KEY = env("CHAT_API_KEY")
CHAT_BASE_URL = env("CHAT_BASE_URL") or env("DEEPSEEK_API_BASE") or "https://api.deepseek.com"
GRADE_MODEL = env("GRADE_MODEL", "deepseek-v4-flash")
GEPA_REFLECTION_MODEL = env("GEPA_REFLECTION_MODEL", CHAT_MODEL)

DASHSCOPE_MCP_API_KEY = env("DASHSCOPE_MCP_API_KEY")
MCP_DISCOVERY_TIMEOUT = env_int("MCP_DISCOVERY_TIMEOUT", 30)
QUERY_EXPANSION_MODEL = env("QUERY_EXPANSION_MODEL", CHAT_MODEL)

MILVUS_HOST = env("MILVUS_HOST", "127.0.0.1")
MILVUS_PORT = env("MILVUS_PORT", "19530")
MILVUS_COLLECTION = env("MILVUS_COLLECTION", "embeddings_bge_m3")
MILVUS_TIMEOUT = env_int("MILVUS_TIMEOUT", 8)

RERANK_MODEL = env("RERANK_MODEL")
RERANK_BINDING_HOST = env("RERANK_BINDING_HOST")
RERANK_API_KEY = env("RERANK_API_KEY")

EMBEDDING_MODEL = env("EMBEDDING_MODEL", "BAAI/bge-m3")
EMBEDDING_DEVICE = env("EMBEDDING_DEVICE", "cpu")
EMBEDDING_DIM = env_int("EMBEDDING_DIM", 1024)
EMBEDDING_BATCH_SIZE = env_int("EMBEDDING_BATCH_SIZE", 16)
# 置为 true 时，嵌入模型只从本地缓存加载，绝不联网下载。
# 先运行 `python backend/preload_embedding_model.py` 一次性下载完成后再开启。
EMBEDDING_LOCAL_FILES_ONLY = env_bool("EMBEDDING_LOCAL_FILES_ONLY", False)
BM25_STATE_PATH = env("BM25_STATE_PATH")
MILVUS_DENSE_DIM = env_int("MILVUS_DENSE_DIM", EMBEDDING_DIM)

AUTO_MERGE_ENABLED = env_bool("AUTO_MERGE_ENABLED", True)
AUTO_MERGE_THRESHOLD = env_int("AUTO_MERGE_THRESHOLD", 2)
LEAF_RETRIEVE_LEVEL = env_int("LEAF_RETRIEVE_LEVEL", 3)

OPENCLI_BIN = env("OPENCLI_BIN")
OPENCLI_SESSION = env("OPENCLI_SESSION", "lcagent")
OPENCLI_TIMEOUT = env_int("OPENCLI_TIMEOUT", 75)
OPENCLI_OUTPUT_MAX_CHARS = env_int("OPENCLI_OUTPUT_MAX_CHARS", 12000)

BACKEND_TMP_DIR = env_path("BACKEND_TMP_DIR", PROJECT_ROOT / "agent_workspace" / "sessions")
AGENT_SKILLS_DIR = env_path(
    "AGENT_SKILLS_DIR",
    PROJECT_ROOT / "agent_workspace" / "skills",
)
SKILL_CATALOG_MAX_CHARS = env_int("SKILL_CATALOG_MAX_CHARS", 8000)
SKILL_CONTENT_MAX_CHARS = env_int("SKILL_CONTENT_MAX_CHARS", 60000)
WORKSPACE_FILE_MAX_CHARS = env_int("WORKSPACE_FILE_MAX_CHARS", 50000)
ARTIFACT_SIGNING_KEY = env("ARTIFACT_SIGNING_KEY")

LOCAL_RUN_TIMEOUT = env_int("LOCAL_RUN_TIMEOUT", 120)
LOCAL_RUN_OUTPUT_MAX_CHARS = env_int("LOCAL_RUN_OUTPUT_MAX_CHARS", 20000)
LOCAL_RUN_COMMAND_MAX_CHARS = env_int("LOCAL_RUN_COMMAND_MAX_CHARS", 8000)
AGENT_TOOL_CALL_LIMIT = max(1, env_int("AGENT_TOOL_CALL_LIMIT", 250))

# ===== Plan-and-Execute（规划 → 执行 → 反省）=====
# 是否启用“先拆解为子任务，再逐步执行，并结合实际结果反省调整计划”的任务模式。
# 简单问答仍走单次直答路径，不会额外产生规划调用。
PLAN_EXECUTE_ENABLED = env_bool("PLAN_EXECUTE_ENABLED", True)
# 规划器最多拆解出的子任务数量；也是单轮实际执行的步数上限。
PLAN_EXECUTE_MAX_STEPS = max(1, env_int("PLAN_EXECUTE_MAX_STEPS", 6))
# 反省时注入“上一步结果”的字符上限，避免上下文过长。
PLAN_EXECUTE_RESULT_MAX_CHARS = max(200, env_int("PLAN_EXECUTE_RESULT_MAX_CHARS", 3000))
WORKFLOW_CHECKPOINT_PATH = env_path(
    "WORKFLOW_CHECKPOINT_PATH",
    PROJECT_ROOT / "data" / "workflow_checkpoints.sqlite",
)
WORKFLOW_MAX_RETRIES = max(0, env_int("WORKFLOW_MAX_RETRIES", 4))

# ===== mem0 长期记忆（本地持久化）=====
# 是否启用 mem0 长期记忆。关闭后 Agent 不再检索/写入记忆，记忆接口仍可用。
MEMORY_ENABLED = env_bool("MEMORY_ENABLED", True)
# 本地记忆数据目录（Qdrant 向量库 + SQLite 历史库）。相对路径基于项目根。
MEM0_DIR = env_path("MEM0_DIR", PROJECT_ROOT / "data" / "mem0")
# 用于 mem0 事实抽取/检索重排的对话模型（默认复用主聊天模型）。
MEM0_MODEL = env("MEM0_MODEL", CHAT_MODEL)
# 每次对话注入上下文的记忆条数上限。
MEM0_TOP_K = max(1, env_int("MEM0_TOP_K", 5))
