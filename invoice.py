"""Calculate academy fees and fill its supplied invoice workbook."""
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import re
from xml.etree import ElementTree
from xml.sax.saxutils import escape
from zipfile import ZipFile

CENT = Decimal("0.01")
MONEY = r"S\$\d[\d,]*\.\d{2}"
INVOICE_ROUTE = re.compile(r"/invoice/([a-f0-9]{32})(?:/(email|pdf))?")


class InvoiceError(ValueError):
    pass


@dataclass(frozen=True)
class Amounts:
    list_fee: Decimal
    gst_rate: Decimal
    gst: Decimal
    funding: Decimal
    nett: Decimal
    sfc: Decimal
    paynow: Decimal


def _number(value):
    return Decimal(value.removeprefix("S$").replace(",", ""))


def _round(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _page(pages, name, contains):
    return next((item for item in pages if name in item.document and contains in item.text), None)


def credit_access(pages, course, residency, age):
    funding = _page(pages, "Funding_and_Payment", "Who has it")
    if not funding:
        return "I couldn’t verify the SkillsFuture Credit rules.", ()
    tier = re.search(r"(?m)^Base tier\s+([^\n]+)", funding.text)
    threshold = re.search(r"Singapore Citizens aged (\d+) and above \(opening", funding.text)
    if not (tier and threshold):
        return "I couldn’t verify the SkillsFuture Credit rules.", ()
    citation = (f"{funding.document}, p. {funding.page}",)
    if course not in tier[1]:
        return "This course is not SkillsFuture Credit claimable.", citation
    if residency and residency != "SC":
        return "SkillsFuture Credit is for Singapore Citizens only.", citation
    if age is not None and age < int(threshold[1]):
        return f"You must be at least {threshold[1]} to use base-tier SkillsFuture Credit.", citation
    return None, citation


def fee_amounts(course, residency, age, pages, requested_credit=Decimal("0.00")):
    if any(re.search(r"fee[\s_-]*notice", source.document, re.I) for source in pages):
        raise InvoiceError("An Academy Fee Notice needs review before this invoice can be issued.")
    catalogue = _page(pages, "Course_Catalogue", "Nett fees after funding")
    funding = _page(pages, "Funding_and_Payment", "Who has it")
    if not (catalogue and funding):
        raise InvoiceError("I couldn’t verify the source documents needed for the fee.")
    gst = re.search(r"include (\d+(?:\.\d+)?)% GST", catalogue.text)
    if not gst:
        raise InvoiceError("I couldn’t verify the GST rate.")
    rate = Decimal(gst[1]) / 100
    course_row = re.search(rf"(?m)^{re.escape(course)}\s+({MONEY})\s+(.+)$", catalogue.text)
    subsidy = Decimal(0)
    if course_row:
        gross = _number(course_row[1])
        offers = re.findall(rf"(\d+)%:\s*({MONEY})", course_row[2])
        standard = re.search(r"Citizens and PRs aged (\d+)\+", catalogue.text)
        enhanced = re.search(r"(?m)^\s*(\d+)\+\s+\(other cases\)", catalogue.text)
        if len(offers) != 2 or not (standard and enhanced):
            raise InvoiceError("I couldn’t verify the funding tiers for this course.")
        if residency == "SC" and age is not None and age >= int(enhanced[1]):
            subsidy = Decimal(offers[0][0]) / 100
        elif residency in ("SC", "PR") and age is not None and age >= int(standard[1]):
            subsidy = Decimal(offers[1][0]) / 100
    else:
        base = re.search(
            rf"(?m)^([A-Z]+-\d+) and ([A-Z]+-\d+) are not SSG-funded:[\s\S]*?\(({MONEY}) and\s+({MONEY})\)",
            catalogue.text,
        )
        if not base or course not in base.groups()[:2]:
            raise InvoiceError("I couldn’t verify the published fee for this course.")
        gross = _number(dict(zip(base.groups()[:2], base.groups()[2:]))[course])

    list_fee = _round(gross / (1 + rate))
    gst_amount = _round(list_fee * rate)
    if list_fee + gst_amount != gross:
        raise InvoiceError("The published fee and GST calculation did not reconcile.")
    funded_amount = _round(list_fee * subsidy)
    nett = list_fee + gst_amount - funded_amount
    sfc = Decimal("0.00")
    if requested_credit:
        reason, _ = credit_access(pages, course, residency, age)
        if reason:
            raise InvoiceError(reason + " Please confirm PayNow to continue.")
        sfc = _round(requested_credit)
        if not 0 < sfc <= nett:
            raise InvoiceError("Please confirm a SkillsFuture Credit amount above zero and within the nett fee.")
    return Amounts(list_fee, rate, gst_amount, funded_amount, nett, sfc, nett - sfc)


def calculate(draft, row, on, pages):
    sop = _page(pages, "Course_Admin_SOP", "Due date = the earlier")
    due_days = re.search(r"invoice date \+ (\d+) days.*?class start - (\d+) days", sop.text, re.S) if sop else None
    if not due_days:
        raise InvoiceError("I couldn’t verify the invoice due-date rule.")
    if draft["residency"] not in ("foreigner", "PR", "SC"):
        raise InvoiceError("Please confirm your residency before invoicing.")
    age_on = date.fromisoformat(row["start_date"])
    born = date.fromisoformat(draft["date_of_birth"])
    age = age_on.year - born.year - ((age_on.month, age_on.day) < (born.month, born.day))
    due = min(on + timedelta(days=int(due_days[1])), age_on - timedelta(days=int(due_days[2])))
    credit = Decimal("0.00")
    if draft["payment_mode"] == "skillsfuture":
        if not draft.get("skillsfuture_amount"):
            raise InvoiceError("Please confirm the amount of SkillsFuture Credit you plan to use.")
        credit = Decimal(draft["skillsfuture_amount"])
        if credit <= 0:
            raise InvoiceError("Please confirm a SkillsFuture Credit amount above zero and within the nett fee.")
    elif draft["payment_mode"] != "paynow":
        raise InvoiceError("Please confirm your payment choice before invoicing.")
    return fee_amounts(draft["course"], draft["residency"], age, pages, credit), due


def template_values(draft, row, phone, title, course_text, amounts, on, due):
    time = re.search(r"(?m)^Duration and time[ \t]+([^\n]+)", course_text)
    venue = re.search(r"(?m)^Venue[ \t]+([^\n]+)", course_text)
    reference = re.search(r"(?m)^SkillsFuture course[ \t]+([^\n]+)", course_text)
    if not (time and venue and reference):
        raise InvoiceError("I couldn’t verify the class time, venue or SkillsFuture reference.")
    return {
        "INVOICE_DATE": on.strftime("%d %b %Y"), "DUE_DATE": due.strftime("%d %b %Y"),
        "LEARNER_NAME": draft["full_name"], "NRIC_MASKED": draft["nric_masked"],
        "EMAIL": draft["email"], "MOBILE": phone, "COURSE_CODE": draft["course"],
        "COURSE_TITLE": title, "CLASS_DATES": row["label"], "CLASS_TIME": time[1],
        "VENUE": venue[1], "SFC_REF": reference[1], "LIST_FEE": f"{amounts.list_fee:.2f}",
        "GST": f"{amounts.gst:.2f}", "SSG_FUNDING": f"{amounts.funding:.2f}",
        "NETT_FEE": f"{amounts.nett:.2f}", "SFC_AMOUNT": f"{amounts.sfc:.2f}",
        "PAYNOW_AMOUNT": f"{amounts.paynow:.2f}",
    }


def render(template, fields, gst_rate=None):
    output = BytesIO()
    with ZipFile(template) as source, ZipFile(output, "w") as result:
        for item in source.infolist():
            content = source.read(item)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml = content.decode("utf-8")
                placeholders = set(re.findall(r"\{\{([A-Z_]+)\}\}", xml))
                if not placeholders or placeholders - fields.keys():
                    raise InvoiceError("The invoice template contains missing or unsupported fields.")
                xml = re.sub(r"\{\{([A-Z_]+)\}\}", lambda match: escape(fields[match[1]]), xml)
                if gst_rate is not None:
                    xml = re.sub(r"GST \d+(?:\.\d+)?% on the list fee",
                                 f"GST {gst_rate * 100:g}% on the list fee", xml)
                content = xml.encode("utf-8")
            result.writestr(item, content)
    return output.getvalue()


def worksheet_text(workbook):
    with ZipFile(BytesIO(workbook)) as archive:
        source = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    return {
        cell.attrib["r"]: "".join(part.text or "" for part in cell.findall(".//{*}t"))
        for cell in source.findall(".//{*}c")
    }


def issuing_recipient(workbook):
    email = worksheet_text(workbook).get("A11", "")
    if "@" not in email:
        raise InvoiceError("I couldn’t verify the email address in the saved invoice.")
    return email


def saved_course_reference(workbook):
    with ZipFile(BytesIO(workbook)) as archive:
        sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
    match = re.search(r"SkillsFuture course ref:\s*(TGS-[A-Z0-9]+)", sheet)
    return match[1] if match else ""
