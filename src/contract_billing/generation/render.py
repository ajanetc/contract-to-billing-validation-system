"""Render generated contract documents to PDF with reportlab.

Every value billing needs is written into the PDF from a known display string,
and the page it lands on is recorded. That gives the answer key exact evidence
(quote + page) to grade AI extraction against on Day 2.
"""
from __future__ import annotations

from dataclasses import dataclass
from xml.sax.saxutils import escape

from reportlab import rl_config
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from ..money import format_money
from ..schemas import DocumentType
from .catalog import NUMBER_WORDS
from .families import GeneratedDocument
from .text import FREQ, L, fmt_date, fmt_pct

rl_config.invariant = 1  # byte-identical PDFs for the same input

BASE = ParagraphStyle("base", fontName="Helvetica", fontSize=10, leading=13, spaceAfter=6)
SMALL = ParagraphStyle("small", parent=BASE, fontSize=6.5, leading=8, spaceAfter=3)
CELL = ParagraphStyle("cell", parent=BASE, fontSize=9, leading=11, spaceAfter=0)
HEAD = ParagraphStyle("head", parent=CELL, fontName="Helvetica-Bold")
TITLE = ParagraphStyle("title", parent=BASE, fontName="Helvetica-Bold", fontSize=16, leading=20, spaceAfter=4)
H2 = ParagraphStyle("h2", parent=BASE, fontName="Helvetica-Bold", fontSize=11, leading=14, spaceBefore=8)

FREQ_ADV = {"en": {"monthly": "monthly", "quarterly": "quarterly", "annual": "annually"},
            "es": {"monthly": "mensual", "quarterly": "trimestral", "annual": "anual"}}


@dataclass
class EvidenceSpan:
    field: str
    text: str
    pages: list[int]


# ---------- flowable helpers ----------

def para(parts, style=BASE) -> Paragraph:
    """parts: plain strings and (field_path, display_text) tuples."""
    html, ev = [], []
    for p in parts:
        if isinstance(p, tuple):
            html.append(escape(p[1]))
            ev.append(p)
        else:
            html.append(escape(p))
    f = Paragraph("".join(html), style)
    f._evidence = ev
    return f


def table(rows, widths, header=True) -> Table:
    cells, ev = [], []
    for i, row in enumerate(rows):
        out = []
        for c in row:
            parts = c if isinstance(c, list) else [c]
            p = para(parts, HEAD if (header and i == 0) else CELL)
            ev.extend(p._evidence)
            out.append(p)
        cells.append(out)
    t = Table(cells, colWidths=widths)
    style = [("GRID", (0, 0), (-1, -1), 0.4, colors.grey), ("VALIGN", (0, 0), (-1, -1), "TOP")]
    if header:
        style.append(("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8ECF2")))
    t.setStyle(TableStyle(style))
    t._evidence = ev
    t.spaceAfter = 8
    return t


class _EvidenceDoc(SimpleDocTemplate):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.evidence: dict[tuple[str, str], list[int]] = {}

    def afterFlowable(self, flowable):
        for path, text in getattr(flowable, "_evidence", ()):
            pages = self.evidence.setdefault((path, text), [])
            if self.page not in pages:
                pages.append(self.page)


def _carry_split(cls):
    """Keep evidence attached when reportlab splits a paragraph across pages."""
    orig = cls.split

    def split(self, availWidth, availHeight):
        parts = orig(self, availWidth, availHeight)
        for p in parts:
            p._evidence = getattr(self, "_evidence", [])
        return parts
    cls.split = split


_carry_split(Paragraph)


# ---------- content builders ----------

class _Content:
    def __init__(self, g: GeneratedDocument):
        self.g, self.c = g, g.contract
        self.lang = self.c.language.value
        self.t = L[self.lang]

    def d(self, value):
        return fmt_date(value, self.g.date_style, self.lang)

    def m(self, amount):
        return format_money(amount, self.c.currency, self.lang)

    def units(self, n, of=True):
        en = self.lang == "en"
        w = ("unit" if en else "unidad") if n == 1 else ("units" if en else "unidades")
        return f" {w} {'of' if en else 'de'} " if of else f" {w}"

    def title(self):
        return [("document_type", self.t[self.c.document_type.value])]

    def ref_label(self):
        return {DocumentType.AMENDMENT: self.t["refs"], DocumentType.RENEWAL: self.t["renews"],
                DocumentType.TERMINATION: self.t["terminates"]}.get(self.c.document_type)

    def start_display(self):
        n = self.g.relative_start_days
        if n:
            return self.t["relative"].format(n=NUMBER_WORDS[self.lang][n])
        return self.d(self.c.service_start_date)

    def key_terms(self, include_id=True):
        """(label, value parts) rows for a key-terms table."""
        c, t = self.c, self.t
        rows = []
        if include_id:
            rows += [(t["customer"], [("customer_name", c.customer_name)]),
                     (t["number"], [("document_number", c.document_number)])]
        if c.references_document:
            rows.append((self.ref_label(), [("references_document", c.references_document)]))
        eff_label = t["notice_date"] if c.document_type == DocumentType.TERMINATION else t["effective"]
        rows.append((eff_label, [("effective_date", self.d(c.effective_date))]))
        if c.service_start_date:
            rows.append((t["start"], [("service_start_date", self.start_display())]))
            rows.append((t["end"], [("term_end_date", self.d(c.term_end_date))]))
            rows.append((t["frequency"], [("billing_frequency", FREQ[self.lang][c.billing_frequency.value])]))
        if c.termination_date:
            rows.append((t["term_date"], [("termination_date", self.d(c.termination_date))]))
        rows.append((t["currency"], [("currency", c.currency)]))
        return rows

    def discount_parts(self, i, li, words):
        pct = ("line_items[%d].discount_percent" % i, fmt_pct(li.discount_percent, self.lang, words))
        if li.discount_months:
            months = (f"line_items[{i}].discount_months", self.t["months_phrase"].format(m=li.discount_months))
        else:
            months = self.t["full_term"]
        return pct, months

    # sentences (used by narrative and fine print, and for amendment detail)
    def intro(self):
        c, en = self.c, self.lang == "en"
        if c.document_type == DocumentType.TERMINATION:
            return []
        name = {"order_form": ("this Order Form", "este Formulario de Pedido"),
                "renewal": ("this Renewal Order Form", "este Formulario de Renovación"),
                "amendment": ("this Amendment", "esta Enmienda")}[c.document_type.value][0 if en else 1]
        s = [(f"{name[0].upper()}{name[1:]} is entered into between Ledgerline Software, Inc. (\"Provider\") and "
              if en else f"{name[0].upper()}{name[1:]} se celebra entre Ledgerline Software, Inc. (el \"Proveedor\") y "),
             ("customer_name", c.customer_name),
             (" (\"Customer\") and is effective as of " if en else " (el \"Cliente\") y entra en vigor el "),
             ("effective_date", self.d(c.effective_date)), "."]
        out = [s]
        if c.references_document:
            verb = {"amendment": ("It amends Order Form No. ", "Modifica el Formulario de Pedido n.º "),
                    "renewal": ("It renews Order Form No. ", "Renueva el Formulario de Pedido n.º ")}[c.document_type.value]
            out.append([verb[0 if en else 1], ("references_document", c.references_document), "."])
        if c.service_start_date:
            if self.g.relative_start_days:
                out.append(["The subscription term begins " if en else "El plazo de suscripción comienza ",
                            ("service_start_date", self.start_display()),
                            " and ends on " if en else " y finaliza el ",
                            ("term_end_date", self.d(c.term_end_date)), "."])
            else:
                out.append(["The subscription term begins on " if en else "El plazo de suscripción comienza el ",
                            ("service_start_date", self.start_display()),
                            " and ends on " if en else " y finaliza el ",
                            ("term_end_date", self.d(c.term_end_date)), "."])
            out.append(["Fees are billed " if en else "Los importes se facturan con periodicidad ",
                        ("billing_frequency", FREQ_ADV[self.lang][c.billing_frequency.value]),
                        " in " if en else " en ", ("currency", c.currency), "."])
        else:
            out.append(["All amounts are stated in " if en else "Todos los importes se expresan en ",
                        ("currency", c.currency), "."])
        return out

    def line_sentences(self, words_ok=True):
        c, en, out = self.c, self.lang == "en", []
        if c.document_type == DocumentType.AMENDMENT:
            return self.change_sentences()
        for i, li in enumerate(c.line_items):
            s = ["Customer subscribes to " if en else "El Cliente contrata ",
                 (f"line_items[{i}].quantity", str(li.quantity)), self.units(li.quantity),
                 (f"line_items[{i}].description", li.description), " (", (f"line_items[{i}].sku", li.sku), ") at " if en else ") a ",
                 (f"line_items[{i}].unit_price", self.m(li.unit_price)),
                 " per unit per month" if en else " por unidad al mes"]
            if li.discount_percent:
                pct, months = self.discount_parts(i, li, self.g.discount_in_words and words_ok)
                s += [", less a discount of " if en else ", con un descuento del ", pct, " ", months]
            out.append(s + ["."])
        return out

    def change_sentences(self):
        en, out = self.lang == "en", []
        by_sku = {li.sku: (i, li) for i, li in enumerate(self.c.line_items)}
        for ch in self.g.changes:
            i, li = by_sku[ch.sku]
            sku = [(f"line_items[{i}].description", li.description), " (", (f"line_items[{i}].sku", li.sku), ")"]
            q = (f"line_items[{i}].quantity", str(li.quantity))
            p = (f"line_items[{i}].unit_price", self.m(li.unit_price))
            if ch.kind == "quantity":
                out.append(["The quantity of " if en else "La cantidad de ", *sku,
                            f" changes from {ch.old_quantity} to " if en else f" pasa de {ch.old_quantity} a ", q,
                            self.units(li.quantity, of=False) + (". The unit price remains " if en else ". El precio unitario se mantiene en "),
                            p, " per unit per month." if en else " por unidad al mes."])
            elif ch.kind == "price":
                old = self.m(ch.old_price)
                out.append(["The unit price of " if en else "El precio unitario de ", *sku,
                            f" changes from {old} to " if en else f" pasa de {old} a ", p,
                            " per unit per month for " if en else " por unidad al mes para ", q,
                            self.units(li.quantity, of=False) + "."])
            else:
                out.append(["Customer adds " if en else "El Cliente añade ", q, self.units(li.quantity),
                            *sku, " at " if en else " a ", p, " per unit per month." if en else " por unidad al mes."])
        return out

    def one_time_sentences(self):
        en, out = self.lang == "en", []
        amd = self.c.document_type == DocumentType.AMENDMENT
        when_en = "on the Effective Date of this Amendment" if amd else "on the Service Start Date"
        when_es = "en la Fecha de Entrada en Vigor de esta Enmienda" if amd else "en la Fecha de Inicio del Servicio"
        for j, ch in enumerate(self.c.one_time_charges):
            label = self.t[ch.kind]
            verb = ("is charged" if ch.kind == "fee" else "is applied") if en else ""
            if en:
                out.append([f"A {label} of ", (f"one_time_charges[{j}].amount", self.m(ch.amount)), " (\"",
                            (f"one_time_charges[{j}].description", ch.description), f"\") {verb} {when_en}."])
            else:
                out.append([f"Se aplica un {label} de ", (f"one_time_charges[{j}].amount", self.m(ch.amount)), " (\"",
                            (f"one_time_charges[{j}].description", ch.description), f"\") {when_es}."])
        return out

    def termination_sentences(self):
        c, en = self.c, self.lang == "en"
        return [
            ["By this notice dated " if en else "Mediante este aviso de fecha ", ("effective_date", self.d(c.effective_date)),
             ", " if en else ", ", ("customer_name", c.customer_name),
             " terminates Order Form No. " if en else " da por terminado el Formulario de Pedido n.º ",
             ("references_document", c.references_document), "."],
            ["Services and recurring charges end at the close of " if en else
             "Los servicios y los cargos recurrentes finalizan al cierre del ",
             ("termination_date", self.d(c.termination_date)),
             " (the \"Termination Date\")." if en else " (la \"Fecha de Terminación\")."],
            ["All amounts are stated in " if en else "Todos los importes se expresan en ", ("currency", c.currency), "."],
        ]

    def discount_section(self):
        """Section 3 sentence(s) for discounts written in words (table / multi-page layouts)."""
        en, out = self.lang == "en", []
        for i, li in enumerate(self.c.line_items):
            if li.discount_percent:
                pct, months = self.discount_parts(i, li, True)
                out.append(["3. Discounts. Customer receives a discount of " if en else
                            "3. Descuentos. El Cliente recibe un descuento del ", pct,
                            " on " if en else " sobre ", li.description, f" ({li.sku}) ", months, "."])
        return out

    # tables
    def pricing_table(self):
        t, words = self.t, self.g.discount_in_words
        amd = self.c.document_type == DocumentType.AMENDMENT
        last = ("Change" if self.lang == "en" else "Cambio") if amd else t["discount"]
        rows = [[t["sku"], t["desc"], t["qty"], t["price"], last]]
        by_sku = {c.sku: c for c in self.g.changes}
        for i, li in enumerate(self.c.line_items):
            if amd:
                ch = by_sku[li.sku]
                old_q = f"{ch.old_quantity}{self.units(ch.old_quantity or 0, of=False)}"
                note = {"quantity": (f"Previously {old_q}", f"Antes {old_q}"),
                        "price": (f"Previously {self.m(ch.old_price) if ch.old_price else ''}",
                                  f"Antes {self.m(ch.old_price) if ch.old_price else ''}"),
                        "add_product": ("New product", "Producto nuevo")}[ch.kind][0 if self.lang == "en" else 1]
                last_cell = [note]
            elif not li.discount_percent:
                last_cell = [t["none"]]
            elif words:
                last_cell = [t["see_terms"]]
            else:
                pct, months = self.discount_parts(i, li, False)
                last_cell = [pct, " ", months]
            rows.append([[(f"line_items[{i}].sku", li.sku)], [(f"line_items[{i}].description", li.description)],
                         [(f"line_items[{i}].quantity", str(li.quantity))],
                         [(f"line_items[{i}].unit_price", self.m(li.unit_price))], last_cell])
        return table(rows, [62, 164, 56, 92, 130])

    def one_time_table(self):
        t = self.t
        rows = [[t["item"], t["desc"], t["amount"]]]
        for j, ch in enumerate(self.c.one_time_charges):
            amt = self.m(ch.amount)
            rows.append([t[ch.kind].capitalize(), [(f"one_time_charges[{j}].description", ch.description)],
                         [(f"one_time_charges[{j}].amount", amt)]])
        return table(rows, [130, 230, 120])

    def summary(self):
        """Order summary with a stale quantity (conflict hard case) + the governing clause."""
        sku, stale = self.g.conflict
        items = "; ".join(f"{stale if li.sku == sku else li.quantity}{self.units(stale if li.sku == sku else li.quantity)}{li.description}"
                          for li in self.c.line_items)
        intro = "This order includes: " if self.lang == "en" else "Este pedido incluye: "
        return [para([self.t["summary"]], H2), para([intro, items, "."])]


# ---------- layouts ----------

def _kv(rows):
    return table([[label, value] for label, value in rows], [190, 290], header=False)


def _header(x: _Content, story, show_id=True):
    story.append(para(x.title(), TITLE))
    story.append(para([x.t["vendor"]]))
    if show_id:
        story.append(para([x.t["customer"], ": ", ("customer_name", x.c.customer_name), "   ",
                           x.t["number"], ": ", ("document_number", x.c.document_number)]))


def _commercial_tables(x: _Content, story):
    if x.c.line_items:
        story.append(para([x.t["pricing"]], H2))
        story.append(KeepTogether([x.pricing_table()]))
        if x.c.document_type == DocumentType.AMENDMENT:
            for s in x.change_sentences():
                story.append(para(s))
    if x.c.one_time_charges:
        story.append(para([x.t["one_time"]], H2))
        story.append(KeepTogether([x.one_time_table()]))
    if x.g.conflict:
        story.append(para([x.t["conflict_clause"]]))
    if x.g.discount_in_words:
        for s in x.discount_section():
            story.append(para(s))


def _closing(x: _Content, story, style=BASE):
    if x.c.document_type == DocumentType.AMENDMENT:
        story.append(para([x.t["unchanged"]], style))
    story.append(Spacer(1, 10))
    story.append(para([x.t["sign"]], style))


def layout_table(x: _Content):
    story = []
    story.append(para(x.title(), TITLE))
    story.append(para([x.t["vendor"]]))
    if x.g.conflict:
        story += x.summary()
    story.append(para([x.t["key_terms"]], H2))
    story.append(KeepTogether([_kv(x.key_terms())]))
    _commercial_tables(x, story)
    _closing(x, story)
    return story


def layout_narrative(x: _Content):
    story = []
    _header(x, story, show_id=False)
    story.append(para([x.t["number"], ": ", ("document_number", x.c.document_number)]))
    sentences = (x.termination_sentences() if x.c.document_type == DocumentType.TERMINATION
                 else x.intro() + x.line_sentences() + x.one_time_sentences())
    for s in sentences:
        story.append(para(s))
    _closing(x, story)
    return story


def layout_fine_print(x: _Content):
    story = []
    _header(x, story)
    heading = "3. Commercial Terms." if x.lang == "en" else "3. Condiciones Comerciales."
    sentences = (x.termination_sentences() if x.c.document_type == DocumentType.TERMINATION
                 else x.intro() + x.line_sentences() + x.one_time_sentences())
    clauses = [para([b], SMALL) for b in x.t["boiler"][:2]]
    clauses.append(para([heading], SMALL))
    clauses += [para(s, SMALL) for s in sentences]
    clauses += [para([b], SMALL) for b in x.t["boiler"][2:]]
    story.append(para(["Terms and Conditions" if x.lang == "en" else "Términos y Condiciones"], H2))
    story += clauses
    _closing(x, story, SMALL)
    return story


def layout_multi_page(x: _Content):
    story = []
    _header(x, story)
    if x.g.conflict:
        story += x.summary()
    story.append(para(["General Terms" if x.lang == "en" else "Condiciones Generales"], H2))
    for b in x.t["boiler"]:
        story.append(para([b]))
    story.append(PageBreak())
    story.append(para([x.t["key_terms"]], H2))
    story.append(KeepTogether([_kv(x.key_terms(include_id=False))]))
    _commercial_tables(x, story)
    _closing(x, story)
    return story


LAYOUT_FUNCS = {"table": layout_table, "narrative": layout_narrative,
                "fine_print": layout_fine_print, "multi_page": layout_multi_page}


def render_document(g: GeneratedDocument, path) -> list[EvidenceSpan]:
    """Write the PDF and return evidence spans with candidate pages."""
    x = _Content(g)
    doc = _EvidenceDoc(str(path), pagesize=LETTER, leftMargin=0.75 * inch, rightMargin=0.75 * inch,
                       topMargin=0.75 * inch, bottomMargin=0.75 * inch,
                       title=g.doc_id, author="Ledgerline Software (synthetic)", creator="contract_billing")
    doc.build(LAYOUT_FUNCS[g.layout](x))
    return [EvidenceSpan(f, t, p) for (f, t), p in doc.evidence.items()]
