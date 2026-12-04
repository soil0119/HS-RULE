"""Execution inside the public query's ASGI cancellation scope."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic

from anyio import CancelScope, from_thread, sleep


async def invoke_model(model, messages):
    task = asyncio.create_task(model.ainvoke(messages))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # Cancel LangChain once so its child tasks can finish closing the HTTP connection.
        task.cancel()
        with CancelScope(shield=True), suppress(asyncio.CancelledError):
            await task
        raise


@dataclass(frozen=True)
class QueryBudget:
    deadline: float

    def remaining(self) -> float:
        from_thread.check_cancelled()
        return self.deadline - monotonic()

    def invoke(self, model, messages):
        if not hasattr(model, "ainvoke"):
            return model.invoke(messages)
        try:
            return from_thread.run(invoke_model, model, messages)
        finally:
            from_thread.check_cancelled()

    def sleep(self, seconds: float) -> None:
        try:
            from_thread.run(sleep, seconds)
        finally:
            from_thread.check_cancelled()
