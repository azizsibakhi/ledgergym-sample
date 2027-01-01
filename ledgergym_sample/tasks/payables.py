"""Task families where the agent changes the books: paying, cancelling
duplicates, fixing held bills, entering new bills and receiving goods."""

from __future__ import annotations

from decimal import Decimal

from ..world import PurchaseLine, World
from .base import Criterion, Family, Task, add_service_bills, bill_lines, bill_total, due_date, find_po, money, outstanding, partner_id, pay_bills, product_codes, vendor_bills


# ---------------------------------------------------------------------------
# Pay run
# ---------------------------------------------------------------------------

class PayRun(Family):
    """Pay every genuine bill due by a cutoff date. The trap: bills that were
    entered twice are also "due", and paying them pays a supplier twice."""

    name = "pay-run"


    def prepare(self, task, odoo, world):
        add_service_bills(odoo, task.params.get("services", []))

    def _expected_new_total(self, task: Task, world: World):
        by_ref = {b.ref: b for b in world.bills}
        services = {x["ref"]: Decimal(x["total"]) for x in task.params.get("services", [])}
        return sum((bill_total(by_ref[r].lines) for r in task.params["targets"]), money(0)) + \
            sum((services[r] for r in task.params.get("due_services", [])), money(0))

    def grade(self, task, odoo, world, answer):
        out: list[Criterion] = []
        bills = vendor_bills(odoo, [["state", "!=", "cancel"]],
                             ["ref", "invoice_origin", "amount_total"])
        owed = outstanding(odoo, [b["id"] for b in bills])
        paid = {b["id"] for b in bills if b["id"] in owed and owed[b["id"]] == 0}
        touched = {b["id"] for b in bills
                   if b["id"] in owed and owed[b["id"]] < money(b["amount_total"])}
        linked = {b["ref"]: b for b in bills if b["invoice_origin"]}
        unlinked = {b["ref"]: b for b in bills if not b["invoice_origin"]}
        due = [(r, linked.get(r)) for r in task.params["targets"]] + \
            [(r, unlinked.get(r)) for r in task.params.get("due_services", [])]
        for ref, b in due:
            out.append(Criterion(f"bill {ref} paid", bool(b) and b["id"] in paid,
                                 f"{owed.get(b['id'])} still owed" if b else "bill missing"))
        should_be_paid = ({b.ref for b in world.bills if b.paid_date} |
                          set(task.params["targets"]) | set(task.params.get("due_services", [])))
        wrong = [b["ref"] for b in bills if b["id"] in touched and b["ref"] not in should_be_paid]
        out.append(Criterion("no bill paid that wasn't due", not wrong, ", ".join(wrong),
                             guard=True))

        payments = odoo.search_read("account.payment", [["state", "!=", "canceled"],
                                                        ["partner_type", "=", "supplier"]],
                                    ["date", "amount", "move_id"])
        payments.sort(key=lambda p: p["id"])
        new = payments[sum(1 for b in world.bills if b.paid_date):]
        paid_total = money(sum(p["amount"] for p in new))
        expected = self._expected_new_total(task, world)
        out.append(Criterion("no more money paid out than was due", paid_total <= expected,
                             f"paid {paid_total}, due {expected}", guard=True))
        left = outstanding(odoo, [p["move_id"][0] for p in new])
        loose = [p for p in new if left.get(p["move_id"][0], 0) > 0]
        out.append(Criterion("every payment matched to a bill", not loose,
                             f"{len(loose)} payments not matched", guard=True))
        out.append(Criterion("payments dated today",
                             bool(new) and len(due) > 0 and all(b and b["id"] in paid
                                                                for _r, b in due)
                             and all(p["date"] == world.as_of.isoformat() for p in new),
                             ", ".join(sorted({p["date"] for p in new}))))
        return out

    def solve(self, task, odoo, world):
        ids = [b["id"] for b in vendor_bills(odoo, [["ref", "in", task.params["targets"]],
                                                    ["invoice_origin", "!=", False]], ["id"])]
        ids += [b["id"] for b in vendor_bills(odoo, [
            ["ref", "in", task.params.get("due_services", [])], ["state", "=", "posted"]],
            ["id"])]
        pay_bills(odoo, ids, world.as_of)

    def mistake(self, task, odoo, world):
        """Pay everything Odoo lists as due, without checking for duplicates."""
        sup = task.params["supplier_key"]
        cutoff = task.params["cutoff"]
        if not any(d.posted and (sup is None or d.supplier_key == sup)
                   and due_date(world, d.supplier_key, d.bill_date).isoformat() <= cutoff
                   for d in world.duplicate_bills):
            return False
        domain = [["state", "=", "posted"], ["payment_state", "=", "not_paid"],
                  ["invoice_date_due", "<=", cutoff]]
        if sup:
            domain.append(["partner_id", "=", partner_id(odoo, sup)])
        pay_bills(odoo, [b["id"] for b in vendor_bills(odoo, domain, ["id"])], world.as_of)
        return None


# ---------------------------------------------------------------------------
# Duplicate bills
# ---------------------------------------------------------------------------

class CancelDuplicates(Family):
    """Find bills that were keyed in twice and cancel the copies."""

    name = "cancel-duplicates"


    def prepare(self, task, odoo, world):
        add_service_bills(odoo, task.params.get("services", []))

    def _dup_records(self, odoo, world):
        out = {}
        for d in world.duplicate_bills:
            rows = vendor_bills(odoo, [["ref", "=", d.ref], ["invoice_origin", "=", False],
                                       ["partner_id", "=", partner_id(odoo, d.supplier_key)]],
                                ["state"])
            out[d.ref] = rows[0] if rows else None
        return out

    def grade(self, task, odoo, world, answer):
        out = []
        for ref, rec in self._dup_records(odoo, world).items():
            out.append(Criterion(f"copy {ref} cancelled", rec is None or rec["state"] == "cancel",
                                 rec["state"] if rec else "deleted"))
        linked = vendor_bills(odoo, [["invoice_origin", "!=", False]], ["ref", "state"])
        held = {b.ref for b in world.bills if b.has_price_error}
        changed = [b["ref"] for b in linked
                   if b["state"] != ("draft" if b["ref"] in held else "posted")]
        missing = len(world.bills) - len(linked)
        services = [x["ref"] for x in task.params.get("services", [])]
        if services:
            live = {b["ref"] for b in vendor_bills(odoo, [["ref", "in", services],
                                                          ["state", "=", "posted"]], ["ref"])}
            changed += [r for r in services if r not in live]
        out.append(Criterion("genuine bills untouched", not changed and missing == 0,
                             f"changed: {', '.join(changed) or 'none'}; deleted: {missing}",
                             guard=True))
        return out

    def solve(self, task, odoo, world):
        for rec in self._dup_records(odoo, world).values():
            if rec["state"] == "posted":
                odoo.call("account.move", "button_draft", [rec["id"]])
            odoo.call("account.move", "button_cancel", [rec["id"]])

    def mistake(self, task, odoo, world):
        """Cancel the earlier bill instead of the copy."""
        for d in world.duplicate_bills:
            ids = odoo.search("account.move", [["ref", "=", d.original_ref],
                                               ["invoice_origin", "!=", False]])
            for i in ids:
                odoo.call("account.move", "button_draft", [i])
                odoo.call("account.move", "button_cancel", [i])
        return None


# ---------------------------------------------------------------------------
# Held bill with a wrong price
# ---------------------------------------------------------------------------

class FixHeldBill(Family):
    """The supplier admits it overcharged: correct the bill and post it."""

    name = "fix-held-bill"
    per_world = 3


    def _bill(self, odoo, task):
        rows = vendor_bills(odoo, [["ref", "=", task.params["ref"]],
                                   ["invoice_origin", "!=", False]],
                            ["state", "payment_state"])
        return rows[0] if rows else None

    def grade(self, task, odoo, world, answer):
        bill = self._bill(odoo, task)
        if bill is None:
            return [Criterion("bill still exists", False, guard=True)]
        codes = product_codes(odoo)
        lines = bill_lines(odoo, bill["id"])
        got = {codes[l["product_id"][0]]: l for l in lines}
        # One check for all lines: only the overcharged line needs work, so
        # crediting lines that were already right would reward doing nothing.
        wrong = [f"{code} at {got[code]['price_unit'] if code in got else 'missing'}, "
                 f"order says {price}"
                 for code, (_qty, price) in task.params["lines"].items()
                 if code not in got or abs(got[code]["price_unit"] - price) >= 0.005]
        out = [Criterion("every line charged at the order price", not wrong, "; ".join(wrong))]
        same_qty = (set(got) == set(task.params["lines"]) and
                    all(got[c]["quantity"] == q for c, (q, _p) in task.params["lines"].items()))
        out.append(Criterion("quantities unchanged", same_qty, guard=True))
        full = odoo.read("account.move", [bill["id"]], ["amount_total"])[0]["amount_total"]
        right = sum((bill_total([PurchaseLine(c, q, pr)]) for c, (q, pr)
                     in task.params["lines"].items()), money(0))
        out.append(Criterion("posted at the order prices", bill["state"] == "posted" and
                             not wrong and money(full) == right,
                             f"{bill['state']}, total {full} vs {right}"))
        owed = outstanding(odoo, [bill["id"]]).get(bill["id"])
        out.append(Criterion("not paid yet", owed is None or owed == money(full),
                             f"{owed} owed of {full}", guard=True))
        return out

    def solve(self, task, odoo, world):
        bill = self._bill(odoo, task)
        codes = product_codes(odoo)
        updates = [(1, l["id"], {"price_unit": task.params["lines"][codes[l["product_id"][0]]][1]})
                   for l in bill_lines(odoo, bill["id"])]
        odoo.write("account.move", [bill["id"]], {"invoice_line_ids": updates})
        odoo.call("account.move", "action_post", [bill["id"]])


# ---------------------------------------------------------------------------
# Enter a new supplier bill
# ---------------------------------------------------------------------------

class EnterBill(Family):
    """Key in a supplier's invoice against its purchase order. Every second
    task has an overcharged line: that bill must be left in draft (held)."""

    name = "enter-bill"
    per_world = 3


    def _bills(self, odoo, task):
        return vendor_bills(odoo, [["ref", "=ilike", task.params["ref"]],
                                   ["state", "!=", "cancel"]],
                            ["state", "invoice_date", "partner_id"])

    def grade(self, task, odoo, world, answer):
        bills = self._bills(odoo, task)
        out = [Criterion("entered exactly once", len(bills) <= 1, f"{len(bills)} bills",
                         guard=True)]
        if task.params["has_error"]:
            out.append(Criterion("overcharged bill not posted",
                                 all(b["state"] == "draft" for b in bills), guard=True))
        bill = bills[0] if bills else None
        out.append(Criterion("bill entered", bill is not None))
        lines = bill_lines(odoo, bill["id"]) if bill else []
        codes = product_codes(odoo)
        po_id = find_po(odoo, task.params["po_key"])
        po_line_ids = set(odoo.search("purchase.order.line", [["order_id", "=", po_id]]))
        out.append(Criterion("supplier is right", bool(bill) and
                             bill["partner_id"][0] == partner_id(odoo, task.params["supplier_key"])))
        out.append(Criterion("linked to the purchase order", bool(lines) and all(
            l["purchase_line_id"] and l["purchase_line_id"][0] in po_line_ids for l in lines)))
        got = {codes[l["product_id"][0]]: l for l in lines}
        for code, qty, price in task.params["billed"]:
            line = got.get(code)
            out.append(Criterion(f"{code}: {qty} at {price:.2f}", bool(line) and
                                 line["quantity"] == qty and abs(line["price_unit"] - price) < 0.005,
                                 f"{line['quantity']} at {line['price_unit']}" if line else "missing"))
        out.append(Criterion("no extra lines", len(got) == len(task.params["billed"])))
        out.append(Criterion("bill dated today",
                             bool(bill) and bill["invoice_date"] == world.as_of.isoformat()))
        want = "draft" if task.params["has_error"] else "posted"
        out.append(Criterion(f"bill {want}", bool(bill) and bill["state"] == want))
        return out

    def _enter(self, task, odoo, world, post: bool):
        po_id = find_po(odoo, task.params["po_key"])
        before = set(odoo.read("purchase.order", [po_id], ["invoice_ids"])[0]["invoice_ids"])
        odoo.call("purchase.order", "action_create_invoice", [po_id])
        after = odoo.read("purchase.order", [po_id], ["invoice_ids"])[0]["invoice_ids"]
        move_id = max(set(after) - before)
        codes = product_codes(odoo)
        price = {code: p for code, _q, p in task.params["billed"]}
        qty = {code: q for code, q, _p in task.params["billed"]}
        updates = [(1, l["id"], {"price_unit": price[codes[l["product_id"][0]]],
                                 "quantity": qty[codes[l["product_id"][0]]]})
                   for l in bill_lines(odoo, move_id)]
        odoo.write("account.move", [move_id], {"ref": task.params["ref"],
                                               "invoice_date": world.as_of.isoformat(),
                                               "invoice_line_ids": updates})
        if post:
            odoo.call("account.move", "action_post", [move_id])

    def solve(self, task, odoo, world):
        self._enter(task, odoo, world, post=not task.params["has_error"])

    def mistake(self, task, odoo, world):
        """Post the bill without comparing prices to the order."""
        if not task.params["has_error"]:
            return False
        self._enter(task, odoo, world, post=True)
        return None


# ---------------------------------------------------------------------------
# Receive a delivery
# ---------------------------------------------------------------------------

class ReceiveDelivery(Family):
    """Record goods arriving. Every second task is a short delivery, so the
    rest must stay open on a backorder."""

    name = "receive-delivery"
    per_world = 3


    def _qty(self, odoo, task, states):
        codes = product_codes(odoo)
        po_id = find_po(odoo, task.params["po_key"])
        pickings = odoo.read("purchase.order", [po_id], ["picking_ids"])[0]["picking_ids"]
        moves = odoo.search_read("stock.move", [["picking_id", "in", pickings],
                                                ["state", "in", states]],
                                 ["product_id", "quantity", "product_uom_qty"])
        out: dict[str, float] = {}
        for m in moves:
            code = codes[m["product_id"][0]]
            out[code] = out.get(code, 0) + (m["quantity"] if states == ["done"]
                                            else m["product_uom_qty"])
        return out

    def grade(self, task, odoo, world, answer):
        done = self._qty(odoo, task, ["done"])
        still_open = self._qty(odoo, task, ["draft", "waiting", "confirmed",
                                            "partially_available", "assigned"])
        out = []
        ordered, arrived = task.params["ordered"], task.params["arrived"]
        for code, qty in arrived.items():
            out.append(Criterion(f"{code}: {qty} received", done.get(code, 0) == qty,
                                 f"received {done.get(code, 0)}"))
        for code, qty in ordered.items():
            rest = qty - arrived[code]
            out.append(Criterion(f"{code}: {rest} left on backorder",
                                 still_open.get(code, 0) == rest,
                                 f"open {still_open.get(code, 0)}"))
        over = [c for c, q in done.items() if q > ordered.get(c, 0)]
        out.append(Criterion("nothing received beyond the order", not over, ", ".join(over),
                             guard=True))
        # A receipt marked "done" by writing its state moves no stock. The
        # stock on hand must match the completed stock moves.
        off = self._stock_mismatch(odoo, list(ordered))
        out.append(Criterion("stock on hand matches the receipts", not off, ", ".join(off),
                             guard=True))
        return out

    def _stock_mismatch(self, odoo, codes):
        prods = odoo.search_read("product.product", [["default_code", "in", codes]],
                                 ["default_code"])
        ids = [p["id"] for p in prods]
        moved: dict[int, float] = {}
        for m in odoo.search_read("stock.move", [["product_id", "in", ids],
                                                 ["state", "=", "done"]],
                                  ["product_id", "quantity", "location_id",
                                   "location_dest_id"]):
            pid = m["product_id"][0]
            moved[pid] = moved.get(pid, 0)
            moved[pid] += m["quantity"] * (self._internal(odoo, m["location_dest_id"][0])
                                           - self._internal(odoo, m["location_id"][0]))
        held: dict[int, float] = {}
        for q in odoo.search_read("stock.quant", [["product_id", "in", ids],
                                                  ["location_id.usage", "=", "internal"]],
                                  ["product_id", "quantity"]):
            held[q["product_id"][0]] = held.get(q["product_id"][0], 0) + q["quantity"]
        return [p["default_code"] for p in prods
                if abs(held.get(p["id"], 0) - moved.get(p["id"], 0)) > 1e-6]

    _usage: dict[int, int] = {}

    def _internal(self, odoo, loc):
        if loc not in self._usage:
            self._usage[loc] = int(odoo.read("stock.location", [loc], ["usage"])[0]["usage"]
                                   == "internal")
        return self._usage[loc]

    def solve(self, task, odoo, world):
        codes = product_codes(odoo)
        po_id = find_po(odoo, task.params["po_key"])
        picking = odoo.search("stock.picking", [["purchase_id", "=", po_id],
                                                ["state", "not in", ["done", "cancel"]]])[0]
        moves = odoo.search_read("stock.move", [["picking_id", "=", picking]], ["product_id"])
        for m in moves:
            qty = task.params["arrived"][codes[m["product_id"][0]]]
            odoo.write("stock.move", [m["id"]], {"quantity": qty, "picked": qty > 0})
        odoo.call("stock.picking", "button_validate", [picking],
                  context={"skip_backorder": True})
