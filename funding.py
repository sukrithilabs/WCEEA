"""Remember declared funding details and estimate costs from Academy documents."""
from decimal import Decimal, ROUND_HALF_UP
import re

from payments import MONEY

AGE = re.compile(r"\b(?:(?:i(?: am|['’]m)|aged|age\s*[:=]?)\s+)([1-9]\d)\b|"
                 r"\b([1-9]\d)\s+(?:years?[- ]old|this year)\b", re.I)


def profile_updates(message):
    updates = {}
    if age := AGE.search(message):
        updates["age"] = int(age[1] or age[2])
    if re.search(r"\b(?:singapore citizen|singaporean)\b", message, re.I):
        updates["residency"] = "SC"
    elif re.search(r"\b(?:permanent resident|PR)\b", message, re.I):
        updates["residency"] = "PR"
    if re.search(r"\bNTUC member\b", message, re.I):
        updates["ntuc"] = not bool(re.search(r"\bnot (?:an? )?NTUC member\b", message, re.I))
    return updates


def screenshot_balances(text):
    if not re.search(r"(?im)^\s*Your SkillsFuture Credit\s*$", text):
        return None
    values = {}
    for label, tier in ((r"base(?: tier)?", "base_credit"), (r"mid[- ]career", "mid_credit")):
        match = re.search(rf"(?im)^[ \t]*SkillsFuture Credit[ \t]+{MONEY}\s*\({label}\)", text)
        if match:
            values[tier] = match[1].replace(",", "")
    return values


def estimate_utap(pages, course, age, paynow):
    if age is None:
        return None
    for page in pages:
        if "Funding_and_Payment" not in page.document or "4. Union Training Assistance" not in page.text:
            continue
        source = " ".join(page.text.split())
        if re.search(rf"\b{re.escape(course)} is not UTAP-eligible", source):
            return None
        rate = re.search(r"UTAP pays (\d+)%", source)
        cap = re.search(rf"Annual cap per calendar year:\s*{MONEY} for members below (\d+),\s*{MONEY}", source)
        if rate and cap:
            limit = Decimal((cap[1] if age < int(cap[2]) else cap[3]).replace(",", ""))
            expected = min(limit, paynow * Decimal(rate[1]) / 100)
            return expected.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), f"{page.document}, p. {page.page}"
    return None
