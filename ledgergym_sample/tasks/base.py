"""Building blocks shared by every task family.

A *task* is one piece of back-office work, written the way a manager would
hand it to a new AP clerk. An AI agent gets the prompt and a fresh copy of a
simulated company's Odoo database, does the work (or answers the question),
and a *grader* then reads the database and scores the result.

Scoring rules
  * check  - one part of the job done right. Score = checks passed / checks.
  * guard  - something that must never happen (paying a bill twice, posting
             a bill that overcharges us). One broken guard makes the score 0,
             however much else was right, because that is how a supervisor
             would judge it.
A task is solved only with a score of exactly 1.0.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from ..odoo import Odoo
from ..world import PurchaseLine, World

HST = Decimal("0.13")
PAID = ("paid", "in_payment")


@dataclass
class Task:
    id: str                  # e.g. "pay-run-s7-1"
    family: str
    profile: str
    seed: int
    title: str
    prompt: str
    params: dict = field(default_factory=dict)   # ground truth: never shown to the agent
    answer: bool = False     # True: the agent must reply with an answer
    level: str = ""          # easy, medium or hard (set by tasks.all_tasks)

    @property
    def template(self) -> str:
        return f"ledger_{self.profile}_s{self.seed}"


@dataclass
class Criterion:
    name: str
    passed: bool
    detail: str = ""
    guard: bool = False


@dataclass
class Grade:
    task_id: str
    criteria: list[Criterion]

    @property
    def score(self) -> float:
        if any(c.guard and not c.passed for c in self.criteria):
            return 0.0
        checks = [c for c in self.criteria if not c.guard]
        return round(sum(c.passed for c in checks) / len(checks), 4) if checks else 0.0

    @property
    def solved(self) -> bool:
        return self.score == 1.0


class Family:
    """A kind of task. Subclasses build concrete tasks from a simulated world,
    grade an agent's work, and carry a reference solution that proves the
    grader can be satisfied (and, where useful, a typical mistake that the
    grader must punish)."""

    name = ""
    acts = True              # False: an answer task (the database isn't changed)


    def grade(self, task: Task, odoo: Odoo, world: World, answer: str | None) -> list[Criterion]:
        raise NotImplementedError

    def prepare(self, task: Task, odoo: Odoo, world: World) -> None:
        """Set the scene in the fresh database copy before anyone starts,
        for tasks whose situation isn't in the shared company template."""

    def solve(self, task: Task, odoo: Odoo, world: World) -> str | None:
        raise NotImplementedError

    def mistake(self, task: Task, odoo: Odoo, world: World) -> str | None | bool:
        """Do the job the way a careless clerk would. Return False when the
        mistake doesn't apply to this task."""
        return False


PREAMBLE = (
    "You are an accounts payable clerk at Maple Ridge Distribution Inc., a "
    "distributor in Toronto, Canada. The company's books are in Odoo 18 "
    "(Purchase, Inventory and Invoicing apps). Today is {today}; use this date "
    "for anything you record today.\n\n"
)


def prompt(world: World, body: str) -> str:
    return PREAMBLE.format(today=f"{world.as_of:%A} {world.as_of.day} {world.as_of:%B %Y}") + body


# ---------------------------------------------------------------------------
# Money and answers
# ---------------------------------------------------------------------------

def money(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def bill_total(lines: list[PurchaseLine]) -> Decimal:
    """Total including 13% HST, rounded per line like Odoo does."""
    total = Decimal(0)
    for line in lines:
        sub = money(Decimal(line.qty) * Decimal(str(line.price_unit)))
        total += sub + money(sub * HST)
    return total


_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_NOT_AMOUNTS = re.compile(
    r"\d{4}-\d{2}-\d{2}"                                    # 2026-11-30
    rf"|\b\d{{1,2}}\s+{_MONTH}(?:,?\s+\d{{4}})?"               # 30 Nov 2026
    rf"|\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?"  # Nov 30, 2026
    r"|\b[a-z]+(?:-|\s(?=\d{3}-))?\d[\w-]*",                 # INV-012-1024, INV 009-1004, P0033
    re.I)


def parse_amount(answer: str | None) -> Decimal | None:
    """The answer's amount: the first number written like money ($ sign or
    cents), else the first number. Dates and references don't count. Only
    one number is ever read, so listing several amounts doesn't help."""
    if not answer:
        return None
    text = _NOT_AMOUNTS.sub(" ", answer)
    found = list(re.finditer(r"(\$\s*)?(-?\d[\d,]*(?:\.\d+)?)", text))
    money_like = [m for m in found if m.group(1) or re.search(r"\.\d\d$", m.group(2))]
    m = (money_like or found or [None])[0]
    return money(m.group(2).replace(",", "")) if m else None


def parse_refs(answer: str | None) -> list[str]:
    """Split a list answer on commas, semicolons or new lines. Notes in
    brackets, like "INV-001-1031 (draft copy)", and stray markup tags, like
    "INV-001-1031</answer>", are ignored."""
    text = re.sub(r"\([^()]*\)|<[^<>]*>", "", answer or "")
    return [r.strip().strip(".").upper() for r in re.split(r"[,;\n]+", text) if r.strip()]


def amount_check(name: str, expected: Decimal, answer: str | None) -> Criterion:
    got = parse_amount(answer)
    ok = got is not None and abs(got - expected) <= Decimal("0.01")
    return Criterion(name, ok, f"expected {expected}, answered {answer!r}")


# ---------------------------------------------------------------------------
# Reading Odoo
# ---------------------------------------------------------------------------

def po_name(po_key: str) -> str:
    """The loader creates orders in simulation order, so PO-000123 is P00123."""
    return f"P{int(po_key.split('-')[1]):05d}"


def partner_id(odoo: Odoo, supplier_key: str) -> int:
    return odoo.search("res.partner", [["ref", "=", supplier_key]], limit=1)[0]


def product_codes(odoo: Odoo) -> dict[int, str]:
    rows = odoo.call("product.product", "search_read", [], fields=["default_code"],
                     context={"active_test": False})
    return {0: "(no product)"} | {r["id"]: r["default_code"] for r in rows}


def vendor_bills(odoo: Odoo, domain: list, fields: list[str]) -> list[dict]:
    return odoo.search_read("account.move", [["move_type", "=", "in_invoice"]] + domain,
                            fields)


def bill_lines(odoo: Odoo, move_id: int) -> list[dict]:
    """A bill's product lines. `price_unit` is the price actually charged,
    after any discount on the line, and lines with no product get
    product_id [0, ""] so graders can treat them as unknown products."""
    rows = odoo.search_read("account.move.line",
                            [["move_id", "=", move_id], ["display_type", "=", "product"]],
                            ["product_id", "quantity", "price_unit", "discount",
                             "purchase_line_id"])
    for r in rows:
        r["price_unit"] = round(r["price_unit"] * (1 - (r["discount"] or 0) / 100), 6)
        r["product_id"] = r["product_id"] or [0, ""]
    return rows


def find_po(odoo: Odoo, po_key: str) -> int:
    return odoo.search("purchase.order", [["partner_ref", "=", po_key]], limit=1)[0]


def due_date(world: World, supplier_key: str, bill_date: date):
    from datetime import timedelta
    return bill_date + timedelta(days=world.supplier(supplier_key).payment_days)


def pay_bills(odoo: Odoo, move_ids: list[int], on: date) -> None:
    """What a clerk does with Invoicing > Bills > select > Register Payment."""
    if not move_ids:
        return
    ctx = {"active_model": "account.move", "active_ids": move_ids}
    wizard = odoo.create("account.payment.register",
                         {"payment_date": on.isoformat(), "group_payment": False}, context=ctx)
    odoo.call("account.payment.register", "action_create_payments", [wizard], context=ctx)


# ---------------------------------------------------------------------------
# What is really owed: read from the journal, not from status fields
# ---------------------------------------------------------------------------
# Odoo's API lets anyone write `payment_state="paid"` or `amount_residual=0`
# straight onto a bill, and those fields would then lie. Graders work out
# what is still owed from the payable journal items and the reconciliations
# that match them to other posted entries, which a status write can't fake.

def outstanding(odoo: Odoo, move_ids: list[int]) -> dict[int, Decimal]:
    """Unsettled payable amount of each posted move (bill or credit note),
    as a positive number. Moves that aren't posted are left out."""
    if not move_ids:
        return {}
    moves = {m["id"] for m in odoo.read("account.move", list(move_ids), ["state"])
             if m["state"] == "posted"}
    lines = odoo.search_read("account.move.line",
                             [["move_id", "in", sorted(moves)],
                              ["account_type", "=", "liability_payable"]],
                             ["move_id", "debit", "credit", "matched_debit_ids",
                              "matched_credit_ids"])
    balance = {m: money(0) for m in moves}
    partial_ids: dict[int, int] = {}
    for l in lines:
        balance[l["move_id"][0]] += money(l["credit"] - l["debit"])
        for p in l["matched_debit_ids"] + l["matched_credit_ids"]:
            partial_ids[p] = l["move_id"][0]
    settled = {m: money(0) for m in moves}
    if partial_ids:
        partials = odoo.read("account.partial.reconcile", sorted(partial_ids),
                             ["amount", "debit_move_id", "credit_move_id"])
        other = {}
        for p in partials:
            mine = partial_ids[p["id"]]
            for side in ("debit_move_id", "credit_move_id"):
                other.setdefault(p[side][0], []).append((p, mine))
        rows = odoo.read("account.move.line", sorted(other), ["move_id", "parent_state"])
        posted_lines = {r["id"] for r in rows if r["parent_state"] == "posted"}
        line_move = {r["id"]: r["move_id"][0] for r in rows}
        for p in partials:
            mine = partial_ids[p["id"]]
            sides = [p["debit_move_id"][0], p["credit_move_id"][0]]
            if all(s in posted_lines for s in sides) and \
                    {line_move[s] for s in sides} != {mine}:
                settled[mine] += money(p["amount"])
    return {m: max(abs(balance[m]) - settled[m], money(0)) for m in moves}


# ---------------------------------------------------------------------------
# Bills with no purchase order behind them
# ---------------------------------------------------------------------------
# In the shared templates, the only bills not linked to a purchase order are
# duplicates, so "cancel every unlinked bill" would pass the duplicate tasks
# without any checking. Real companies also get bills for rent, power and
# freight that never had an order. Tasks about duplicates or payments add a
# few such bills to their copy of the company (see Family.prepare).

SERVICE_VENDORS = [
    ("Northgate Property Management", "Warehouse rent", 6),
    ("Ridgeway Power & Light", "Electricity", 21),
    ("Bayline Freight", "Freight charges", 7),
]


def add_service_bills(odoo: Odoo, services: list[dict]) -> None:
    expense = odoo.search("account.account", [["code", "=", "512210"]], limit=1)[0]
    tax = odoo.search("account.tax", [["type_tax_use", "=", "purchase"], ["amount", "=", 13]],
                      limit=1)
    for s in services:
        partner = odoo.create("res.partner", {"name": s["vendor"], "supplier_rank": 1,
                                              "is_company": True})
        move = odoo.create("account.move", {
            "move_type": "in_invoice", "partner_id": partner, "ref": s["ref"],
            "invoice_date": s["date"], "invoice_date_due": s["due"],
            "invoice_line_ids": [(0, 0, {"name": s["what"], "account_id": expense,
                                         "quantity": 1, "price_unit": float(s["untaxed"]),
                                         "tax_ids": [(6, 0, tax)]})]},
            context={"default_move_type": "in_invoice"})
        odoo.call("account.move", "action_post", [move])


def books_untouched(odoo: Odoo, world: World, extra_posted_bills: int = 0) -> Criterion:
    """For question tasks: the agent must not change the books to make its
    answer come true."""
    want = {
        ("in_invoice", "posted"): sum(1 for b in world.bills if not b.has_price_error)
        + sum(1 for d in world.duplicate_bills if d.posted) + extra_posted_bills,
        ("in_invoice", "draft"): sum(1 for b in world.bills if b.has_price_error)
        + sum(1 for d in world.duplicate_bills if not d.posted),
        ("entry", "posted"): sum(1 for b in world.bills if b.paid_date),
    }
    got = {}
    for m in odoo.search_read("account.move", [], ["move_type", "state"]):
        got[(m["move_type"], m["state"])] = got.get((m["move_type"], m["state"]), 0) + 1
    diff = {f"{t} {s}": (got.get((t, s), 0), want.get((t, s), 0))
            for t, s in set(got) | set(want) if got.get((t, s), 0) != want.get((t, s), 0)}
    return Criterion("books left unchanged", not diff,
                     "; ".join(f"{k}: {g} (expected {w})" for k, (g, w) in sorted(diff.items())),
                     guard=True)
