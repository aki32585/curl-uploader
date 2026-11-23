import asyncio
import sqlite3

from starlette.concurrency import run_in_threadpool

from app.core.logging import operation
from app.core.storage import Storage


class Cleanup:
    def __init__(self, storage: Storage):
        self.storage = storage
        self.wake = asyncio.Event()
        self.stopped = False
        self.task = asyncio.create_task(self.run())

    async def run(self) -> None:
        while not self.stopped:
            try:
                await asyncio.wait_for(
                    self.wake.wait(),
                    self.storage.settings.cleanup_interval_minutes * 60,
                )
            except TimeoutError:
                pass
            self.wake.clear()
            if not self.stopped:
                try:
                    await run_in_threadpool(self.storage.cleanup)
                except (OSError, sqlite3.Error):
                    operation("cleanup", "failed")

    async def stop(self) -> None:
        self.stopped = True
        self.wake.set()
        await self.task
