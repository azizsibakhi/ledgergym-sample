"""The agent's tools: one that calls Odoo, one that submits an answer.

Runs on your machine, one server per rollout. Each rollout works in its own
copy of the company, named in the shared rollout state.
"""

import asyncio
import json
import xmlrpc.client

import verifiers.v1 as vf

from . import db

MAX_RESULT_CHARS = 20_000


class LedgergymState(vf.State):
    db: str = ""
    answer: str | None = None


class LedgergymToolset(vf.Toolset[vf.ToolsetConfig, LedgergymState]):
    TOOL_PREFIX = "ledgergym"

    @vf.tool
    async def odoo(self, model: str, method: str, args: list, kwargs: dict | None = None) -> str:
        """Call an Odoo model method via XML-RPC execute_kw. Example:
        model='account.move', method='search_read',
        args=[[['move_type','=','in_invoice']]],
        kwargs={'fields': ['name','ref','state'], 'limit': 20}.
        Returns the method's result as JSON, or the error text."""
        name = self.state.db

        def call() -> str:
            try:
                return json.dumps(db.connect(name).call(model, method, *args, **(kwargs or {})),
                                  default=str)
            except xmlrpc.client.Fault as e:
                return "ERROR: " + e.faultString[-3000:]
            except (TypeError, ValueError) as e:  # arguments the API can't carry
                return f"ERROR: {type(e).__name__}: {e}"

        text = await asyncio.to_thread(call)
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + (f"\n[cut: result was {len(text)} characters; use "
                                              "fields, limit or a narrower domain]")
        return text

    @vf.tool
    async def submit_answer(self, answer: str) -> str:
        """Submit the final answer, for tasks that ask you to reply with something.
        Only the last answer submitted counts."""
        self.state.answer = answer
        return "Answer recorded."


if __name__ == "__main__":
    LedgergymToolset.run()
