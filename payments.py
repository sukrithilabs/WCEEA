"""Parse demo payment evidence and apply the Academy's section 8 checks."""
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import re
import subprocess

MONEY = r"(?:SGD|S\$|\$)\s*(\d[\d,]*\.\d{2})\b"
DATE = r"(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|\d{4}-\d{2}-\d{2})\b"
TRANSCRIPTION = re.compile(r"^\s*Demo payment transcription:\s*", re.I)
INVOICE_REF = re.compile(r"\bINV-\d{4}-\d+\b", re.I)
EXCEPTIONS = frozenset(("WRONG_PAYEE", "OVERPAID", "DUPLICATE"))


@dataclass(frozen=True)
class Evidence:
    kind: str = "UNKNOWN"
    status: str = ""
    reference: str = ""
    amount: Decimal | None = None
    payee_uen: str = ""
    paid_on: date | None = None
    course_ref: str = ""
    starts: date | None = None
    ends: date | None = None


def recognize(image, executable):
    if not executable:
        return ""
    try:
        run = subprocess.run(
            [executable, str(Path(image).resolve()), "stdout", "--psm", "6"],
            capture_output=True, timeout=15, text=True, encoding="utf-8", errors="replace",
        )
        return normalize_ocr(run.stdout) if run.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def normalize_ocr(text):
    # OCR can confuse the leading S with a dollar sign in currency and SCB references.
    text = re.sub(r"\$\$(?=\s*\d)", "S$", text)
    text = re.sub(r"(?im)^([ \t]*Transaction ref(?:erence)?[ :]*\s+)\$S?(?=CB\d{13}\b)", r"\1S", text)
    return text


def _field(pattern, source):
    match = re.search(pattern, source, re.I | re.M)
    return match[1] if match else ""


def _date(value):
    for format_string in ("%d %b %Y", "%d %B %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(" ".join(value.split()), format_string).date()
        except ValueError:
            continue
    return None


def _amount(value):
    return Decimal(value.replace(",", "")) if value else None


def parse(text):
    if re.search(r"SkillsFuture Credit claim|^\s*Claim ID\b", text, re.I | re.M):
        return Evidence(
            "SFC", _field(r"^(?:status[ :]+\s*)?(pending|approved|cancelled|canceled|rejected)\b", text).lower(),
            _field(r"Claim ID[ :]*\s+([A-Z0-9-]+)", text).upper(),
            _amount(_field(r"Amount of credit to claim[ :]*\s*" + MONEY, text)),
            course_ref=_field(r"Course reference[ :]*\s+(TGS-[A-Z0-9]+)", text).upper(),
            starts=_date(_field(r"Course start date[ :]*\s*" + DATE, text)),
            ends=_date(_field(r"Course end date[ :]*\s*" + DATE, text)),
        )
    if re.search(r"PayNow|Transfer (?:successful|completed|scheduled|pending|failed)", text, re.I):
        return Evidence(
            "PAYNOW", _field(r"\btransfer\s+(successful|completed|scheduled|pending|failed)\b", text).lower(),
            _field(r"Transaction ref(?:erence)?[ :]*\s+([A-Z0-9-]+)", text).upper(),
            _amount(_field(MONEY, text)),
            _field(r"\bUEN[ :]*\s+([A-Z0-9]+)", text).upper(),
            _date(_field(r"(?:Date\s*&\s*time|Transfer date)[ :]*\s*" + DATE, text)),
        )
    return Evidence()


def rules(pages):
    for page in pages:
        if "Course_Admin_SOP" in page.document and "8.2 PayNow checks" in page.text:
            payee = _field(r"Payee UEN is ([A-Z0-9]+)", page.text)
            statuses = _field(r"Claim status is ([A-Za-z]+ or [A-Za-z]+)", page.text)
            if payee and statuses:
                return payee, frozenset(statuses.lower().split(" or ")), f"{page.document}, p. {page.page}"
    return None


def check(evidence, invoice, outstanding, sfc_paid, duplicate, payee, claim_statuses):
    if evidence.kind == "PAYNOW":
        if evidence.status and evidence.status not in ("completed", "successful"):
            return "NOT_COMPLETED"
        if evidence.payee_uen and evidence.payee_uen != payee:
            return "WRONG_PAYEE"
        if not (evidence.status and evidence.payee_uen and evidence.reference and
                evidence.paid_on and evidence.amount is not None and evidence.amount > 0):
            return "UNREADABLE"
        if duplicate or evidence.paid_on < date.fromisoformat(invoice["issued_on"]):
            return "DUPLICATE"
        if evidence.amount < outstanding:
            return "PARTIAL"
        return "MATCHED" if evidence.amount == outstanding else "OVERPAID"

    if evidence.kind == "SFC":
        if not (evidence.reference and evidence.course_ref and evidence.starts and evidence.ends):
            return "UNREADABLE"
        if (evidence.course_ref != invoice["course_ref"]
                or evidence.starts.isoformat() != invoice["start_date"]
                or evidence.ends.isoformat() != invoice["end_date"]):
            return "CLASS_MISMATCH"
        if evidence.amount is None:
            return "UNREADABLE"
        if evidence.amount != Decimal(invoice["sfc"]) or evidence.amount <= 0:
            return "SFC_AMOUNT_MISMATCH"
        if not evidence.status:
            return "UNREADABLE"
        if evidence.status not in claim_statuses:
            return "NOT_COMPLETED"
        if sfc_paid:
            return "ALREADY_MATCHED"
        return "DUPLICATE" if duplicate else "MATCHED"
    return "UNREADABLE"
