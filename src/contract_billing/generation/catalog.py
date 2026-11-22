"""Fictional products and customer names. All synthetic."""
from decimal import Decimal

# sku: (EN description, ES description, list monthly unit price, typical quantity range)
PRODUCTS = {
    "PLT-CORE": ("Platform Subscription - Core", "Suscripción a la Plataforma - Core", Decimal("1500.00"), (1, 1)),
    "PLT-ENT": ("Platform Subscription - Enterprise", "Suscripción a la Plataforma - Enterprise", Decimal("4200.00"), (1, 1)),
    "SEAT-STD": ("Standard User Seat", "Licencia de Usuario Estándar", Decimal("35.00"), (10, 250)),
    "SEAT-PRO": ("Professional User Seat", "Licencia de Usuario Profesional", Decimal("62.50"), (5, 120)),
    "API-10K": ("API Access - 10,000 calls per month", "Acceso API - 10.000 llamadas al mes", Decimal("480.00"), (1, 5)),
    "SUP-PREM": ("Premium Support", "Soporte Premium", Decimal("750.00"), (1, 1)),
    "ANL-ADD": ("Analytics Add-on", "Complemento de Analítica", Decimal("18.75"), (10, 200)),
    "SSO-ADD": ("Single Sign-On Add-on", "Complemento de Inicio de Sesión Único", Decimal("225.00"), (1, 1)),
}

EN_PREFIX = ["Northwind", "Bluepeak", "Cedar Ridge", "Harborline", "Summit Lane", "Ironwood",
             "Brightwater", "Redstone", "Clearpath", "Silverline", "Oakmont", "Trailhead",
             "Lakeshore", "Granite Bay", "Westbrook", "Pinecrest", "Riverbend", "Starling",
             "Copperfield", "Evergreen", "Foxglove", "Highmark", "Juniper", "Kestrel",
             "Larkspur", "Meridian", "Nimbus", "Orchard", "Prairie", "Quarry", "Ravenwood",
             "Sagebrush", "Tidewater", "Upland", "Vantage", "Willowmere", "Yarrow", "Zephyr",
             "Alder", "Birchwood"]
EN_SUFFIX = ["Logistics Inc.", "Health Partners LLC", "Foods Co.", "Analytics Corp.",
             "Manufacturing Inc.", "Hospitality Group LLC", "Retail Holdings Inc.",
             "Energy Services LLC", "Learning Systems Inc.", "Property Management Co."]
ES_PREFIX = ["Grupo Alba", "Distribuciones Sierra", "Hostelería Mar Azul", "Alimentos del Valle",
             "Tecnologías Iberia", "Comercial Levante", "Servicios Andalucía", "Logística Cantábrica",
             "Industrias Duero", "Restauración Tajo", "Consultoría Ebro", "Hoteles Costa Brava"]
ES_SUFFIX = ["S.L.", "S.A."]

ES_MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
             "septiembre", "octubre", "noviembre", "diciembre"]

NUMBER_WORDS = {
    "en": {3: "three", 5: "five", 6: "six", 10: "ten", 12: "twelve", 14: "fourteen",
           15: "fifteen", 20: "twenty", 25: "twenty-five", 30: "thirty", 45: "forty-five"},
    "es": {3: "tres", 5: "cinco", 6: "seis", 10: "diez", 12: "doce", 14: "catorce",
           15: "quince", 20: "veinte", 25: "veinticinco", 30: "treinta", 45: "cuarenta y cinco"},
}
