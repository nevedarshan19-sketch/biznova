"""Exact GST arithmetic (integer paise) and Indian GST validation helpers.

All tax amounts are rounded half-up at the line/total level in paise; CGST and
SGST are split without losing a paisa. Supports inclusive and exclusive pricing,
intra-state CGST+SGST, inter-state IGST, HSN/SAC and GSTIN validation.
"""
import re
from decimal import Decimal, ROUND_HALF_UP

STATE_CODES = {
    "01": "Jammu & Kashmir", "02": "Himachal Pradesh", "03": "Punjab", "04": "Chandigarh",
    "05": "Uttarakhand", "06": "Haryana", "07": "Delhi", "08": "Rajasthan",
    "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim", "12": "Arunachal Pradesh",
    "13": "Nagaland", "14": "Manipur", "15": "Mizoram", "16": "Tripura",
    "17": "Meghalaya", "18": "Assam", "19": "West Bengal", "20": "Jharkhand",
    "21": "Odisha", "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "26": "Dadra & Nagar Haveli and Daman & Diu", "27": "Maharashtra", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu",
    "34": "Puducherry", "35": "Andaman & Nicobar Islands", "36": "Telangana",
    "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory",
}
GST_RATES_BPS = (0, 25, 300, 500, 1200, 1800, 2800, 4000, 10000)
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
HSN_RE = re.compile(r"^[0-9]{4,8}$")


def valid_state_code(code: str | None) -> bool:
    return bool(code) and code in STATE_CODES


def valid_gstin(gstin: str) -> bool:
    gstin = (gstin or "").strip().upper()
    return bool(GSTIN_RE.fullmatch(gstin)) and gstin[:2] in STATE_CODES


def normalize_hsn(raw: str | None) -> str | None:
    value = (raw or "").strip()
    if not value:
        return None
    if not HSN_RE.fullmatch(value):
        raise ValueError("HSN/SAC must be 4 to 8 digits.")
    return value


def parse_gst_rate_bps(raw) -> int:
    text = str(raw if raw is not None else "").strip()
    if not text:
        return 0
    try:
        value = Decimal(text)
    except Exception:
        raise ValueError("GST rate must be a number such as 18 or 12.5.")
    bps = int((value * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if value < 0 or value > 100 or (value * 100) != bps:
        raise ValueError("GST rate must be between 0 and 100 with up to two decimals.")
    return bps


def _round_div(numerator: int, denominator: int) -> int:
    """Half-up integer division for non-negative numerators."""
    return (int(numerator) * 2 + int(denominator)) // (2 * int(denominator))


def allocate_discount(line_amounts: list[int], discount: int) -> list[int]:
    """Allocate an order discount proportionally with exact paise conservation."""
    total = sum(line_amounts)
    if discount <= 0 or total <= 0:
        return [0 for _ in line_amounts]
    if discount > total:
        raise ValueError("Discount cannot exceed the taxable value.")
    raw = [discount * amount / total for amount in line_amounts]
    floors = [int(x) for x in raw]
    remaining = discount - sum(floors)
    order = sorted(range(len(line_amounts)), key=lambda i: (-(raw[i] - floors[i]), i))
    for i in order[:remaining]:
        floors[i] += 1
    return floors


def _split_tax(tax: int, inter_state: bool) -> tuple[int, int, int]:
    if inter_state:
        return 0, 0, tax
    cgst = tax // 2
    sgst = tax - cgst
    return cgst, sgst, 0


def calculate_line(quantity: int, unit_price_paise: int, gst_rate_bps: int,
                   tax_inclusive: bool, inter_state: bool, discount_share_paise: int = 0) -> dict:
    """Return exact line tax components.

    line_total_paise stays quantity * unit price (pre-discount GST-inclusive or
    exclusive amount). For tax-inclusive items the discounted gross is the final
    invoice amount; taxable value is back-calculated and tax is the difference.
    """
    if min(quantity, unit_price_paise, gst_rate_bps, discount_share_paise) < 0:
        raise ValueError("GST line inputs cannot be negative.")
    line_total = quantity * unit_price_paise
    if discount_share_paise > line_total:
        raise ValueError("Line discount cannot exceed line total.")
    after_discount = line_total - discount_share_paise
    if tax_inclusive:
        total = after_discount
        taxable = _round_div(after_discount * 10000, 10000 + gst_rate_bps)
        tax = total - taxable
    else:
        taxable = after_discount
        tax = _round_div(taxable * gst_rate_bps, 10000)
        total = taxable + tax
    cgst, sgst, igst = _split_tax(tax, inter_state)
    return {
        "line_total_paise": line_total,
        "discount_share_paise": discount_share_paise,
        "taxable_paise": taxable,
        "cgst_paise": cgst,
        "sgst_paise": sgst,
        "igst_paise": igst,
        "total_paise": total,
    }


def tax_summary(gstin: str | None, supplier_state: str | None, place_of_supply: str | None):
    """Validate party details and decide intra/inter-state supply."""
    gstin = (gstin or "").strip().upper() or None
    supplier_state = (supplier_state or "27").strip()
    place = (place_of_supply or "").strip() or supplier_state
    if gstin and not valid_gstin(gstin):
        raise ValueError("Enter a valid 15-character GSTIN.")
    if not valid_state_code(supplier_state):
        raise ValueError("Business state code is invalid; update business settings.")
    if not valid_state_code(place):
        raise ValueError("Choose a valid place of supply state code.")
    if gstin and gstin[:2] != place:
        raise ValueError("Place of supply must match the first two digits of the customer GSTIN.")
    return {"gstin": gstin, "place_of_supply": place, "inter_state": supplier_state != place}


def gstin_state(gstin: str | None) -> str | None:
    gstin = (gstin or "").strip().upper()
    return gstin[:2] if valid_gstin(gstin) else None
