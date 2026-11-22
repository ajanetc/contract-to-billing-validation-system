"""Generate contract families: an order form plus amendments, renewals and terminations.

The generator tracks the true effective-dated terms itself, independently of any
code that later reads the documents. That keeps the answer key independent of
the Day 3 logic it will be used to test.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from ..billing.schedule import OneTimeEvent, TermWindow
from ..dates import add_months, term_end
from ..schemas import (
    BillingFrequency, ContractDocument, DocumentType, EffectiveTerm, Language,
    LineItem, OneTimeCharge,
)
from .catalog import EN_PREFIX, EN_SUFFIX, ES_PREFIX, ES_SUFFIX, PRODUCTS

LAYOUTS = ("table", "narrative", "fine_print", "multi_page")
DISCOUNTS = (5, 10, 15, 20, 25)


@dataclass
class AmendmentChange:
    kind: str  # "quantity" | "price" | "add_product"
    sku: str
    old_quantity: Optional[int]
    new_quantity: int
    old_price: Optional[Decimal]
    new_price: Decimal


@dataclass
class GeneratedDocument:
    doc_id: str
    family_id: str
    contract: ContractDocument
    layout: str
    date_style: str
    hard_cases: list[str] = field(default_factory=list)
    relative_start_days: Optional[int] = None
    discount_in_words: bool = False
    conflict: Optional[tuple[str, int]] = None  # (sku, stale quantity shown in summary)
    changes: list[AmendmentChange] = field(default_factory=list)


@dataclass
class Family:
    family_id: str
    language: Language
    currency: str
    customer_name: str
    documents: list[GeneratedDocument]
    terms: list[EffectiveTerm]
    windows: list[TermWindow]
    one_time: list[OneTimeEvent]
    order_effective_date: date
    terminated: bool


def _money(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class _Builder:
    def __init__(self, rng: random.Random, idx: int, spanish: bool, used_names: set[str]):
        self.rng = rng
        self.num = idx + 1
        self.family_id = f"F{self.num:03d}"
        self.language = Language.ES if spanish else Language.EN
        self.currency = "EUR" if spanish else "USD"
        self.customer = self._customer(used_names)
        self.docs: list[GeneratedDocument] = []
        self.terms: list[EffectiveTerm] = []  # closed segments
        self.open: dict[str, dict] = {}  # sku -> current segment
        self.windows: list[TermWindow] = []
        self.one_time: list[OneTimeEvent] = []

    # ---------- helpers ----------
    def _customer(self, used: set[str]) -> str:
        r = self.rng
        while True:
            if self.language == Language.ES:
                name = f"{r.choice(ES_PREFIX)} {r.choice(ES_SUFFIX)}"
            else:
                name = f"{r.choice(EN_PREFIX)} {r.choice(EN_SUFFIX)}"
            if name not in used:
                used.add(name)
                return name

    def _date_style(self) -> str:
        if self.language == Language.ES:
            return self.rng.choice(["long", "long", "numeric", "iso"])
        return self.rng.choice(["long", "long", "us_numeric", "day_month", "iso"])

    def _desc(self, sku: str) -> str:
        en, es, *_ = PRODUCTS[sku]
        return es if self.language == Language.ES else en

    def _quantity(self, sku: str) -> int:
        lo, hi = PRODUCTS[sku][3]
        if lo == hi:
            return lo
        return max(lo, round(self.rng.randint(lo, hi) / 5) * 5)

    def _price(self, sku: str) -> Decimal:
        factor = Decimal(str(self.rng.choice(["1", "1", "0.9", "0.95", "1.1"])))
        return _money(PRODUCTS[sku][2] * factor)

    def _pick_skus(self, n: int, exclude: set[str] = frozenset()) -> list[str]:
        pool = [s for s in PRODUCTS if s not in exclude]
        chosen: list[str] = []
        for s in self.rng.sample(pool, len(pool)):
            if s.startswith("PLT-") and any(c.startswith("PLT-") for c in list(chosen) + list(exclude)):
                continue
            chosen.append(s)
            if len(chosen) == n:
                break
        return chosen

    def _close(self, sku: str, end: date) -> dict:
        seg = self.open.pop(sku)
        self.terms.append(EffectiveTerm(**{**seg, "end_date": end}))
        return seg

    def _open(self, **seg) -> None:
        self.open[seg["sku"]] = {"family_id": self.family_id, "customer_name": self.customer,
                                 "currency": self.currency, **seg}

    # ---------- documents ----------
    def order_form(self) -> None:
        r = self.rng
        eff = date(2025, 1, 1) + timedelta(days=r.randint(0, 480))
        roll = r.random()
        eff = eff.replace(day=1) if roll < 0.6 else (eff.replace(day=15) if roll < 0.8 else eff)
        rel_days = r.choice([14, 30, 45]) if r.random() < 0.25 else None
        start = eff + timedelta(days=rel_days or 0)
        months = r.choice([12, 12, 12, 12, 12, 24, 24, 24, 36])
        end = term_end(start, months)
        freq = r.choices(list(BillingFrequency), weights=[4, 3, 3])[0]
        n = r.choices([1, 2, 3], weights=[35, 40, 25])[0]
        discounted = r.random() < 0.45
        lines = []
        for sku in self._pick_skus(n):
            pct, dm = Decimal("0"), None
            if discounted and (n == 1 or r.random() < 0.6):
                pct = Decimal(r.choice(DISCOUNTS))
                dm = r.choice([3, 6, 12, None])
                if dm and dm >= months:
                    dm = None
            lines.append(LineItem(sku=sku, description=self._desc(sku), quantity=self._quantity(sku),
                                  unit_price=self._price(sku), discount_percent=pct, discount_months=dm))
        charges = []
        if r.random() < 0.3:
            charges.append(OneTimeCharge(kind="fee", amount=Decimal(r.choice([750, 1500, 2500, 5000])),
                                         description="Tarifa de implementación" if self.language == Language.ES else "Onboarding fee"))
        if r.random() < 0.2:
            charges.append(OneTimeCharge(kind="credit", amount=Decimal(r.choice([500, 1000, 2500])),
                                         description="Crédito de migración" if self.language == Language.ES else "Migration credit"))
        number = f"OF-{eff.year}-{self.num:04d}"
        doc = ContractDocument(
            document_type=DocumentType.ORDER_FORM, language=self.language, customer_name=self.customer,
            document_number=number, effective_date=eff, service_start_date=start, term_end_date=end,
            billing_frequency=freq, currency=self.currency, line_items=lines, one_time_charges=charges,
        )
        self.order_number, self.term_start, self.term_end_date = number, start, end
        self.frequency, self.order_eff = freq, eff
        self.last_change = start
        for li in lines:
            disc_end = None
            if li.discount_percent:
                disc_end = (add_months(start, li.discount_months) - timedelta(days=1)) if li.discount_months else end
            self._open(sku=li.sku, description=li.description, quantity=li.quantity, unit_price=li.unit_price,
                       discount_percent=li.discount_percent, discount_end_date=disc_end, start_date=start,
                       billing_frequency=freq, source_document=number)
        for c in charges:
            self.one_time.append(OneTimeEvent(c.kind, c.amount, start, c.description))
        self.current_window = dict(term_document=number, start=start, end=end, billing_frequency=freq)
        self._add_doc(doc, rel_days=rel_days)

    def amendment(self, k: int) -> bool:
        r = self.rng
        lo = self.last_change + timedelta(days=60)
        hi = self.term_end_date - timedelta(days=45)
        if lo >= hi:
            return False
        d = lo + timedelta(days=r.randint(0, (hi - lo).days))
        d = d.replace(day=1) if r.random() < 0.6 else d
        if d <= self.last_change:
            return False
        changes: list[AmendmentChange] = []
        skus = list(self.open)
        for _ in range(r.choice([1, 1, 2])):
            kind = r.choices(["quantity", "price", "add_product"], weights=[6, 2, 2])[0]
            available = self._pick_skus(1, exclude=set(self.open) | {c.sku for c in changes})
            if kind == "add_product" and available:
                sku = available[0]
                changes.append(AmendmentChange("add_product", sku, None, self._quantity(sku), None, self._price(sku)))
                continue
            candidates = [s for s in skus if s not in {c.sku for c in changes}]
            if not candidates:
                continue
            sku = r.choice(candidates)
            seg = self.open[sku]
            if kind == "price":
                new_price = _money(seg["unit_price"] * Decimal(str(r.choice(["0.9", "0.95", "1.05", "1.1"]))))
                changes.append(AmendmentChange("price", sku, seg["quantity"], seg["quantity"], seg["unit_price"], new_price))
            else:
                if seg["quantity"] == 1:
                    new_q = r.choice([2, 3])
                else:
                    step = max(5, round(seg["quantity"] * 0.3 / 5) * 5)
                    new_q = seg["quantity"] + r.choice([step, step, -step])
                    new_q = max(5, new_q)
                    if new_q == seg["quantity"]:
                        new_q += 5
                changes.append(AmendmentChange("quantity", sku, seg["quantity"], new_q, seg["unit_price"], seg["unit_price"]))
        if not changes:
            return False
        charges = []
        if r.random() < 0.2:
            charges.append(OneTimeCharge(kind="credit", amount=Decimal(r.choice([250, 400, 1200])),
                                         description="Crédito de servicio" if self.language == Language.ES else "Service credit"))
        number = f"AMD-{self.num:04d}-{k:02d}"
        lines = [LineItem(sku=c.sku, description=self._desc(c.sku), quantity=c.new_quantity, unit_price=c.new_price)
                 for c in changes]
        doc = ContractDocument(
            document_type=DocumentType.AMENDMENT, language=self.language, customer_name=self.customer,
            document_number=number, references_document=self.order_number, effective_date=d,
            currency=self.currency, line_items=lines, one_time_charges=charges,
        )
        for c in changes:
            if c.kind == "add_product":
                self._open(sku=c.sku, description=self._desc(c.sku), quantity=c.new_quantity, unit_price=c.new_price,
                           discount_percent=Decimal("0"), discount_end_date=None, start_date=d,
                           billing_frequency=self.frequency, source_document=number)
            else:
                prev = self._close(c.sku, d - timedelta(days=1))
                self._open(**{**{k2: v for k2, v in prev.items() if k2 not in ("family_id", "customer_name", "currency")},
                              "quantity": c.new_quantity, "unit_price": c.new_price, "start_date": d,
                              "source_document": number, "previous_quantity": prev["quantity"],
                              "previous_unit_price": prev["unit_price"]})
        for ch in charges:
            self.one_time.append(OneTimeEvent(ch.kind, ch.amount, d, ch.description))
        self.last_change = d
        self._add_doc(doc, changes=changes)
        return True

    def termination(self) -> bool:
        r = self.rng
        lo = self.last_change + timedelta(days=30)
        hi = self.term_end_date - timedelta(days=30)
        if lo >= hi:
            return False
        t = lo + timedelta(days=r.randint(0, (hi - lo).days))
        notice = t - timedelta(days=30)
        number = f"TRM-{self.num:04d}-01"
        doc = ContractDocument(
            document_type=DocumentType.TERMINATION, language=self.language, customer_name=self.customer,
            document_number=number, references_document=self.order_number, effective_date=notice,
            currency=self.currency, termination_date=t,
        )
        self.current_window["end"] = t
        for sku in list(self.open):
            self._close(sku, t)
        self._add_doc(doc)
        return True

    def renewal(self) -> None:
        r = self.rng
        start = self.term_end_date + timedelta(days=1)
        end = term_end(start, 12)
        freq = self.frequency if r.random() < 0.7 else r.choice(list(BillingFrequency))
        uplift = Decimal(str(r.choice(["1", "1.03", "1.05", "1.07"])))
        discounted = r.random() < 0.2
        lines = []
        for sku in sorted(self.open):
            seg = self.open[sku]
            pct = Decimal(r.choice(DISCOUNTS)) if discounted else Decimal("0")
            dm = r.choice([3, 6]) if discounted else None
            lines.append(LineItem(sku=sku, description=seg["description"], quantity=seg["quantity"],
                                  unit_price=_money(seg["unit_price"] * uplift), discount_percent=pct, discount_months=dm))
        for sku in list(self.open):
            self._close(sku, self.term_end_date)
        self.windows.append(TermWindow(family_id=self.family_id, currency=self.currency, **self.current_window))
        number = f"RNW-{self.num:04d}-01"
        doc = ContractDocument(
            document_type=DocumentType.RENEWAL, language=self.language, customer_name=self.customer,
            document_number=number, references_document=self.order_number, effective_date=start,
            service_start_date=start, term_end_date=end, billing_frequency=freq, currency=self.currency,
            line_items=lines,
        )
        for li in lines:
            disc_end = (add_months(start, li.discount_months) - timedelta(days=1)) if li.discount_percent else None
            self._open(sku=li.sku, description=li.description, quantity=li.quantity, unit_price=li.unit_price,
                       discount_percent=li.discount_percent, discount_end_date=disc_end, start_date=start,
                       billing_frequency=freq, source_document=number,
                       previous_unit_price=None, previous_quantity=None)
        self.current_window = dict(term_document=number, start=start, end=end, billing_frequency=freq)
        self.term_end_date = end
        self._add_doc(doc)

    def finish(self) -> None:
        for sku in list(self.open):
            self._close(sku, self.current_window["end"])
        self.windows.append(TermWindow(family_id=self.family_id, currency=self.currency, **self.current_window))

    def _add_doc(self, doc: ContractDocument, rel_days=None, changes=()) -> None:
        r = self.rng
        layout = r.choice(LAYOUTS)
        g = GeneratedDocument(doc_id=doc.document_number, family_id=self.family_id, contract=doc,
                              layout=layout, date_style=self._date_style(), relative_start_days=rel_days,
                              changes=list(changes))
        hc = g.hard_cases
        if self.language == Language.ES:
            hc.append("european_number_format")
        if g.date_style in ("numeric", "us_numeric", "day_month"):
            hc.append("numeric_or_alternate_date_format")
        if rel_days:
            hc.append("relative_service_start")
        if len(doc.line_items) > 1:
            hc.append("multiple_products")
        if any(li.discount_percent for li in doc.line_items) and r.random() < 0.6:
            g.discount_in_words = True
            hc.append("discount_in_words")
        if doc.document_type == DocumentType.AMENDMENT and any(c.kind != "add_product" for c in changes):
            hc.append("amendment_states_old_and_new_values")
        if doc.document_type == DocumentType.TERMINATION:
            hc.append("notice_date_vs_termination_date")
        if doc.one_time_charges and doc.line_items:
            hc.append("one_time_next_to_recurring")
        if (doc.document_type in (DocumentType.ORDER_FORM, DocumentType.RENEWAL)
                and layout in ("table", "multi_page") and r.random() < 0.6):
            multi = [li for li in doc.line_items if li.quantity > 5]
            if multi:
                li = r.choice(multi)
                g.conflict = (li.sku, li.quantity + r.choice([5, 10, -5]))
                hc.append("conflicting_summary_value")
        if layout == "fine_print":
            hc.append("terms_in_fine_print")
        if layout == "multi_page":
            hc.append("pricing_on_page_2")
        self.docs.append(g)


def generate_families(seed: int = 20261121, n_families: int = 48, spanish_share: float = 0.17) -> list[Family]:
    rng = random.Random(seed)
    n_spanish = round(n_families * spanish_share)
    spanish_idx = set(rng.sample(range(n_families), n_spanish))
    used: set[str] = set()
    families = []
    for i in range(n_families):
        b = _Builder(rng, i, i in spanish_idx, used)
        b.order_form()
        k = 1
        for _ in range(rng.choices([0, 1, 2], weights=[25, 45, 30])[0]):
            if b.amendment(k):
                k += 1
        roll, terminated = rng.random(), False
        if roll < 0.25:
            terminated = b.termination()
        elif roll < 0.6:
            b.renewal()
        b.finish()
        families.append(Family(
            family_id=b.family_id, language=b.language, currency=b.currency, customer_name=b.customer,
            documents=b.docs, terms=sorted(b.terms, key=lambda t: (t.sku, t.start_date)),
            windows=b.windows, one_time=b.one_time, order_effective_date=b.order_eff, terminated=terminated,
        ))
    return families
