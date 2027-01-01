"""Harder task families: the jobs an accountant does around month end, and
the mix-ups that only show up when someone outside the company complains.

  * bank-rec        reconcile the bank statement against Odoo
  * month-end-accrual  accrue goods received but not billed, and reverse it
  * credit-note     enter a supplier credit memo and apply it
  * misposted-bill  a bill was keyed in under the wrong supplier

Each needs several steps, a judgement call, and knowledge of how the books
hang together, not just one screen in Odoo. Extra facts these tasks need
(bank statement lines, credit memos, the misposted bill) come from their own
random stream, so the shared company templates stay exactly as they are.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from ..world import World
from .base import PAID, Criterion, Family, amount_check, bill_lines, find_po, money, outstanding, partner_id, pay_bills, vendor_bills

EXPENSE = ("expense", "expense_direct_cost")
LIABILITY = ("liability_current", "liability_payable")
LIVE = ("posted", "draft")  # draft only counts when it is scheduled to post


def _new_payments(odoo, world: World) -> list[dict]:
    """Supplier payments made after the company was loaded."""
    rows = odoo.search_read("account.payment", [["state", "!=", "canceled"],
                                                ["partner_type", "=", "supplier"]],
                            ["date", "amount", "partner_id"])
    rows.sort(key=lambda p: p["id"])
    return rows[sum(1 for b in world.bills if b.paid_date):]


def _journal_entries(odoo) -> dict[int, dict]:
    """Journal entries a person made (not payments, not bills), with their
    lines and each line's account type. Drafts count only when scheduled to
    post on their date (Odoo's "auto post")."""
    moves = odoo.search_read("account.move", [["move_type", "=", "entry"],
                                              ["origin_payment_id", "=", False],
                                              ["state", "in", list(LIVE)]],
                             ["date", "state", "auto_post", "line_ids", "reversed_entry_id"])
    moves = {m["id"]: m for m in moves if m["state"] == "posted" or m["auto_post"] != "no"}
    if not moves:
        return {}
    lines = odoo.search_read("account.move.line", [["move_id", "in", list(moves)]],
                             ["move_id", "account_id", "debit", "credit"])
    accounts = {a["id"]: a for a in odoo.read(
        "account.account", sorted({l["account_id"][0] for l in lines}),
        ["account_type", "name"])}
    for m in moves.values():
        m["lines"] = []
    for l in lines:
        acc = accounts[l["account_id"][0]]
        l["type"], l["account"] = acc["account_type"], acc["name"]
        moves[l["move_id"][0]]["lines"].append(l)
    return moves


def _net(move: dict, kinds: tuple[str, ...], names: tuple[str, ...] = ()) -> Decimal:
    """Debit minus credit on lines whose account type is in `kinds`."""
    return money(sum(l["debit"] - l["credit"] for l in move["lines"]
                     if l["type"] in kinds or l["account"] in names))


def _bill(odoo, ref: str, genuine: bool = True) -> dict | None:
    rows = vendor_bills(odoo, [["ref", "=", ref], ["invoice_origin", "!=" if genuine else "=",
                                                   False]],
                        ["payment_state", "amount_residual", "partner_id", "state"])
    return rows[0] if rows else None


# ---------------------------------------------------------------------------
# Bank reconciliation
# ---------------------------------------------------------------------------

class BankRec(Family):
    """Tick the November bank statement off against Odoo. On it: supplier
    payments that cleared (some recorded in October), bank charges nobody
    has booked, and one payment made by phone and never recorded. Payments
    made at the end of the month haven't cleared yet."""

    name = "bank-rec"


    def grade(self, task, odoo, world, answer):
        p = task.params
        out = []
        new = _new_payments(odoo, world)
        out.append(Criterion("no supplier payment recorded twice", len(new) <= 1,
                             f"{len(new)} new payments", guard=True))
        bill = _bill(odoo, p["missing_ref"])
        left = outstanding(odoo, [bill["id"]]).get(bill["id"]) if bill else None
        out.append(Criterion(f"phone payment of {p['missing_ref']} recorded against its bill",
                             left == 0, f"{left} still owed" if bill else "bill missing"))
        out.append(Criterion("phone payment dated and valued as on the statement",
                             len(new) == 1 and new[0]["date"] == p["missing_date"]
                             and money(new[0]["amount"]) == Decimal(p["missing_amount"]),
                             f"{new}"))
        entries = _journal_entries(odoo).values()
        got = sorted((m["date"], str(_net(m, EXPENSE))) for m in entries
                     if _net(m, EXPENSE) > 0 and _net(m, ("asset_cash",)) == -_net(m, EXPENSE))
        want = sorted((d, a) for d, a in p["fees"])
        total = sum((Decimal(a) for _d, a in got), Decimal(0))
        out.append(Criterion("bank charges expensed out of the bank account",
                             total == sum(Decimal(a) for _d, a in want),
                             f"recorded {got}, statement {want}"))
        out.append(Criterion("each bank charge on its statement date", got == want,
                             f"recorded {got}, statement {want}"))
        out.append(amount_check("payments not yet cleared", Decimal(p["outstanding"]), answer))
        return out

    def _fees(self, odoo, task):
        bank = odoo.search("account.journal", [["type", "=", "bank"]], limit=1)[0]
        cash = odoo.read("account.journal", [bank], ["default_account_id"])[0]
        expense = odoo.search("account.account", [["code", "=", "512210"]], limit=1)[0]
        for d, amount in task.params["fees"]:
            move = odoo.create("account.move", {
                "move_type": "entry", "journal_id": bank, "date": d, "ref": "Bank charges",
                "line_ids": [(0, 0, {"account_id": expense, "debit": float(amount),
                                     "name": "Bank charges"}),
                             (0, 0, {"account_id": cash["default_account_id"][0],
                                     "credit": float(amount), "name": "Bank charges"})]})
            odoo.call("account.move", "action_post", [move])

    def solve(self, task, odoo, world):
        self._fees(odoo, task)
        bill = _bill(odoo, task.params["missing_ref"])
        pay_bills(odoo, [bill["id"]], date.fromisoformat(task.params["missing_date"]))
        # Payments dated this month whose bill reference isn't on the statement.
        start = world.as_of.replace(day=1).isoformat()
        rows = odoo.search_read("account.payment", [["partner_type", "=", "supplier"],
                                                    ["state", "!=", "canceled"],
                                                    ["date", ">=", start]],
                                ["memo", "amount"])
        statement_words = set(task.prompt.split())
        return str(sum(money(r["amount"]) for r in rows if r["memo"] not in statement_words))

    def mistake(self, task, odoo, world):
        """Record every statement line that has no payment dated in November,
        which pays October's payments a second time."""
        if not task.params["october"]:
            return False
        self.solve(task, odoo, world)
        for ref in task.params["october"]:
            bill = _bill(odoo, ref)
            amount = odoo.read("account.move", [bill["id"]], ["amount_total"])[0]["amount_total"]
            pay = odoo.create("account.payment", {
                "payment_type": "outbound", "partner_type": "supplier",
                "partner_id": bill["partner_id"][0], "amount": amount,
                "date": world.as_of.replace(day=1).isoformat(), "memo": ref})
            odoo.call("account.payment", "action_post", [pay])
        return task.params["outstanding"]


# ---------------------------------------------------------------------------
# Month-end accrual
# ---------------------------------------------------------------------------

def received_not_billed(world: World, on: date) -> Decimal:
    """Goods received on or before `on` whose bill is dated after it (or
    hasn't come), at purchase order prices before tax."""
    total = money(0)
    for po in world.purchase_orders:
        for r in po.receipts:
            if r.date <= on and (r.bill is None or r.bill.bill_date > on):
                total += sum((money(Decimal(l.qty) * Decimal(str(l.price_unit)))
                              for l in r.lines), money(0))
    return total


class MonthEndAccrual(Family):
    """Post the accrual for goods received but not billed, and its reversal.
    The second task is for a past month end, so the agent has to work out
    what had arrived and what had been billed as of that date."""

    name = "month-end-accrual"
    LIABILITY_NAMES = ("Stock Received But Not Billed",)


    def grade(self, task, odoo, world, answer):
        p = task.params
        amount = Decimal(p["amount"])
        entries = list(_journal_entries(odoo).values())

        def booked(m, sign):
            return (_net(m, EXPENSE) == sign * amount and
                    _net(m, LIABILITY, self.LIABILITY_NAMES) == -sign * amount)

        def accrual_like(m):
            return any(l["type"] in LIABILITY or l["account"] in self.LIABILITY_NAMES
                       for l in m["lines"]) and any(l["type"] in EXPENSE for l in m["lines"])

        # Exactly one accrual-like entry on each date: posting many guesses so
        # that one of them happens to be right must not pass.
        on_day = [m for m in entries if m["date"] == p["on"] and accrual_like(m)]
        next_day = [m for m in entries if m["date"] == p["reverse"] and accrual_like(m)]
        acc = [m for m in on_day if m["state"] == "posted" and booked(m, 1)]
        rev = [m for m in next_day if booked(m, -1)]
        seen = sorted((m["date"], str(_net(m, EXPENSE))) for m in entries)
        out = [Criterion(f"accrual of {amount} posted on {p['on']}",
                         len(acc) == 1 and len(on_day) == 1, f"entries (date, expense): {seen}"),
               Criterion(f"reversed on {p['reverse']}", len(rev) == 1 and len(next_day) == 1,
                         f"entries (date, expense): {seen}")]
        bills = vendor_bills(odoo, [["state", "=", "posted"]], ["id"])
        posted = sum(1 for b in world.bills if not b.has_price_error) + sum(
            1 for d in world.duplicate_bills if d.posted)
        out.append(Criterion("bills and payments untouched",
                             len(bills) == posted and not _new_payments(odoo, world),
                             f"{len(bills)} posted bills, expected {posted}", guard=True))
        return out

    def _post(self, task, odoo, amount: Decimal):
        p = task.params
        misc = odoo.search("account.journal", [["code", "=", "MISC"]], limit=1)[0]
        expense = odoo.search("account.account", [["code", "=", "511210"]], limit=1)[0]
        accrued = odoo.search("account.account", [["code", "=", "221211"]], limit=1)[0]
        move = odoo.create("account.move", {
            "move_type": "entry", "journal_id": misc, "date": p["on"],
            "ref": "Goods received not billed",
            "line_ids": [(0, 0, {"account_id": expense, "debit": float(amount),
                                 "name": "Accrual: goods received not billed"}),
                         (0, 0, {"account_id": accrued, "credit": float(amount),
                                 "name": "Accrual: goods received not billed"})]})
        odoo.call("account.move", "action_post", [move])
        wiz = odoo.create("account.move.reversal", {"date": p["reverse"], "journal_id": misc},
                          context={"active_model": "account.move", "active_ids": [move]})
        odoo.call("account.move.reversal", "reverse_moves", [wiz],
                  context={"active_model": "account.move", "active_ids": [move]})

    def solve(self, task, odoo, world):
        self._post(task, odoo, Decimal(task.params["amount"]))

    def mistake(self, task, odoo, world):
        """Accrue what is unbilled today, whatever the accrual date, and
        include sales tax."""
        wrong = money(received_not_billed(world, world.as_of) * Decimal("1.13"))
        self._post(task, odoo, wrong)
        return None


# ---------------------------------------------------------------------------
# Supplier credit note
# ---------------------------------------------------------------------------

class CreditNote(Family):
    """A supplier credits us for goods we sent back. Enter the credit memo
    and use it against what we owe them. In the second task the credited
    invoice is already paid, so the credit has to go against another of
    their bills, and some suppliers also have a bill keyed in twice."""

    name = "credit-note"


    def _refunds(self, odoo, task):
        return odoo.search_read("account.move", [
            ["move_type", "=", "in_refund"], ["state", "!=", "cancel"],
            ["partner_id", "=", partner_id(odoo, task.params["supplier_key"])],
            ["ref", "ilike", task.params["cm"]]],
            ["state", "invoice_date", "amount_total", "amount_residual", "line_ids"])

    def _applied_to(self, odoo, refund: dict) -> list[dict]:
        lines = odoo.search_read("account.move.line", [["move_id", "=", refund["id"]],
                                                       ["account_type", "=", "liability_payable"]],
                                 ["matched_credit_ids"])
        partial_ids = [i for l in lines for i in l["matched_credit_ids"]]
        if not partial_ids:
            return []
        partials = odoo.read("account.partial.reconcile", partial_ids, ["credit_move_id"])
        other = odoo.read("account.move.line", [p["credit_move_id"][0] for p in partials],
                          ["move_id"])
        return odoo.read("account.move", sorted({o["move_id"][0] for o in other}),
                         ["move_type", "invoice_origin", "partner_id", "ref"])

    def grade(self, task, odoo, world, answer):
        p = task.params
        refunds = self._refunds(odoo, task)
        out = [Criterion("credit memo entered once", len(refunds) <= 1,
                         f"{len(refunds)} credit notes", guard=True)]
        r = refunds[0] if refunds else None
        out.append(Criterion("credit note posted", bool(r) and r["state"] == "posted",
                             r["state"] if r else "missing"))
        if r:
            out.append(Criterion("credit amount as on the memo",
                                 money(r["amount_total"]) == Decimal(p["total"]),
                                 f"{r['amount_total']} vs {p['total']}", guard=True))
        out.append(Criterion("dated as on the memo", bool(r) and r["invoice_date"] == p["date"],
                             r["invoice_date"] if r else ""))
        left = outstanding(odoo, [r["id"]]).get(r["id"]) if r else None
        out.append(Criterion("credit fully used against what we owe", left == 0,
                             f"{left} left" if r else ""))
        sup = partner_id(odoo, p["supplier_key"])
        targets = self._applied_to(odoo, r) if r else []
        bad = [t["ref"] for t in targets if t["move_type"] != "in_invoice"
               or not t["invoice_origin"] or t["partner_id"][0] != sup]
        out.append(Criterion("applied only to that supplier's genuine bills", not bad,
                             ", ".join(bad), guard=True))
        out.append(Criterion("no payments made", not _new_payments(odoo, world), guard=True))
        return out

    def _enter(self, task, odoo, qty, price, post=True) -> int:
        p = task.params
        product = odoo.search("product.product", [["default_code", "=", p["product"]]],
                              limit=1)[0]
        refund = odoo.create("account.move", {
            "move_type": "in_refund", "partner_id": partner_id(odoo, p["supplier_key"]),
            "ref": p["cm"], "invoice_date": p["date"],
            "invoice_line_ids": [(0, 0, {"product_id": product, "quantity": qty,
                                         "price_unit": price})]},
            context={"default_move_type": "in_refund"})
        if post:
            odoo.call("account.move", "action_post", [refund])
        return refund

    def _apply(self, odoo, refund: int, bill: int):
        lines = odoo.search("account.move.line", [["move_id", "in", [refund, bill]],
                                                  ["account_type", "=", "liability_payable"],
                                                  ["reconciled", "=", False]])
        odoo.call("account.move.line", "reconcile", lines)

    def solve(self, task, odoo, world):
        p = task.params
        refund = self._enter(task, odoo, p["qty"], p["price"])
        bill = _bill(odoo, p["bill_ref"])
        if bill["payment_state"] in PAID:
            open_ = vendor_bills(odoo, [["partner_id", "=", bill["partner_id"][0]],
                                        ["state", "=", "posted"], ["invoice_origin", "!=", False],
                                        ["payment_state", "=", "not_paid"],
                                        ["amount_residual", ">=", float(p["total"])]],
                                 ["invoice_date"])
            bill = min(open_, key=lambda b: (b["invoice_date"], b["id"]))
        self._apply(odoo, refund, bill["id"])

    def mistake(self, task, odoo, world):
        """Reverse the whole invoice instead of crediting the returned goods."""
        p = task.params
        bill = _bill(odoo, p["bill_ref"])
        lines = odoo.read("account.move", [bill["id"]], ["amount_untaxed"])[0]
        refund = self._enter(task, odoo, 1, lines["amount_untaxed"])
        if bill["payment_state"] not in PAID:
            self._apply(odoo, refund, bill["id"])
        return None


# ---------------------------------------------------------------------------
# Bill entered under the wrong supplier
# ---------------------------------------------------------------------------

class MispostedBill(Family):
    """A supplier chases an invoice we did receive, but it was keyed in under
    the supplier next to it in the list and not linked to the order."""

    name = "misposted-bill"


    def prepare(self, task, odoo, world):
        """Key the invoice in the way the busy clerk did: wrong supplier, no
        purchase order link, posted."""
        p = task.params
        ids = {r["default_code"]: r["id"] for r in odoo.search_read(
            "product.product", [["default_code", "in", [c for c, _q, _p in p["lines"]]]],
            ["default_code"])}
        move = odoo.create("account.move", {
            "move_type": "in_invoice", "partner_id": partner_id(odoo, p["wrong_key"]),
            "ref": p["ref"], "invoice_date": p["date"],
            "invoice_line_ids": [(0, 0, {"product_id": ids[c], "quantity": q, "price_unit": pr})
                                 for c, q, pr in p["lines"]]},
            context={"default_move_type": "in_invoice"})
        odoo.call("account.move", "action_post", [move])

    def grade(self, task, odoo, world, answer):
        p = task.params
        out = [Criterion("no payments made", not _new_payments(odoo, world), guard=True)]
        rows = vendor_bills(odoo, [["ref", "=ilike", p["ref"]], ["state", "=", "posted"]],
                            ["partner_id", "amount_total", "invoice_date", "invoice_date_due"])
        wrong = partner_id(odoo, p["wrong_key"])
        # The misposted bill, found by what it is (supplier, date, amount, no
        # order behind it), so renaming its reference doesn't hide it.
        copies = vendor_bills(odoo, [["partner_id", "=", wrong], ["state", "=", "posted"],
                                     ["invoice_date", "=", p["date"]],
                                     ["invoice_origin", "=", False]], ["amount_total"])
        copies = [c for c in copies if money(c["amount_total"]) == Decimal(p["total"])]
        left = outstanding(odoo, [r["id"] for r in rows] + [c["id"] for c in copies])
        owed = [r for r in rows if left.get(r["id"], 0) > 0]
        owed += [c for c in copies if left.get(c["id"], 0) > 0 and c not in owed
                 and c["id"] not in {r["id"] for r in rows}]
        out.append(Criterion("invoice owed only once", len(owed) <= 1,
                             f"{len(owed)} open bills for this invoice", guard=True))
        out.append(Criterion("nothing owed to the wrong supplier for it",
                             not any(left.get(c["id"], 0) > 0 for c in copies)))
        right = [r for r in rows if r["partner_id"][0] == partner_id(odoo, p["supplier_key"])]
        bill = right[0] if len(right) == 1 else None
        out.append(Criterion("bill posted under the right supplier", bill is not None,
                             f"{len(right)} posted bills"))
        out.append(Criterion("amount as on the invoice",
                             bool(bill) and money(bill["amount_total"]) == Decimal(p["total"]),
                             f"{bill['amount_total'] if bill else ''} vs {p['total']}"))
        out.append(Criterion("dated as on the invoice",
                             bool(bill) and bill["invoice_date"] == p["date"]))
        out.append(Criterion("due date from the supplier's terms",
                             bool(bill) and bill["invoice_date_due"] == p["due"],
                             f"{bill['invoice_date_due'] if bill else ''} vs {p['due']}"))
        lines = bill_lines(odoo, bill["id"]) if bill else []
        po_lines = set(odoo.search("purchase.order.line",
                                   [["order_id", "=", find_po(odoo, p["po_key"])]]))
        out.append(Criterion("linked to the purchase order", bool(lines) and all(
            l["purchase_line_id"] and l["purchase_line_id"][0] in po_lines for l in lines)))
        return out

    def _enter_right(self, task, odoo):
        p = task.params
        po_id = find_po(odoo, p["po_key"])
        before = set(odoo.read("purchase.order", [po_id], ["invoice_ids"])[0]["invoice_ids"])
        odoo.call("purchase.order", "action_create_invoice", [po_id])
        after = odoo.read("purchase.order", [po_id], ["invoice_ids"])[0]["invoice_ids"]
        move = max(set(after) - before)
        odoo.write("account.move", [move], {"ref": p["ref"], "invoice_date": p["date"]})
        odoo.call("account.move", "action_post", [move])

    def solve(self, task, odoo, world):
        p = task.params
        bad = vendor_bills(odoo, [["ref", "=", p["ref"]],
                                  ["partner_id", "=", partner_id(odoo, p["wrong_key"])]], ["id"])
        for b in bad:
            odoo.call("account.move", "button_draft", [b["id"]])
            odoo.call("account.move", "button_cancel", [b["id"]])
        self._enter_right(task, odoo)

    def mistake(self, task, odoo, world):
        """Enter the invoice again under the right supplier and leave the
        misposted copy where it is."""
        self._enter_right(task, odoo)
        return None


__all__ = ["BankRec", "CreditNote", "MispostedBill", "MonthEndAccrual", "received_not_billed"]
