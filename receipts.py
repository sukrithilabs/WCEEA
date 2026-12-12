"""Build the Academy receipt and the two simulated enrolment messages."""
from dataclasses import dataclass
from decimal import Decimal
import re

from invoice import InvoiceError, render, worksheet_text

RECEIPT_ROUTE = re.compile(r"/receipt/([a-f0-9]{32})(?:/(emails|joining))?")
RECEIPT_REQUEST = re.compile(
    r"(?:please\s+)?(?:show|download|generate)\s+(?:my|the)\s+receipt(?:\s+for\s+INV-\d{4}-\d+)?[.!?]?", re.I
)


@dataclass(frozen=True)
class ReceiptDocuments:
    workbook: bytes
    joining: bytes
    recipient: str
    receipt_body: str
    confirmation_body: str


def build(kit, invoice, number, history, when):
    paid = [row for row in history if row["result"] in ("MATCHED", "PARTIAL")]
    paynow = [row for row in paid if row["kind"] == "PAYNOW"]
    sfc = next((row for row in paid if row["kind"] == "SFC"), None)
    cells = worksheet_text(invoice["workbook"])
    try:
        code, title = cells["A14"].split(" ", 1)
        class_dates, class_time, _ = cells["A15"].removeprefix("Class: ").split(" | ", 2)
        venue = cells["A16"].removeprefix("Venue: ")
        email = cells["A11"]
        if "@" not in email:
            raise ValueError
        fields = {
            "RECEIPT_NO": number, "RECEIPT_DATE": when.strftime("%d %b %Y"),
            "INVOICE_NO": invoice["number"], "LEARNER_NAME": cells["A9"],
            "NRIC_MASKED": cells["A10"].removeprefix("NRIC/FIN: "), "EMAIL": email,
            "COURSE_CODE": code, "COURSE_TITLE": title, "CLASS_DATES": class_dates,
            "PAYNOW_REFS": ", ".join(row["reference"] for row in paynow) or "Not applicable",
            "PAYNOW_RECEIVED": f"{Decimal(invoice['paynow']):.2f}",
            "SFC_CLAIM_ID": sfc["reference"] if sfc else "Not applicable",
            "SFC_AMOUNT": f"{Decimal(invoice['sfc']):.2f}", "TOTAL": f"{Decimal(invoice['nett']):.2f}",
        }
    except (KeyError, ValueError) as problem:
        raise InvoiceError("The saved invoice is missing details needed to prepare the receipt.") from problem
    instructions = (kit / "knowledge_base" / "CADC_Joining_Instructions.pdf").read_bytes()
    workbook = render(kit / "templates" / "CADC_Receipt_Template.xlsx", fields)
    return ReceiptDocuments(
        workbook, instructions, email,
        f"Receipt {number} for invoice {invoice['number']} is attached.",
        f"Your enrolment is confirmed for {code} {title} on {class_dates}. "
        f"Class time: {class_time}. Venue: {venue}. The full invoice amount has been verified. "
        "See the attached Joining Instructions for what to bring, dress code and arrival timing. "
        f"There is no refund for non-attendance. Academy contact: {cells.get('D4', '')}",
    )
