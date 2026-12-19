from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.update_check import APP_VERSION
from app.storage.pack_store import PackStore
from app.pipelines import ocr_refine
from app.pipelines.ocr_jobs import OcrJobs
from app.storage.health_journal import maintenance_owner
from app.routers import books, editions, extensions, library_health, ocr, prelude, qa, translation


def create_app() -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        queue = app.state.library_health
        store = PackStore(settings)
        with maintenance_owner(store.root) as owner:
            if not owner:
                queue.root = store.root
                queue.stopping = True
                queue.snapshot = library_health.Snapshot(error="书库维护已由其他进程占用或目录不可写")
                yield
                return
            restart = await asyncio.to_thread(queue.restore, store)
            jobs = OcrJobs(store)
            jobs.start()
            app.state.ocr_jobs = jobs
            stop = asyncio.Event()
            timer = asyncio.create_task(queue.scheduler(store, stop))
            worker = asyncio.create_task(asyncio.to_thread(queue.run, store)) if restart else None
            try:
                yield
            finally:
                queue.stopping = True
                stop.set()
                await asyncio.to_thread(jobs.close)
                await asyncio.to_thread(ocr_refine.shutdown_refiners)
                await timer
                if worker:
                    await worker

    app = FastAPI(
        lifespan=lifespan,
        title="Scholium（星注）API",
        version=APP_VERSION,
        description="本地优先的学术文献交互导读与伴读工作台后端",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5178",
            "http://localhost:5178",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.library_health = library_health.LibraryHealth()
    app.include_router(library_health.router)
    app.include_router(books.router)
    app.include_router(editions.router)
    app.include_router(ocr.router)
    app.include_router(prelude.router)
    app.include_router(qa.router)
    app.include_router(translation.router)
    app.include_router(extensions.router)

    return app


app = create_app()
