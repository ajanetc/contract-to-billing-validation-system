"""Simulated billing-system setup, built from the true terms with planted errors.

Each setup row mirrors one true effective-term segment. About 15% of rows get
exactly one planted error, and a few one-time credits are left out. Every error
is recorded so the Day 3 checks can be scored for recall and precision.
"""
from __future__ import annotations

import random
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from ..dates import add_months
from ..schemas import BillingFrequency, BillingOneTimeItem, BillingSetupRow, PlantedError
from .families import Family

ERROR_RATE = 0.15


def _s(v) -> str:
    return "" if v is None else (v.value if isinstance(v, BillingFrequency) else str(v))


def _candidates(t, fam: Family, first_start) -> list[str]:
    """Error types that make sense for this segment."""
    out = ["quantity_mismatch", "price_mismatch", "frequency_mismatch"]
    if t.discount_percent and (t.discount_end_date is None or t.discount_end_date >= t.start_date):
        out.append("discount_missing")  # only while the discount is still active in this segment
        if t.discount_end_date and t.start_date <= t.discount_end_date < t.end_date:
            out.append("discount_end_mismatch")
    if t.start_date == first_start:
        out.append("start_date_mismatch")
    if t.previous_quantity is not None and (t.previous_quantity != t.quantity or t.previous_unit_price != t.unit_price):
        out += ["amendment_not_reflected"] * 3
    if fam.terminated and t.end_date == fam.windows[-1].end:
        out += ["termination_not_reflected"] * 3
    return out


def _plant(kind: str, row: dict, t, fam: Family, rng: random.Random):
    """Return (field, expected, configured) and mutate row."""
    if kind == "quantity_mismatch":
        q = row["quantity"]
        new = max(1, q + (rng.choice([1, 2]) if q < 5 else rng.choice([5, 10, -5])))
        field, row["quantity"] = "quantity", new if new != q else q + 1
    elif kind == "price_mismatch":
        f = Decimal(rng.choice(["0.9", "1.1", "1.05"]))
        field, row["unit_price"] = "unit_price", (row["unit_price"] * f).quantize(Decimal("0.01"), ROUND_HALF_UP)
    elif kind == "frequency_mismatch":
        field = "billing_frequency"
        row["billing_frequency"] = rng.choice([f for f in BillingFrequency if f != row["billing_frequency"]])
    elif kind == "discount_missing":
        field, row["discount_percent"], row["discount_end_date"] = "discount_percent", Decimal("0"), None
    elif kind == "discount_end_mismatch":
        field, row["discount_end_date"] = "discount_end_date", min(add_months(row["discount_end_date"], 3), row["end_date"])
    elif kind == "start_date_mismatch":
        field = "start_date"
        # relative start written as "N days after the Effective Date": setup used the effective date
        row["start_date"] = fam.order_effective_date if fam.order_effective_date != row["start_date"] \
            else row["start_date"] + timedelta(days=rng.choice([14, 30]))
    elif kind == "amendment_not_reflected":
        if t.previous_quantity != t.quantity:
            field, row["quantity"] = "quantity", t.previous_quantity
        else:
            field, row["unit_price"] = "unit_price", t.previous_unit_price
    elif kind == "termination_not_reflected":
        orig_end = next(d.contract.term_end_date for d in fam.documents if d.contract.document_type.value == "order_form")
        field, row["end_date"] = "end_date", orig_end
    else:
        raise ValueError(kind)
    return field


ROW_ERROR_TYPES = ("quantity_mismatch", "price_mismatch", "frequency_mismatch", "discount_missing",
                   "discount_end_mismatch", "start_date_mismatch", "amendment_not_reflected",
                   "termination_not_reflected")
N_DROPPED_CREDITS = 4


def build_billing_setup(families: list[Family], seed: int):
    """Plant errors round-robin across types so each type is represented."""
    rng = random.Random(seed + 1)
    fam_by_id = {f.family_id: f for f in families}
    ordered = []  # (setup_id, term, family)
    for fam in families:
        for t in fam.terms:  # same order as expected_terms.csv
            ordered.append((f"S{len(ordered) + 1:04d}", t, fam))
    eligible = {k: [] for k in ROW_ERROR_TYPES}
    for sid, t, fam in ordered:
        for k in set(_candidates(t, fam, fam.windows[0].start)):
            eligible[k].append(sid)
    target = round(ERROR_RATE * len(ordered))
    chosen: dict[str, str] = {}
    types = list(ROW_ERROR_TYPES)
    while len(chosen) < target:
        rng.shuffle(types)
        progressed = False
        for k in types:
            pool = [s for s in eligible[k] if s not in chosen]
            if pool and len(chosen) < target:
                chosen[rng.choice(pool)] = k
                progressed = True
        if not progressed:
            break

    rows, errors = [], []
    for sid, t, fam in ordered:
        row = dict(setup_id=sid, family_id=fam.family_id, customer_name=fam.customer_name,
                   sku=t.sku, quantity=t.quantity, unit_price=t.unit_price,
                   discount_percent=t.discount_percent, discount_end_date=t.discount_end_date,
                   start_date=t.start_date, end_date=t.end_date, billing_frequency=t.billing_frequency,
                   currency=t.currency)
        if sid in chosen:
            truth = dict(row)
            field = _plant(chosen[sid], row, t, fam, rng)
            assert row[field] != truth[field], (sid, chosen[sid])
            errors.append((sid, chosen[sid], fam.family_id, t.sku, field, _s(truth[field]), _s(row[field])))
        rows.append(BillingSetupRow(**row))

    credits = [(f.family_id, i) for f in families for i, ev in enumerate(f.one_time) if ev.kind == "credit"]
    dropped = set(rng.sample(credits, min(N_DROPPED_CREDITS, len(credits))))
    items, n = [], 0
    for fam in families:
        for i, ev in enumerate(fam.one_time):
            n += 1
            item_id = f"T{n:04d}"
            if (fam.family_id, i) in dropped:
                errors.append((item_id, "credit_not_applied", fam.family_id, None, "amount", str(-ev.amount), ""))
                continue
            items.append(BillingOneTimeItem(item_id=item_id, family_id=fam.family_id, kind=ev.kind,
                                            amount=ev.amount, charge_date=ev.charge_date,
                                            description=ev.description, currency=fam.currency))
    errors.sort(key=lambda e: e[0])
    planted = [PlantedError(error_id=f"E{i + 1:03d}", target_id=e[0], error_type=e[1], family_id=e[2], sku=e[3],
                            field=e[4], expected=e[5], configured=e[6]) for i, e in enumerate(errors)]
    return rows, items, planted
