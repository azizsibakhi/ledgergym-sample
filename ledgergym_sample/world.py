"""The simulated company's history: suppliers, products, orders, deliveries,
bills and payments. It is read from data/world.json."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Supplier:
    key: str                 # stable id inside the simulation, e.g. "S007"
    name: str
    city: str
    payment_days: int        # payment terms: pay N days after the bill date
    lead_time_days: int      # typical days from order to delivery
    late_rate: float         # chance a delivery arrives late
    bill_error_rate: float   # chance a bill's price doesn't match the order
    partial_rate: float      # chance a delivery arrives short (rest comes later)
    duplicate_rate: float    # chance a bill is sent twice and keyed in twice


@dataclass(frozen=True)
class Product:
    key: str                 # e.g. "P0042"
    name: str
    category: str
    unit_cost: float         # agreed purchase price, CAD
    supplier_key: str        # preferred supplier
    daily_demand: float      # average units sold per day
    reorder_point: int       # order when stock falls to this level
    order_qty: int           # how many to order each time


@dataclass
class PurchaseLine:
    product_key: str
    qty: int
    price_unit: float


@dataclass
class SupplierBill:
    ref: str                 # the supplier's own invoice number
    bill_date: date
    lines: list[PurchaseLine]          # what the supplier actually charged
    has_price_error: bool              # charged price differs from the PO
    paid_date: date | None = None      # None = still open on the as-of date


@dataclass
class Receipt:
    """One shipment arriving at the warehouse. A purchase order usually has
    one; a partial delivery has two (the first, short one and the backorder)."""
    date: date
    lines: list[PurchaseLine]          # quantities that arrived in this shipment
    bill: SupplierBill | None = None   # the supplier bills each shipment separately


@dataclass
class PurchaseOrder:
    key: str                 # e.g. "PO-000123"
    supplier_key: str
    order_date: date
    expected_date: date
    lines: list[PurchaseLine]
    # Filled in by the simulation as the order progresses:
    receipts: list[Receipt] = field(default_factory=list)

    @property
    def qty_received(self) -> dict[str, int]:
        out = {l.product_key: 0 for l in self.lines}
        for r in self.receipts:
            for l in r.lines:
                out[l.product_key] += l.qty
        return out

    @property
    def fully_received(self) -> bool:
        got = self.qty_received
        return all(got[l.product_key] >= l.qty for l in self.lines)

    @property
    def received_date(self) -> date | None:
        """Date the last goods arrived, or None if anything is still to come."""
        return self.receipts[-1].date if self.receipts and self.fully_received else None

    @property
    def is_partial(self) -> bool:
        """The first shipment arrived short."""
        return bool(self.receipts) and (len(self.receipts) > 1 or not self.fully_received)

    @property
    def bills(self) -> list[SupplierBill]:
        return [r.bill for r in self.receipts if r.bill]


@dataclass
class DuplicateBill:
    """A supplier bill that was entered a second time. Suppliers resend
    invoices ("reminder", "copy") and a busy clerk keys them in again, often
    with the reference typed slightly differently. Never linked to the PO."""
    supplier_key: str
    po_key: str              # the order the original bill belongs to
    original_ref: str
    ref: str                 # as typed the second time
    bill_date: date          # the supplier's invoice date (same as the original)
    entered_date: date       # when the copy reached us
    lines: list[PurchaseLine]
    posted: bool             # posted = sitting in payables, waiting to be paid twice


@dataclass
class World:
    seed: int
    company_name: str
    start: date
    as_of: date              # "today" inside the simulation
    suppliers: list[Supplier]
    products: list[Product]
    purchase_orders: list[PurchaseOrder] = field(default_factory=list)
    duplicate_bills: list[DuplicateBill] = field(default_factory=list)
    ending_stock: dict[str, int] = field(default_factory=dict)

    def supplier(self, key: str) -> Supplier:
        return next(s for s in self.suppliers if s.key == key)

    def product(self, key: str) -> Product:
        return next(p for p in self.products if p.key == key)

    @property
    def bills(self) -> list[SupplierBill]:
        return [b for po in self.purchase_orders for b in po.bills]


def read_world(path: Path | None = None) -> World:
    raw = json.loads((path or Path(__file__).parent / "data" / "world.json").read_text())

    def day(x):
        return date.fromisoformat(x) if x else None

    def lines(rows):
        return [PurchaseLine(**r) for r in rows]

    def bill(b):
        return b and SupplierBill(**b | {"bill_date": day(b["bill_date"]),
                                         "paid_date": day(b["paid_date"]),
                                         "lines": lines(b["lines"])})

    return World(**raw | {
        "start": day(raw["start"]), "as_of": day(raw["as_of"]),
        "suppliers": [Supplier(**s) for s in raw["suppliers"]],
        "products": [Product(**p) for p in raw["products"]],
        "purchase_orders": [PurchaseOrder(**po | {
            "order_date": day(po["order_date"]), "expected_date": day(po["expected_date"]),
            "lines": lines(po["lines"]),
            "receipts": [Receipt(day(r["date"]), lines(r["lines"]), bill(r["bill"]))
                         for r in po["receipts"]]}) for po in raw["purchase_orders"]],
        "duplicate_bills": [DuplicateBill(**d | {
            "bill_date": day(d["bill_date"]), "entered_date": day(d["entered_date"]),
            "lines": lines(d["lines"])}) for d in raw["duplicate_bills"]],
    })
