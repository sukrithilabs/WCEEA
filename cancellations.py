"""Cancellation terms and the Academy credit-note template."""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import re

from invoice import InvoiceError, render, worksheet_text

CREDIT_ROUTE = re.compile(r"/credit-note/([a-f0-9]{32})(?:/(email))?")
REQUEST = re.compile(r"\b(?:cancel (?:my|the|this)|(?:i want|i need|i'd like|i would like) to cancel|can i cancel)\b", re.I)
CONFIRM = re.compile(r"(?:yes[ ,]+)?(?:please )?confirm (?:my |the )?cancellation[.!]?", re.I)
DECLINE = re.compile(r"(?:keep (?:my|the) (?:place|booking|enrolment)|(?:no[ ,]+)?(?:please )?(?:do not|don't|don’t) cancel)[.!]?", re.I)
SHOW = re.compile(r"(?:please )?show (?:my|the) (?:credit note|cancellation)(?: for INV-\d{4}-\d+)?[.!?]?", re.I)


@dataclass(frozen=True)
class CreditNote:
    workbook: bytes
    recipient: str
    body: str


def terms(pages):
    for page in pages:
        if "Terms_and_Conditions" not in page.document:
            continue
        section = re.search(r"3\. Cancellation and refunds(.+?)4\. Changing your class", page.text, re.S)
        if section:
            limit = re.search(r"Accounts pays refunds within (\d+) days", section[1])
            if limit and "before the first day" in section[1] and "on or after the first day" in section[1]:
                return int(limit[1]), (f"{page.document}, p. {page.page}",)
    return None


def build(kit, invoice, number, requested, on, reason, received, refund_days):
    cells = worksheet_text(invoice["workbook"])
    try:
        code, title = cells["A14"].split(" ", 1)
        class_dates = cells["A15"].removeprefix("Class: ").split(" | ", 1)[0]
        email = cells["A11"]
        if "@" not in email:
            raise ValueError
        fields = {
            "CREDIT_NOTE_NO": number, "CREDIT_NOTE_DATE": on.strftime("%d %b %Y"),
            "INVOICE_NO": invoice["number"], "INVOICE_DATE": cells["E9"],
            "LEARNER_NAME": cells["A9"], "NRIC_MASKED": cells["A10"].removeprefix("NRIC/FIN: "),
            "EMAIL": email, "COURSE_CODE": code, "COURSE_TITLE": title, "CLASS_DATES": class_dates,
            "REASON": reason, "REQUEST_DATE": requested.strftime("%d %b %Y"),
            "DAYS_BEFORE": str((date.fromisoformat(invoice["start_date"]) - requested).days),
            "CREDIT_AMOUNT": f"{Decimal(invoice['nett']):.2f}",
            "PAYNOW_RECEIVED": f"{received:.2f}", "REFUND_AMOUNT": f"{received:.2f}",
        }
    except (KeyError, ValueError) as problem:
        raise InvoiceError("The saved invoice is missing details needed to prepare the credit note.") from problem
    text = f"Your enrolment for {code} {title} on {class_dates} is cancelled."
    if received:
        text += f" Accounts handles the PayNow refund of S${received:,.2f} within {refund_days} days."
    else:
        text += " There is no PayNow amount to refund."
    if Decimal(invoice["sfc"]):
        text += " If you submitted a SkillsFuture Credit claim, cancel it on MySkillsFuture."
    return CreditNote(render(kit / "templates" / "CADC_Credit_Note_Template.xlsx", fields), email, text)
