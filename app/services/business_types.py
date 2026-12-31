"""Business-type catalogue driving terminology, modules, defaults and onboarding.

Only capabilities that actually exist in BizNova are listed in modules or
onboarding steps. No industry-specific batch, expiry, prescription, table or
job-card features are implied.
"""
from app.models.settings import SHOP_CATEGORIES

ALL_MODULES = (
    "catalog", "sales", "purchases", "expenses", "payments",
    "gst", "returns", "reports", "insights", "tally", "shop", "assistant",
)
CORE_MODULES = ("catalog", "sales", "purchases", "expenses", "payments", "reports")
NO_SHOP = tuple(module for module in ALL_MODULES if module != "shop")

_BASE_TERMS = {
    "product": "Product",
    "products": "Products",
    "catalog": "Products",
    "new_product": "New product",
    "add_product": "Add product",
    "sale": "Sale",
    "sales": "Sales",
    "new_sale": "New sale",
    "sale_short": "sale",
    "purchase": "Purchase",
    "purchases": "Purchases",
    "new_purchase": "New purchase",
    "customer": "Customer",
    "customers": "Customers",
    "supplier": "Supplier",
    "suppliers": "Suppliers",
    "stock": "Stock",
    "inventory": "Inventory",
    "return": "Return",
    "returns": "Returns",
}


def _type(code, label, description, category, unit, gst_rate, modules, terms=None, steps=None):
    merged_terms = dict(_BASE_TERMS)
    if terms:
        merged_terms.update(terms)
    return {
        "code": code,
        "label": label,
        "short_label": label.split(" & ")[0],
        "description": description,
        "category": category,
        "default_unit": unit,
        "default_gst_rate": gst_rate,
        "modules": tuple(modules),
        "terms": merged_terms,
        "onboarding_focus": tuple(steps or ()),
    }


BUSINESS_TYPES = {
    "general": _type(
        "general", "Other / General business",
        "A flexible setup with every BizNova module enabled.",
        None, "pc", "0", ALL_MODULES,
        steps=("Add your products or services", "Record your first sale"),
    ),
    "retail_grocery": _type(
        "retail_grocery", "Retail & General Store",
        "Fast billing, stock alerts, UPI/cash payments and GST working papers for a shop or kirana store.",
        "Grocery & General Store", "pc", "0", ALL_MODULES,
        terms={"new_sale": "New sale"},
        steps=("Add your shop items and opening stock", "Record your first counter sale"),
    ),
    "apparel": _type(
        "apparel", "Clothing & Apparel",
        "Catalogue clothing items with SKUs and optional variants, discounts and GST.",
        "Clothing & Apparel", "pc", "5", ALL_MODULES,
        terms={"product": "Item", "products": "Items", "catalog": "Items", "new_product": "New item", "add_product": "Add item"},
        steps=("Add clothing items with size or colour SKUs", "Record your first sale"),
    ),
    "electronics": _type(
        "electronics", "Electronics & Mobiles",
        "Serial-free electronic item catalogue, warranty-ready invoices and payment reconciliation.",
        "Electronics & Mobiles", "pc", "18", ALL_MODULES,
        steps=("Add products with HSN codes and GST rates", "Record your first invoice"),
    ),
    "pharmacy": _type(
        "pharmacy", "Pharmacy & Wellness",
        "Medicines and wellness products with whole-unit stock, HSN/GST and expiry-free ledger records.",
        "Pharmacy & Wellness", "strip", "12", ALL_MODULES,
        terms={"product": "Medicine", "products": "Medicines", "catalog": "Medicines", "new_product": "New medicine", "add_product": "Add medicine"},
        steps=("Add medicines or wellness products with HSN and GST", "Record your first counter sale"),
    ),
    "hardware": _type(
        "hardware", "Hardware & Tools",
        "Stock hardware, tools and building supplies with low-stock alerts and GST invoices.",
        "Hardware & Tools", "pc", "18", ALL_MODULES,
        terms={"product": "Item", "products": "Items", "catalog": "Items", "new_product": "New item", "add_product": "Add item"},
        steps=("Add hardware items and opening stock", "Record your first sale"),
    ),
    "stationery": _type(
        "stationery", "Stationery & Books",
        "Track stationery and books with SKUs, stock thresholds and GST.",
        "Stationery & Books", "pc", "12", ALL_MODULES,
        terms={"product": "Item", "products": "Items", "catalog": "Items", "new_product": "New item", "add_product": "Add item"},
        steps=("Add stationery items and opening stock", "Record your first sale"),
    ),
    "cafe": _type(
        "cafe", "Cafe & Bakery",
        "Menu-style catalogue, quick bills, UPI/cash payments and daily sales reports.",
        "Cafe & Bakery", "pc", "5", ALL_MODULES,
        terms={
            "product": "Menu item", "products": "Menu items", "catalog": "Menu", "new_product": "New menu item",
            "add_product": "Add menu item", "sale": "Bill", "sales": "Bills", "new_sale": "New bill",
            "sale_short": "bill", "customer": "Guest", "customers": "Guests",
        },
        steps=("Build your menu items with prices", "Record your first bill"),
    ),
    "salon": _type(
        "salon", "Salon & Beauty",
        "Service and product billing, payments, expenses and reports without a storefront module.",
        "Salon & Beauty", "service", "18", NO_SHOP,
        terms={
            "product": "Service", "products": "Services", "catalog": "Services", "new_product": "New service",
            "add_product": "Add service", "sale": "Invoice", "sales": "Invoices", "new_sale": "New invoice",
            "sale_short": "invoice", "customer": "Client", "customers": "Clients", "supplier": "Vendor",
        },
        steps=("Add services or retail products you offer", "Record your first client invoice"),
    ),
    "services": _type(
        "services", "Services & Professional",
        "Service catalogue, invoicing, expenses, payments and exports without a storefront module.",
        "Services & Other", "service", "18", NO_SHOP,
        terms={
            "product": "Service", "products": "Services", "catalog": "Services", "new_product": "New service",
            "add_product": "Add service", "sale": "Invoice", "sales": "Invoices", "new_sale": "New invoice",
            "sale_short": "invoice", "customer": "Client", "customers": "Clients", "supplier": "Vendor",
        },
        steps=("Add services you offer", "Record your first client invoice"),
    ),
    "wholesale": _type(
        "wholesale", "Wholesale & Distribution",
        "Bulk stock, dealer pricing, GST invoices, returns and Tally exports without a storefront module.",
        "Wholesale & Distribution", "box", "18", NO_SHOP,
        terms={
            "sale": "Sales invoice", "sales": "Sales invoices", "new_sale": "New sales invoice",
            "customer": "Dealer", "customers": "Dealers", "supplier": "Supplier",
        },
        steps=("Add bulk products and opening stock", "Record your first dealer invoice"),
    ),
    "jewellery": _type(
        "jewellery", "Jewellery & Gifts",
        "Catalogue jewellery and gift items with SKUs, offers and GST billing.",
        "Jewellery & Gifts", "pc", "3", ALL_MODULES,
        terms={"product": "Item", "products": "Items", "catalog": "Items", "new_product": "New item", "add_product": "Add item"},
        steps=("Add jewellery or gift items", "Record your first sale"),
    ),
    "furniture": _type(
        "furniture", "Home & Furniture",
        "Furniture and home product catalogue with stock tracking and GST invoices.",
        "Home & Furniture", "pc", "18", ALL_MODULES,
        terms={"product": "Item", "products": "Items", "catalog": "Items", "new_product": "New item", "add_product": "Add item"},
        steps=("Add furniture items and opening stock", "Record your first sale"),
    ),
    "automobile": _type(
        "automobile", "Automobile & Spares",
        "Spare parts catalogue with stock alerts, invoices and payment reconciliation.",
        "Automobile & Spares", "pc", "18", ALL_MODULES,
        terms={"product": "Part", "products": "Parts", "catalog": "Parts", "new_product": "New part", "add_product": "Add part"},
        steps=("Add spare parts and opening stock", "Record your first sale"),
    ),
}

# Every shop category maps to a specific type (kept aligned with SHOP_CATEGORIES).
CATEGORY_TO_TYPE = {
    item["category"]: code for code, item in BUSINESS_TYPES.items() if item["category"]
}


def choices() -> list[dict]:
    return [BUSINESS_TYPES[code] for code in BUSINESS_TYPES]


def get(code: str | None) -> dict:
    return BUSINESS_TYPES.get(code or "general") or BUSINESS_TYPES["general"]


def valid(code: str | None) -> bool:
    return (code or "") in BUSINESS_TYPES


def category_for(code: str | None) -> str | None:
    return get(code)["category"]


def type_for_category(category: str | None) -> str:
    return CATEGORY_TO_TYPE.get(category or "", "general")


def module_enabled(code: str | None, module: str) -> bool:
    return module in get(code)["modules"]


def terms(code: str | None) -> dict:
    return get(code)["terms"]


def onboarding_steps(code: str | None, *, has_shop_module: bool = True) -> list[dict]:
    info = get(code)
    steps = [
        {"key": "profile", "title": "Confirm business profile", "detail": "Add GSTIN, address and invoice prefix if you use them.", "href": "/settings#business-settings", "action": "Open settings"},
        {"key": "catalog", "title": info["onboarding_focus"][0], "detail": f"Use SKU, unit ({info['default_unit']}) and GST defaults for your business type.", "href": "/products/new", "action": f"Add {info['terms']['product'].lower()}"},
        {"key": "payments", "title": "Set up payment collection", "detail": "Configure UPI details or Razorpay for customer invoice payments.", "href": "/payments/config", "action": "Payment settings"},
        {"key": "sale", "title": info["onboarding_focus"][1], "detail": "Stock, GST and payment status are recorded together.", "href": "/sales/new", "action": info["terms"]["new_sale"]},
    ]
    if has_shop_module and module_enabled(code, "shop"):
        steps.append({"key": "shop", "title": "Personalise your digital shop", "detail": "Upload your logo, storefront and interior photos.", "href": "/shop/onboarding", "action": "Set up shop"})
    return steps


__all__ = [
    "BUSINESS_TYPES", "ALL_MODULES", "CORE_MODULES", "SHOP_CATEGORIES",
    "choices", "get", "valid", "category_for", "type_for_category",
    "module_enabled", "terms", "onboarding_steps", "NO_SHOP", "CATEGORY_TO_TYPE",
]
