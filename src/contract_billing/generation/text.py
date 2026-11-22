"""English and Spanish wording and formatting for generated documents."""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from .catalog import ES_MONTHS, NUMBER_WORDS

EN_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
             "September", "October", "November", "December"]


def fmt_date(d: date, style: str, lang: str) -> str:
    if style == "iso":
        return d.isoformat()
    if lang == "es":
        if style == "numeric":
            return f"{d.day:02d}/{d.month:02d}/{d.year}"
        return f"{d.day} de {ES_MONTHS[d.month - 1]} de {d.year}"
    if style == "us_numeric":
        return f"{d.month:02d}/{d.day:02d}/{d.year}"
    if style == "day_month":
        return f"{d.day} {EN_MONTHS[d.month - 1]} {d.year}"
    return f"{EN_MONTHS[d.month - 1]} {d.day}, {d.year}"


def fmt_pct(p: Decimal, lang: str, words: bool = False) -> str:
    n = int(p)
    if words:
        return f"{NUMBER_WORDS[lang][n]} {'por ciento' if lang == 'es' else 'percent'}"
    return f"{n} %" if lang == "es" else f"{n}%"


FREQ = {
    "en": {"monthly": "Monthly", "quarterly": "Quarterly", "annual": "Annually"},
    "es": {"monthly": "Mensual", "quarterly": "Trimestral", "annual": "Anual"},
}

L = {
    "en": dict(
        order_form="ORDER FORM", renewal="RENEWAL ORDER FORM", amendment="AMENDMENT",
        termination="NOTICE OF TERMINATION", vendor="Provider: Ledgerline Software, Inc.",
        customer="Customer", number="Document No.", refs="Amends Order Form No.",
        renews="Renews Order Form No.", terminates="Order Form No.",
        effective="Effective Date", start="Service Start Date", end="Term End Date",
        frequency="Billing Frequency", currency="Currency", key_terms="Key Terms",
        pricing="Pricing Schedule", sku="SKU", desc="Description", qty="Quantity",
        price="Unit Price (per unit / month)", discount="Discount", one_time="One-Time Items",
        item="Item", amount="Amount", none="None", see_terms="See Section 3",
        summary="Order Summary", conflict_clause=("If the Order Summary and the Pricing Schedule differ, "
                                                  "the Pricing Schedule governs."),
        relative="{n} days after the Effective Date",
        months_phrase="for the first {m} months", full_term="for the full term",
        fee="one-time fee", credit="one-time credit",
        sign="Accepted and agreed by the authorized representatives of both parties.",
        unchanged="All other terms of the Order Form remain unchanged.",
        notice_date="Date of Notice", term_date="Termination Date",
        currency_names={"USD": "USD", "EUR": "EUR"},
        boiler=[
            "1. Definitions. Capitalized terms not defined in this document have the meanings given in the Master Subscription Agreement between the parties.",
            "2. Confidentiality. Each party will protect the other party's confidential information with at least reasonable care and will use it only to perform under this agreement.",
            "4. Data Protection. Provider will process Customer data in accordance with the Data Processing Addendum and applicable privacy laws.",
            "5. Warranties. Provider warrants that the services will perform materially as described in the documentation during the subscription term.",
            "6. Limitation of Liability. Except for breaches of confidentiality, neither party's aggregate liability will exceed the fees paid in the twelve months preceding the claim.",
            "7. Governing Law. This agreement is governed by the laws of the State of Delaware, without regard to conflict-of-laws principles.",
            "8. Notices. Notices must be in writing and delivered to the addresses listed in the Master Subscription Agreement.",
        ],
    ),
    "es": dict(
        order_form="FORMULARIO DE PEDIDO", renewal="FORMULARIO DE RENOVACIÓN", amendment="ENMIENDA",
        termination="AVISO DE TERMINACIÓN", vendor="Proveedor: Ledgerline Software, Inc.",
        customer="Cliente", number="Documento n.º", refs="Modifica el Formulario de Pedido n.º",
        renews="Renueva el Formulario de Pedido n.º", terminates="Formulario de Pedido n.º",
        effective="Fecha de Entrada en Vigor", start="Fecha de Inicio del Servicio",
        end="Fecha de Finalización del Plazo", frequency="Frecuencia de Facturación",
        currency="Moneda", key_terms="Condiciones Principales", pricing="Anexo de Precios",
        sku="SKU", desc="Descripción", qty="Cantidad", price="Precio Unitario (por unidad / mes)",
        discount="Descuento", one_time="Conceptos Únicos", item="Concepto", amount="Importe",
        none="Ninguno", see_terms="Ver Cláusula 3", summary="Resumen del Pedido",
        conflict_clause=("En caso de discrepancia entre el Resumen del Pedido y el Anexo de Precios, "
                         "prevalece el Anexo de Precios."),
        relative="{n} días después de la Fecha de Entrada en Vigor",
        months_phrase="durante los primeros {m} meses", full_term="durante todo el plazo",
        fee="cargo único", credit="crédito único",
        sign="Aceptado y acordado por los representantes autorizados de ambas partes.",
        unchanged="Las demás condiciones del Formulario de Pedido permanecen sin cambios.",
        notice_date="Fecha del Aviso", term_date="Fecha de Terminación",
        currency_names={"USD": "USD", "EUR": "EUR"},
        boiler=[
            "1. Definiciones. Los términos en mayúscula no definidos en este documento tienen el significado establecido en el Contrato Marco de Suscripción entre las partes.",
            "2. Confidencialidad. Cada parte protegerá la información confidencial de la otra parte con un cuidado razonable y la utilizará únicamente para cumplir este contrato.",
            "4. Protección de Datos. El Proveedor tratará los datos del Cliente de acuerdo con el Anexo de Tratamiento de Datos y la normativa aplicable.",
            "5. Garantías. El Proveedor garantiza que los servicios funcionarán sustancialmente según la documentación durante el plazo de suscripción.",
            "6. Limitación de Responsabilidad. Salvo incumplimientos de confidencialidad, la responsabilidad total de cada parte no superará los importes pagados en los doce meses anteriores a la reclamación.",
            "7. Ley Aplicable. Este contrato se rige por la legislación española.",
            "8. Notificaciones. Las notificaciones deberán realizarse por escrito a las direcciones indicadas en el Contrato Marco de Suscripción.",
        ],
    ),
}
