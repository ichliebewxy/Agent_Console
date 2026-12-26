import os
os.environ["HF_ENDPOINT"] = "https://hf-mirror.com"
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path
import asyncio
import os
import sys
from contextlib import asynccontextmanager

BACKEND_DIR = Path(__file__).resolve().parent
BASE_DIR = BACKEND_DIR.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))  # Public eval fixtures when running python backend/app.py
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from encoding_utils import configure_stdio_encoding

configure_stdio_encoding()

import api as api_module
from agent import execute_workflow_step, init_agent_async
from checkpoint_service import close_checkpoint_service, initialize_checkpoint_service
from embedding import embedding_service
import memory_service
from runtime_catalog_service import refresh_runtime_catalogs
from settings import MILVUS_DENSE_DIM
from workspace_transaction import recover_workspace_transactions

FRONTEND_DIR = BASE_DIR / "frontend"

# 1. 在这里定义 lifespan 上下文管理器
@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(recover_workspace_transactions)
    print("Warming up embedding model...")
    embedding_info = await asyncio.to_thread(embedding_service.warm_up)
    if embedding_info["dim"] != MILVUS_DENSE_DIM:
        raise RuntimeError(
            "Embedding dimension mismatch: "
            f"{embedding_info['model']} produced {embedding_info['dim']} dims, "
            f"but MILVUS_DENSE_DIM is {MILVUS_DENSE_DIM}."
        )
    print(
        "Embedding model ready: "
        f"{embedding_info['model']} on {embedding_info['device']} "
        f"({embedding_info['dim']} dims)."
    )
    print("正在解析 MCP 工具和 Skills catalog...")
    catalog = await refresh_runtime_catalogs()
    print(
        "Runtime catalog ready: "
        f"{len(catalog['skills'])} skills, "
        f"{catalog['mcp_tool_count']} MCP tools."
    )
    print("正在初始化主 Agent...")
    await init_agent_async()
    await initialize_checkpoint_service(execute_workflow_step)
    print("主 Agent 初始化完成，应用启动！")

    # 后台预热 mem0 长期记忆（加载本地 BGE 模型较重），避免首次对话卡顿。
    # 失败不阻断启动：首次真正使用记忆时仍会按需重试。
    def _warmup_memory():
        try:
            memory_service.init_memory()
            print("mem0 长期记忆服务已就绪。")
        except Exception as exc:
            print(f"[memory] 预热失败，将按需重试: {exc}")

    if memory_service.is_enabled():
        asyncio.create_task(asyncio.to_thread(_warmup_memory))
    
    try:
        yield
    finally:
        await close_checkpoint_service()

        # 关闭时清理：显式关闭 Milvus 连接，避免进程退出时由于 atexit/GC
        # 关闭 gRPC 通道而触发 "Cannot invoke RPC on closed channel!"。
        print("应用正在关闭，释放 Milvus 连接...")
        milvus_managers = []
        try:
            from rag_utils import _milvus_manager
            milvus_managers.append(_milvus_manager)
        except Exception:
            pass
        try:
            from routes_documents import milvus_manager
            milvus_managers.append(milvus_manager)
        except Exception:
            pass
        for manager in milvus_managers:
            try:
                manager.close()
            except Exception:
                pass
        print("应用已关闭。")


def create_app() -> FastAPI:
    # 2. 将 lifespan 传入原有的 FastAPI 初始化逻辑中
    app = FastAPI(title="Cute Cat Bot API", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[],
        allow_origin_regex=r"^https?://(?:localhost|127\.0\.0\.1)(?::\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # No-cache middleware for development
    @app.middleware("http")
    async def _no_cache(request, call_next):
        response = await call_next(request)
        path = request.url.path or ""
        if path == "/" or path.endswith((".html", ".js", ".css")):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    app.include_router(api_module.router)

    # serve frontend static files at root
    if FRONTEND_DIR.exists():
        app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="static")

    return app


# 3. 创建带有完整路由和中间件的 app
app = create_app()

if __name__ == "__main__":
    import uvicorn
    # 4. 直接运行这个 app 即可，不要再重新实例化 FastAPI
    uvicorn.run("app:app", host=os.getenv("HOST", "127.0.0.1"), port=int(os.getenv("PORT", 8080)), reload=False)
    # 注意：建议使用字符串形式 "app:app" 启动 uvicorn，这是生产环境和正确触发 lifespan 的推荐方式
