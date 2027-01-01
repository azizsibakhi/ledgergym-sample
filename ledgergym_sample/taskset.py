"""The verifiers (v1) environment: 20 accounts payable tasks in Odoo.

Every rollout gets its own copy of the company. When the agent stops, the
grader reads the books and the reward is its score, from 0 to 1.
"""

import asyncio
import uuid
from dataclasses import asdict

import verifiers.v1 as vf

from . import db
from .server import LedgergymState, LedgergymToolset
from .tasks import all_tasks, family_of, get_task, grade, prepare, world

SYSTEM = """You are working inside a company's Odoo 18 database through its XML-RPC API, \
using the `odoo` tool. It runs `execute_kw(model, method, args, kwargs)` as the \
administrator, so every method an Odoo integrator can call is available: search_read, read, \
create, write, and button methods such as action_post, button_validate or \
action_create_invoice. Some button methods return a wizard action instead of doing the work; \
handle those as you would in code. Explore the data before you change anything, and check \
your work afterwards. Changes are real and can't be undone, so be careful.

When the job is done, stop and give a one-paragraph summary of what you did. If the task \
asks a question, give the final answer with the submit_answer tool before you stop."""

_copying = asyncio.Lock()  # Postgres copies a template for one caller at a time


class LedgergymTaskConfig(vf.TaskConfig):
    tools: vf.ToolsetConfig = vf.ToolsetConfig()


class LedgergymData(vf.TaskData):
    family: str


class LedgergymTask(vf.Task[LedgergymData, LedgergymState, LedgergymTaskConfig]):
    @classmethod
    def toolsets(cls, config: LedgergymTaskConfig) -> list[vf.Toolset]:
        return [LedgergymToolset(config.tools)]

    async def setup(self, trace: vf.Trace, runtime: vf.Runtime) -> None:
        if not await asyncio.to_thread(db.is_ready):
            raise RuntimeError("Odoo isn't set up: run `python -m ledgergym_sample.cli setup`")
        name = f"rollout_{uuid.uuid4().hex[:12]}"
        async with _copying:
            odoo = await asyncio.to_thread(db.fresh_company, name)
        await asyncio.to_thread(prepare, get_task(self.data.id), odoo)
        trace.state.db = name

    async def finalize(self, trace: vf.Trace, runtime: vf.Runtime) -> None:
        name = trace.state.db

        def score() -> dict:
            result = grade(get_task(self.data.id), db.connect(name), trace.state.answer)
            return {"score": result.score, "answer": trace.state.answer,
                    "criteria": [asdict(c) for c in result.criteria]}

        try:
            trace.info["grade"] = await asyncio.to_thread(score)
        finally:
            await asyncio.to_thread(db.drop_db, name)

    async def validate(self, trace: vf.Trace, runtime: vf.Runtime) -> bool:
        """Do the job with the reference solution: it must score 1."""
        def gold() -> bool:
            task, odoo = get_task(self.data.id), db.connect(trace.state.db)
            answer = family_of(task).solve(task, odoo, world())
            return grade(task, odoo, answer).solved

        try:
            return await asyncio.to_thread(gold)
        finally:
            await asyncio.to_thread(db.drop_db, trace.state.db)

    @vf.reward
    async def books(self, trace: vf.Trace) -> float:
        return trace.info["grade"]["score"]

    @vf.metric
    async def broken_guards(self, trace: vf.Trace) -> float:
        return float(sum(c["guard"] and not c["passed"]
                         for c in trace.info["grade"]["criteria"]))

    def passed(self, trace: vf.Trace) -> bool:
        reward = trace.rewards.get("books")
        return reward is not None and reward.score == 1.0


class LedgergymConfig(vf.TasksetConfig):
    task: LedgergymTaskConfig = LedgergymTaskConfig()


class LedgergymTaskset(vf.Taskset[LedgergymTask, LedgergymConfig]):
    def load(self) -> list[LedgergymTask]:
        return [LedgergymTask(LedgergymData(id=t.id, name=t.id, description=t.title,
                                            family=t.family, prompt=t.prompt,
                                            system_prompt=SYSTEM,
                                            timeout=vf.TaskTimeout(setup=300, agent=1800,
                                                                   finalize=300)),
                              self.config.task)
                for t in all_tasks()]
