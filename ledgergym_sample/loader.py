"""Replay a simulated `World` into a real Odoo database.

This module runs *inside* Odoo's own Python process (through `odoo shell`),
not over the network. `cli.py` copies the `ledgergym_sample` package into the Odoo
container and pipes a few lines into `odoo shell` that read the world
from its data file and call `load_world(env, world)`. Talking to the ORM directly
skips thousands of XML-RPC round trips, and switching off Odoo's chatter
tracking skips most of the remaining overhead.

Order of operations mirrors real life: company setup, suppliers, products,
then every purchase order in date order with its shipments, bills and
payments, and finally the bills that were keyed in twice. References
(supplier codes, PO numbers, bill refs) are written so graders can find
records later.

Only the standard library and Odoo are available here: do not import
anything outside `ledgergym_sample.world`.
"""

from __future__ import annotations

import sys
import time

from .world import PurchaseOrder, Receipt, SupplierBill, World

# Context keys that stop Odoo writing chatter messages and followers for every
# record. They make loading several times faster and change no accounting.
QUIET = {
    "tracking_disable": True,
    "mail_create_nolog": True,
    "mail_create_nosubscribe": True,
    "mail_notrack": True,
    "mail_auto_subscribe_no_notify": True,
}


def load_world(env, world: World, batch: int = 200, progress: bool = True) -> None:
    env = env(context=dict(env.context, **QUIET))
    setup_company(env, world)
    supplier_ids = load_suppliers(env, world)
    product_ids = load_products(env, world, supplier_ids)
    env.cr.commit()
    load_history(env, world, supplier_ids, product_ids, batch=batch, progress=progress)
    load_duplicates(env, world, supplier_ids, product_ids)
    env.cr.commit()


def setup_company(env, world: World) -> None:
    env.company.write({
        "name": world.company_name,
        "street": "220 Industrial Parkway",
        "city": "Toronto",
        "zip": "M9W 5L1",
        "email": "ap@mapleridge.example",
    })


def load_suppliers(env, world: World) -> dict[str, int]:
    """Create one vendor (res.partner) per supplier, with its payment terms."""
    canada = env.ref("base.ca")
    terms: dict[int, int] = {}
    ids: dict[str, int] = {}
    for s in world.suppliers:
        if s.payment_days not in terms:
            terms[s.payment_days] = env["account.payment.term"].create({
                "name": f"{s.payment_days} days",
                "line_ids": [(0, 0, {"value": "percent", "value_amount": 100,
                                     "nb_days": s.payment_days})],
            }).id
        ids[s.key] = env["res.partner"].create({
            "name": s.name,
            "ref": s.key,
            "is_company": True,
            "supplier_rank": 1,
            "city": s.city,
            "country_id": canada.id,
            "email": f"billing@{s.name.lower().replace(' ', '')}.example",
            "property_supplier_payment_term_id": terms[s.payment_days],
        }).id
    return ids


def load_products(env, world: World, supplier_ids: dict[str, int]) -> dict[str, int]:
    categories: dict[str, int] = {}
    ids: dict[str, int] = {}
    for p in world.products:
        if p.category not in categories:
            categories[p.category] = env["product.category"].create({"name": p.category}).id
        ids[p.key] = env["product.product"].create({
            "name": p.name,
            "default_code": p.key,
            "type": "consu",
            "is_storable": True,
            "purchase_method": "receive",   # bill what arrived, not what was ordered
            "categ_id": categories[p.category],
            "standard_price": p.unit_cost,
            "seller_ids": [(0, 0, {"partner_id": supplier_ids[p.supplier_key],
                                   "price": p.unit_cost,
                                   "delay": world.supplier(p.supplier_key).lead_time_days})],
        }).id
    return ids


def load_history(env, world: World, supplier_ids, product_ids,
                 batch: int = 200, progress: bool = True) -> None:
    """Replay purchase orders stage by stage, a few hundred records per call.

    Odoo spends most of its time in per-call bookkeeping, so handling 200
    orders in one call is far cheaper than 200 calls of one order. Every
    record gets its real-life date explicitly, so the stages don't need to
    run in calendar order: Odoo's books end up the same.
    """
    t0 = time.time()

    def log(stage: str, done: int, total: int) -> None:
        env.cr.commit()
        if progress:
            print(f"  {stage}: {done}/{total} ({time.time() - t0:.0f}s)", file=sys.stderr,
                  flush=True)

    pos = world.purchase_orders
    PO = env["purchase.order"]
    # Creating orders in bulk skips the form's onchange that copies the
    # supplier's payment terms, so pass them explicitly. Without them every
    # bill's due date is wrong.
    terms = {key: env["res.partner"].browse(pid).property_supplier_payment_term_id.id
             for key, pid in supplier_ids.items()}
    order_ids: dict[str, int] = {}

    # 1) Purchase orders, confirmed (this also creates the expected receipts).
    for i in range(0, len(pos), batch):
        chunk = pos[i:i + batch]
        orders = PO.create([_po_values(po, supplier_ids, product_ids, terms) for po in chunk])
        orders.button_confirm()
        for po, order in zip(chunk, orders):
            order.date_approve = f"{po.order_date.isoformat()} 10:00:00"
            order_ids[po.key] = order.id
        log("purchase orders", i + len(chunk), len(pos))

    # 2) Shipments: first every first shipment, then every backorder.
    for round_no in range(max((len(po.receipts) for po in pos), default=0)):
        todo = [(po, po.receipts[round_no]) for po in pos if len(po.receipts) > round_no]
        for i in range(0, len(todo), batch):
            chunk = todo[i:i + batch]
            pickings = env["stock.picking"]
            for po, receipt in chunk:
                pickings |= _prepare_receipt(PO.browse(order_ids[po.key]), po, receipt,
                                             product_ids)
            # skip_backorder: don't open the "create a backorder?" dialog; Odoo
            # keeps whatever didn't arrive on a new, still-open receipt.
            pickings.with_context(skip_backorder=True).button_validate()
            for (_po, receipt), picking in zip(chunk, pickings):
                picking.date_done = f"{receipt.date.isoformat()} 14:00:00"
            log(f"shipments (round {round_no + 1})", i + len(chunk), len(todo))

    # 3) Supplier bills, one per shipment, linked to the order lines.
    bills = [(po, b) for po in pos for b in po.bills]
    bills.sort(key=lambda pb: (pb[1].bill_date, pb[1].ref))
    Move = env["account.move"].with_context(default_move_type="in_invoice")
    move_of: dict[str, int] = {}
    for i in range(0, len(bills), batch):
        chunk = bills[i:i + batch]
        moves = Move.create([_bill_values(PO.browse(order_ids[po.key]), bill, product_ids)
                             for po, bill in chunk])
        for (_po, bill), move in zip(chunk, moves):
            move_of[bill.ref] = move.id
        # Bills with a wrong price stay in draft: an AP clerk would hold them
        # until the price is resolved.
        env["account.move"].concat(*(m for (_po, b), m in zip(chunk, moves)
                                     if not b.has_price_error)).action_post()
        log("bills", i + len(chunk), len(bills))

    # 4) Payments: one bank payment per bill, matched ("reconciled") to it.
    # Creating payments directly is several times faster than Odoo's
    # "Register payment" dialog and books the same entries.
    paid = [bill for _po, bill in bills if bill.paid_date]
    bank = env["account.journal"].search(
        [("type", "=", "bank"), ("company_id", "=", env.company.id)], limit=1)
    Move = env["account.move"]
    for i in range(0, len(paid), batch):
        chunk = paid[i:i + batch]
        moves = Move.browse([move_of[b.ref] for b in chunk])
        payments = env["account.payment"].create([{
            "payment_type": "outbound",
            "partner_type": "supplier",
            "partner_id": move.partner_id.id,
            "amount": move.amount_residual,
            "date": bill.paid_date.isoformat(),
            "journal_id": bank.id,
            "memo": bill.ref,
        } for bill, move in zip(chunk, moves)])
        payments.action_post()
        for move, payment in zip(moves, payments):
            (move.line_ids | payment.move_id.line_ids).filtered(
                lambda l: l.account_id.account_type == "liability_payable" and not l.reconciled
            ).reconcile()
        log("payments", i + len(chunk), len(paid))


def _po_values(po: PurchaseOrder, supplier_ids, product_ids, terms) -> dict:
    planned = f"{po.expected_date.isoformat()} 12:00:00"
    return {
        "partner_id": supplier_ids[po.supplier_key],
        "payment_term_id": terms[po.supplier_key],
        "partner_ref": po.key,
        "date_order": f"{po.order_date.isoformat()} 10:00:00",
        "date_planned": planned,
        "order_line": [(0, 0, {"product_id": product_ids[l.product_key],
                               "product_qty": l.qty, "price_unit": l.price_unit,
                               "date_planned": planned})
                       for l in po.lines],
    }


def _prepare_receipt(order, po: PurchaseOrder, receipt: Receipt, product_ids):
    """Return the order's open receipt with this shipment's quantities filled in."""
    # The open receipt: the original one, or the backorder Odoo created
    # when the previous shipment arrived short.
    picking = order.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))
    picking.ensure_one()
    arrived = {product_ids[l.product_key]: l.qty for l in receipt.lines}
    for move in picking.move_ids:
        qty = arrived.get(move.product_id.id, 0)
        if move.quantity != qty:
            move.quantity = qty
        move.picked = qty > 0
    return picking


def _bill_values(order, bill: SupplierBill, product_ids) -> dict:
    """What `purchase.order.action_create_invoice` would build, but for exactly
    the quantities and prices on the supplier's bill (and never merged with
    other orders from the same supplier)."""
    vals = order._prepare_invoice()
    charged = {product_ids[l.product_key]: l for l in bill.lines}
    for line in order.order_line:
        c = charged.get(line.product_id.id)
        if c is None:
            continue
        line_vals = line._prepare_account_move_line()
        line_vals.update({"quantity": c.qty, "price_unit": c.price_unit})
        vals["invoice_line_ids"].append((0, 0, line_vals))
    vals.update({"ref": bill.ref, "payment_reference": bill.ref,
                 "invoice_date": bill.bill_date.isoformat()})
    return vals


def load_duplicates(env, world: World, supplier_ids, product_ids) -> None:
    """Key the resent bills in by hand, the way a clerk would: no link to the
    purchase order, so Odoo's three-way match can't object. Nothing on the
    record says it is a duplicate: spotting that is the job."""
    if not world.duplicate_bills:
        return
    moves = env["account.move"].create([{
        "move_type": "in_invoice",
        "partner_id": supplier_ids[d.supplier_key],
        "ref": d.ref,
        "invoice_date": d.bill_date.isoformat(),
        "invoice_line_ids": [(0, 0, {"product_id": product_ids[l.product_key],
                                     "quantity": l.qty, "price_unit": l.price_unit})
                             for l in d.lines],
    } for d in world.duplicate_bills])
    env["account.move"].concat(*(m for d, m in zip(world.duplicate_bills, moves)
                                 if d.posted)).action_post()
