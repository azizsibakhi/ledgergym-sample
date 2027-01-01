"""Command line for the Ledgergym sample.

    python -m ledgergym_sample.cli setup                  start Odoo, load the company (~3 min)
    python -m ledgergym_sample.cli list                   the 20 tasks
    python -m ledgergym_sample.cli start TASK --db run1   fresh company + the prompt
    python -m ledgergym_sample.cli grade TASK --db run1   score the work
    python -m ledgergym_sample.cli selftest               prove every grader works
    python -m ledgergym_sample.cli clean                  drop copies left by failed rollouts
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from . import db
from .tasks import all_tasks, family_of, get_task, grade, prepare, world


def print_grade(result) -> None:
    for c in result.criteria:
        detail = f"  ({c.detail})" if c.detail and not c.passed else ""
        print(f"  {'PASS' if c.passed else 'FAIL'} {'guard' if c.guard else 'check'}  "
              f"{c.name}{detail}")
    print(f"Score: {result.score:.2f}{'  SOLVED' if result.solved else ''}")


def cmd_list(_args) -> None:
    for t in all_tasks():
        print(f"{t.id:26s} {'answer' if t.answer else 'act':6s} {t.title}")


def cmd_start(args) -> None:
    task = get_task(args.task)
    prepare(task, db.fresh_company(args.db))
    print(f"Database '{args.db}' is ready at {db.URL} (login admin / admin).\n\n{task.prompt}")
    if task.answer:
        print("\n(This task needs a reply: pass it to `grade --answer`.)")


def cmd_grade(args) -> None:
    result = grade(get_task(args.task), db.connect(args.db), args.answer)
    if args.json:
        print(json.dumps({"task": result.task_id, "score": result.score, "solved": result.solved,
                          "criteria": [asdict(c) for c in result.criteria]}, indent=1))
    else:
        print_grade(result)
    sys.exit(0 if result.solved else 1)


def cmd_selftest(_args) -> None:
    """Doing nothing must score 0, the reference solution 1, a typical mistake 0."""
    want, failed = {"nothing": 0.0, "solution": 1.0, "mistake": 0.0}, 0
    for task in all_tasks():
        fam, scores = family_of(task), {}
        for mode in want:
            odoo = db.fresh_company("selftest")
            prepare(task, odoo)
            answer = None
            if mode == "solution":
                answer = fam.solve(task, odoo, world())
            elif mode == "mistake":
                answer = fam.mistake(task, odoo, world())
                if answer is False:  # this family has no typical mistake
                    continue
            scores[mode] = grade(task, odoo, answer).score
        ok = all(scores[m] == want[m] for m in scores)
        failed += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {task.id:26s} "
              + "  ".join(f"{m} {s:.2f}" for m, s in scores.items()), flush=True)
    db.drop_db("selftest")
    print(f"{len(all_tasks()) - failed}/{len(all_tasks())} tasks passed")
    sys.exit(1 if failed else 0)


def cmd_clean(_args) -> None:
    names = db.psql("SELECT datname FROM pg_database WHERE datname LIKE 'rollout\\_%';").split()
    for name in names:
        db.drop_db(name)
    print(f"Dropped {len(names)} copies")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(required=True)
    sub.add_parser("setup").set_defaults(run=lambda _a: db.setup())
    sub.add_parser("list").set_defaults(run=cmd_list)
    sub.add_parser("selftest").set_defaults(run=cmd_selftest)
    sub.add_parser("clean").set_defaults(run=cmd_clean)
    for name, run in (("start", cmd_start), ("grade", cmd_grade)):
        s = sub.add_parser(name)
        s.add_argument("task")
        s.add_argument("--db", default="run1")
        s.set_defaults(run=run)
        if name == "grade":
            s.add_argument("--answer")
            s.add_argument("--json", action="store_true")
    args = p.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
