"""Pydantic data formats shared by every stage.

ContractDocument is both the answer-key format and the target format for AI
extraction (Day 2). ExtractedDocument wraps every value with source evidence.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Generic, Literal, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .money import to_money


class DocumentType(str, Enum):
    ORDER_FORM = "order_form"
    AMENDMENT = "amendment"
    RENEWAL = "renewal"
    TERMINATION = "termination"


class Language(str, Enum):
    EN = "en"
    ES = "es"


class BillingFrequency(str, Enum):
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    ANNUAL = "annual"

    @property
    def months(self) -> int:
        return {"monthly": 1, "quarterly": 3, "annual": 12}[self.value]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class LineItem(_Strict):
    """One product line.

    unit_price is per unit per month. On amendments, quantity and unit_price are
    the NEW values from the effective date; discounts are never restated by
    amendments (discount_percent stays 0 there and the prior discount continues).
    """
    sku: str
    description: str
    quantity: int = Field(gt=0)
    unit_price: Decimal
    discount_percent: Decimal = Decimal("0")
    discount_months: Optional[int] = Field(default=None, gt=0)  # None + discount = whole term

    @field_validator("unit_price")
    @classmethod
    def _price(cls, v: Decimal) -> Decimal:
        v = to_money(v)
        if v <= 0:
            raise ValueError("unit_price must be positive")
        return v

    @field_validator("discount_percent")
    @classmethod
    def _disc(cls, v: Decimal) -> Decimal:
        v = Decimal(str(v))
        if not (Decimal("0") <= v < Decimal("100")):
            raise ValueError("discount_percent must be in [0, 100)")
        return v


class OneTimeCharge(_Strict):
    kind: Literal["fee", "credit"]
    amount: Decimal  # always positive; kind gives the sign
    description: str

    @field_validator("amount")
    @classmethod
    def _amount(cls, v: Decimal) -> Decimal:
        v = to_money(v)
        if v <= 0:
            raise ValueError("amount must be positive")
        return v


class ContractDocument(_Strict):
    """Everything billing needs from one contract document."""
    document_type: DocumentType
    language: Language
    customer_name: str
    document_number: str
    references_document: Optional[str] = None  # order form this document modifies
    effective_date: date
    service_start_date: Optional[date] = None  # order forms and renewals
    term_end_date: Optional[date] = None  # order forms and renewals
    billing_frequency: Optional[BillingFrequency] = None
    currency: Literal["USD", "EUR"]
    line_items: list[LineItem] = Field(default_factory=list)
    one_time_charges: list[OneTimeCharge] = Field(default_factory=list)
    termination_date: Optional[date] = None

    @model_validator(mode="after")
    def _by_type(self) -> "ContractDocument":
        t = self.document_type
        if t in (DocumentType.ORDER_FORM, DocumentType.RENEWAL):
            if not (self.service_start_date and self.term_end_date and self.billing_frequency):
                raise ValueError(f"{t.value} needs service start, term end and billing frequency")
            if not self.line_items:
                raise ValueError(f"{t.value} needs at least one line item")
            if self.term_end_date <= self.service_start_date:
                raise ValueError("term_end_date must be after service_start_date")
        if t != DocumentType.ORDER_FORM and not self.references_document:
            raise ValueError(f"{t.value} must reference an order form")
        if t == DocumentType.TERMINATION and not self.termination_date:
            raise ValueError("termination needs termination_date")
        return self


# ---------- Derived records (answer key, billing setup) ----------

class EffectiveTerm(_Strict):
    """One SKU's terms for one date range (inclusive). Built from documents in order."""
    family_id: str
    customer_name: str
    sku: str
    description: str
    quantity: int
    unit_price: Decimal
    discount_percent: Decimal
    discount_end_date: Optional[date]
    start_date: date
    end_date: date
    billing_frequency: BillingFrequency
    currency: str
    source_document: str
    previous_quantity: Optional[int] = None
    previous_unit_price: Optional[Decimal] = None


class ScheduleLine(_Strict):
    """Expected charge for one billing period (recurring per SKU, or a one-time item)."""
    family_id: str
    term_document: str
    period_start: date
    period_end: date
    charge_type: Literal["recurring", "fee", "credit"]
    sku: Optional[str]
    description: str
    amount: Decimal  # credits are negative
    currency: str


class BillingSetupRow(_Strict):
    """How the billing system is configured (may contain planted errors)."""
    setup_id: str
    family_id: str
    customer_name: str
    sku: str
    quantity: int
    unit_price: Decimal
    discount_percent: Decimal
    discount_end_date: Optional[date]
    start_date: date
    end_date: date
    billing_frequency: BillingFrequency
    currency: str


class BillingOneTimeItem(_Strict):
    item_id: str
    family_id: str
    kind: Literal["fee", "credit"]
    amount: Decimal
    charge_date: date
    description: str
    currency: str


class PlantedError(_Strict):
    error_id: str
    error_type: str
    family_id: str
    target_id: str  # setup_id or one-time item_id affected
    sku: Optional[str]
    field: str
    expected: str
    configured: str


# ---------- AI extraction format (used from Day 2) ----------

T = TypeVar("T")


class Evidenced(BaseModel, Generic[T]):
    """An extracted value plus where it came from, so a reviewer can verify it."""
    model_config = ConfigDict(extra="forbid")
    value: T
    quote: str = Field(min_length=1, description="Exact text copied from the document")
    page: int = Field(ge=1)


class ExtractedLineItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: Evidenced[str]
    description: Evidenced[str]
    quantity: Evidenced[int]
    unit_price: Evidenced[Decimal]
    discount_percent: Optional[Evidenced[Decimal]] = None
    discount_months: Optional[Evidenced[int]] = None


class ExtractedOneTimeCharge(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Evidenced[Literal["fee", "credit"]]
    amount: Evidenced[Decimal]
    description: Evidenced[str]


class ExtractedDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_type: Evidenced[DocumentType]
    language: Language
    customer_name: Evidenced[str]
    document_number: Evidenced[str]
    references_document: Optional[Evidenced[str]] = None
    effective_date: Evidenced[date]
    service_start_date: Optional[Evidenced[date]] = None
    relative_service_start_days: Optional[Evidenced[int]] = None
    term_end_date: Optional[Evidenced[date]] = None
    billing_frequency: Optional[Evidenced[BillingFrequency]] = None
    currency: Evidenced[Literal["USD", "EUR"]]
    line_items: list[ExtractedLineItem] = Field(default_factory=list)
    one_time_charges: list[ExtractedOneTimeCharge] = Field(default_factory=list)
    termination_date: Optional[Evidenced[date]] = None

    def to_contract_document(self) -> ContractDocument:
        """Drop evidence and validate as a ContractDocument (raises if inconsistent)."""

        document_type = self.document_type.value

        if document_type in (DocumentType.ORDER_FORM, DocumentType.RENEWAL):
            missing = [
                item.sku.value
                for item in self.line_items
                if item.discount_percent is None
            ]
            if missing:
                raise ValueError(
                    "Cannot convert: discount is unknown for SKU(s): "
                    + ", ".join(missing)
                )

        if document_type == DocumentType.AMENDMENT:
            if any(
                item.discount_percent is not None
                or item.discount_months is not None
                for item in self.line_items
            ):
                raise ValueError(
                    "Amendment discount changes require separate handling."
                )


        v = lambda e: None if e is None else e.value  # noqa: E731
        return ContractDocument(
            document_type=self.document_type.value,
            language=self.language,
            customer_name=self.customer_name.value,
            document_number=self.document_number.value,
            references_document=v(self.references_document),
            effective_date=self.effective_date.value,
            service_start_date=v(self.service_start_date),
            term_end_date=v(self.term_end_date),
            billing_frequency=v(self.billing_frequency),
            currency=self.currency.value,
            line_items=[
                LineItem(
                    sku=li.sku.value, description=li.description.value,
                    quantity=li.quantity.value, unit_price=li.unit_price.value,
                    discount_percent=v(li.discount_percent) or Decimal("0"),
                    discount_months=v(li.discount_months),
                )
                for li in self.line_items
            ],
            one_time_charges=[
                OneTimeCharge(kind=c.kind.value, amount=c.amount.value, description=c.description.value)
                for c in self.one_time_charges
            ],
            termination_date=v(self.termination_date),
        )
