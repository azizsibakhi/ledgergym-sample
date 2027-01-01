"""The 20 sample tasks and their graders."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from ..odoo import Odoo
from ..world import World, read_world
from .base import Criterion, Family, Grade, Task
from .close import BankRec, CreditNote, MispostedBill, MonthEndAccrual
from .payables import CancelDuplicates, EnterBill, FixHeldBill, PayRun, ReceiveDelivery
from .questions import HeldBills, ReceivedNotBilled, SpotDuplicates, SupplierBalance

__all__ = ["FAMILIES", "Criterion", "Grade", "Task", "all_tasks", "family_of", "get_task",
           "grade", "prepare", "world"]

FAMILIES: dict[str, Family] = {f.name: f for f in (
    PayRun(), CancelDuplicates(), FixHeldBill(), EnterBill(), ReceiveDelivery(),
    SupplierBalance(), ReceivedNotBilled(), HeldBills(), SpotDuplicates(),
    BankRec(), MonthEndAccrual(), CreditNote(), MispostedBill())}


@lru_cache(maxsize=None)
def world() -> World:
    return read_world()


@lru_cache(maxsize=None)
def all_tasks() -> tuple[Task, ...]:
    path = Path(__file__).parent.parent / "data" / "tasks.json"
    return tuple(Task(**row) for row in json.loads(path.read_text()))


def get_task(task_id: str) -> Task:
    for t in all_tasks():
        if t.id == task_id:
            return t
    raise KeyError(f"no task {task_id!r}; see `python -m ledgergym_sample.cli list`")


def family_of(task: Task) -> Family:
    return FAMILIES[task.family]


def prepare(task: Task, odoo: Odoo) -> None:
    """Run once on a fresh copy of the company, before the agent starts."""
    family_of(task).prepare(task, odoo, world())


def grade(task: Task, odoo: Odoo, answer: str | None = None) -> Grade:
    return Grade(task.id, family_of(task).grade(task, odoo, world(), answer))
