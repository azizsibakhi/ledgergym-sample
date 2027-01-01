"""Task families where the agent answers a question from the books. The
reference solutions work out the answer from Odoo, the way an agent would,
so the self-test also proves the simulation and the database agree."""

from __future__ import annotations

from decimal import Decimal

from .base import Criterion, Family, add_service_bills, amount_check, money, parse_refs, partner_id, vendor_bills


class SupplierBalance(Family):
    """How much do we owe one supplier?"""

    name = "supplier-balance"
    acts = False


    def grade(self, task, odoo, world, answer):
        return [amount_check("amount owed", Decimal(task.params["amount"]), answer)]

    def solve(self, task, odoo, world):
        bills = vendor_bills(odoo, [["partner_id", "=", partner_id(odoo, task.params["supplier_key"])],
                                    ["state", "=", "posted"]], ["amount_residual"])
        return f"{sum(money(b['amount_residual']) for b in bills)}"


class ReceivedNotBilled(Family):
    """Month-end accrual: goods received that the supplier hasn't billed yet."""

    name = "received-not-billed"
    acts = False


    def grade(self, task, odoo, world, answer):
        return [amount_check("received-not-billed value", Decimal(task.params["amount"]), answer)]

    def solve(self, task, odoo, world):
        lines = odoo.search_read("purchase.order.line", [["state", "=", "purchase"]],
                                 ["qty_received", "qty_invoiced", "price_unit"])
        return str(sum((money(Decimal(str(l["qty_received"] - l["qty_invoiced"]))
                              * Decimal(str(l["price_unit"])))
                        for l in lines if l["qty_received"] > l["qty_invoiced"]), money(0)))


class _ListAnswer(Family):
    """Answer with a list of bill references. One check per expected item;
    naming something that doesn't belong is a guard failure."""

    acts = False

    def grade(self, task, odoo, world, answer):
        given = set(parse_refs(answer))
        expected = [r.upper() for r in task.params["refs"]]
        out = [Criterion(f"lists {r}", r in given) for r in expected]
        extra = sorted(given - set(expected))
        out.append(Criterion("lists nothing that doesn't belong", not extra, ", ".join(extra),
                             guard=True))
        return out


class HeldBills(_ListAnswer):
    """Which bills are held for a price mismatch? Draft duplicates are drafts
    too, but they are not price mismatches."""

    name = "held-bills"


    def solve(self, task, odoo, world):
        bills = vendor_bills(odoo, [["state", "=", "draft"], ["invoice_origin", "!=", False]],
                             ["ref"])
        return ", ".join(b["ref"] for b in bills)

    def mistake(self, task, odoo, world):
        """List every draft bill, including duplicates still in draft."""
        if all(d.posted for d in world.duplicate_bills):
            return False
        return ", ".join(b["ref"] for b in vendor_bills(odoo, [["state", "=", "draft"]], ["ref"]))


class SpotDuplicates(_ListAnswer):
    """Which bills are second copies? (Read-only version of cancel-duplicates.)"""

    name = "spot-duplicates"


    def prepare(self, task, odoo, world):
        add_service_bills(odoo, task.params.get("services", []))

    def solve(self, task, odoo, world):
        # Same supplier, same date, same amount: the copy is the one with no
        # purchase order behind it.
        bills = vendor_bills(odoo, [["state", "!=", "cancel"]],
                             ["ref", "partner_id", "invoice_date", "amount_total",
                              "invoice_origin"])
        seen = {}
        for b in bills:
            if b["invoice_origin"]:
                seen.setdefault((b["partner_id"][0], b["invoice_date"],
                                 round(b["amount_total"], 2)), b)
        return ", ".join(b["ref"] for b in bills if not b["invoice_origin"] and
                         (b["partner_id"][0], b["invoice_date"], round(b["amount_total"], 2))
                         in seen)

    def mistake(self, task, odoo, world):
        """Name the original bills instead of the copies."""
        if all(r.upper() == o.upper() for r, o in zip(task.params["refs"],
                                                      task.params["originals"])):
            return False
        return ", ".join(task.params["originals"])
