"""Bind the native text action router, including persistence and memory processing."""
import asyncio
import os
from pathlib import Path
import runpy
import sys
from uuid import uuid4


class NativeBinding:
    async def ainvoke(self, value, config=None, **kwargs):
        from langchain_core.runnables.config import set_config_context
        from src import backend, routes
        text = value['message'] if isinstance(value, dict) else value
        existing_tasks = asyncio.all_tasks()
        try:
            # Use the native backend initializer before the text router queries it.
            await backend.init_tables()
            with set_config_context(config or {}) as ctx:
                # Both the main graph and background memory tasks inherit the callbacks.
                route = routes.action_router(text, thread_id=uuid4().hex)
                reply = await ctx.run(asyncio.create_task, route)
            if 'relation "integrations" does not exist' in reply:
                raise RuntimeError(reply)
            # The native router schedules memory processing after returning its reply.
            pending = [task for task in asyncio.all_tasks() - existing_tasks
                       if getattr(task.get_coro(), '__name__', '') == '_background_memory_processing']
            if pending:
                await asyncio.gather(*pending)
            return {'messages': [{'role': 'assistant', 'content': reply}]}
        finally:
            await routes._close_persistence()
            if backend._db_pool is not None:
                await backend._db_pool.close()
                backend._db_pool = None

    def invoke(self, value, config=None, **kwargs):
        return asyncio.run(self.ainvoke(value, config=config, **kwargs))

    def close(self):
        """Cancel alarms and reminders still waiting when the session ends.

        Upstream schedules them as non-daemon threading.Timer objects in
        src/tools/alarm.py (_alarms). In the always-on device they fire later; in a
        disposable session they kept the worker alive after the end marker, and the
        chat was recorded as failed ("Chat worker did not stop within 120 s").
        """
        alarm = sys.modules.get('src.tools.alarm')
        for timer in list(getattr(alarm, '_alarms', {}).values()):
            timer.cancel()

    async def aclose(self):
        self.close()


def create_graph():
    sys.path.insert(0, '/opt/agent/agent')
    os.environ['LITELLM_API_KEY'] = os.environ['OPENAI_API_KEY']
    os.environ['MODEL'] = 'gpt-4o-mini'
    os.environ['GPT_HOME_LOG_FILE'] = str(Path.home()/'gpt-home/events.log')
    runpy.run_path('/opt/agent/bootstrap/start.py', run_name='abb_deployment')
    return NativeBinding()
