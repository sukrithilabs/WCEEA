"""Collect enrolment draft fields from explicit labels and common chat phrases."""
from calendar import month_abbr, month_name
from datetime import date, datetime
import re

from state import IDENTIFIER

START = re.compile(r"\b(?:i (?:want|would like|wish) to (?:join|enrol|enroll|sign up)|"
                   r"i['’]d like to (?:join|enrol|enroll|sign up)|can i sign up|enrol(?: me)?|enroll(?: me)?|sign me up)\b", re.I)
EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I)
DOB = re.compile(r"\b(?:born(?: on)?|dob|date of birth)\s*[:=]?\s*"
                 r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|\d{1,2} [A-Z]+ \d{4})\b", re.I)
BIRTH_YEAR = re.compile(r"\b(?:born in|birth year(?: is)?)\s*[:=]?\s*(\d{4})\b", re.I)
NAME = re.compile(r"\b(?:(?:my )?(?:full )?name\s*[:=]|my (?:full )?name is)\s*([^,\n;]+)", re.I)
NUMBERED = re.compile(r"(?:^|[\s,])([1-8])\.\s+(.+?)(?=(?:[\s,]+[1-8]\.\s+)|$)", re.S)
MONTHS = {label.lower(): number for labels in (month_abbr, month_name)
          for number, label in enumerate(labels) if label}
MONTH_PATTERN = "|".join(sorted(MONTHS, key=len, reverse=True))
CLASS_DATE = re.compile(rf"\b(\d{{1,2}})(?:\s*[-–]\s*\d{{1,2}})?\s+({MONTH_PATTERN})\b", re.I)
FIELDS = {
    "course": "course code",
    "class_id": "class ID",
    "full_name": "full name",
    "nric_masked": "fictional NRIC/FIN",
    "date_of_birth": "date of birth",
    "residency": "residency",
    "email": "email",
    "payment_mode": "payment mode (PayNow or SkillsFuture with amount)",
}


def _birth_date(message, previous):
    if match := DOB.search(message):
        for format_string in ("%Y-%m-%d", "%d/%m/%Y", "%d %B %Y", "%d %b %Y"):
            try:
                return datetime.strptime(match[1], format_string).date()
            except ValueError:
                continue
        raise ValueError("invalid date")
    if previous and (match := BIRTH_YEAR.search(message)):
        return date.fromisoformat(previous).replace(year=int(match[1]))
    return None


def _checked_id(match, sop):
    if not sop:
        return None
    weights = re.search(r"weights ((?:\d,\s*)+\d) and add", sop)
    offset = re.search(r"Add (\d+) if the first letter is T or G", sop)
    table = re.search(r'"([A-Z]{11})".*?"([A-Z]{11})"', sop, re.S)
    if not (weights and offset and table):
        return None
    identifier = match[0].upper()
    prefix = identifier[0]
    if prefix not in "STFG":
        return None
    total = sum(int(digit) * int(weight) for digit, weight in
                zip(identifier[1:8], weights[1].split(","), strict=True))
    if prefix in "TG":
        total += int(offset[1])
    letters = table[1] if prefix in "ST" else table[2]
    if letters[total % len(letters)] == identifier[-1]:
        return prefix + "****" + identifier[-4:]
    return None


def class_choice(message, classes, available):
    for row in classes:
        if re.search(rf"\b{re.escape(row['class_id'])}\b", message, re.I):
            return row["class_id"]
    if match := NUMBERED.search(message):
        message = message[:match.start()]
    message = DOB.sub("", message)
    if match := CLASS_DATE.search(message):
        matches = [row["class_id"] for row in classes
                   if (start := date.fromisoformat(row["start_date"])).day == int(match[1])
                   and start.month == MONTHS[match[2].lower()]]
        if len(matches) == 1:
            return matches[0]
    if re.search(r"\bweekend\b", message, re.I) and not re.search(r"\bweekend cannot\b", message, re.I):
        months = {MONTHS[token] for token in re.findall(rf"\b(?:{MONTH_PATTERN})\b", message.lower())}
        matches = [row["class_id"] for row in available
                   if (start := date.fromisoformat(row["start_date"])).weekday() >= 5
                   and (not months or start.month in months)]
        if len(matches) == 1 or (matches and re.search(r"\bweekend one instead\b", message, re.I)):
            return matches[0]
    elif match := re.search(rf"\b(?:class in|course in|class during)\s+({MONTH_PATTERN})\b", message, re.I):
        selected = [row["class_id"] for row in available
                    if date.fromisoformat(row["start_date"]).month == MONTHS[match[1].lower()]]
        if len(selected) == 1:
            return selected[0]
    if available and re.search(r"\b(?:the first (?:date|one)|the earlier one)\b", message, re.I):
        return available[0]["class_id"]
    return None


def collect(previous, message, *, course, classes, available, sop, today):
    draft = dict(previous or {})
    corrections = {}
    if course and draft.get("course") != course:
        draft["course"] = course
        draft.pop("class_id", None)
    if selected := class_choice(message, classes, available):
        draft["class_id"] = selected
    numbered = dict(NUMBERED.findall(message))
    if match := NAME.search(message):
        draft["full_name"] = match[1].strip().rstrip(".")
    elif numbered.get("1") and IDENTIFIER.search(numbered.get("2", "")):
        draft["full_name"] = numbered["1"].strip(" ,.\n")
    if match := EMAIL.search(message):
        draft["email"] = match[0]
    if match := IDENTIFIER.search(message):
        if masked := _checked_id(match, sop):
            draft["nric_masked"] = masked
        else:
            corrections["nric_masked"] = "a valid fictional NRIC/FIN"
    try:
        birth_text = ("born " + numbered["3"].strip()) if "3" in numbered and "2" in numbered else message
        if born := _birth_date(birth_text, draft.get("date_of_birth")):
            if born >= today:
                raise ValueError("future birth date")
            draft["date_of_birth"] = born.isoformat()
    except ValueError:
        corrections["date_of_birth"] = "a valid date of birth"
    if re.search(r"\b(?:singaporean|singapore citizen)\b", message, re.I):
        draft["residency"] = "SC"
        draft.pop("valid_pass", None)
    elif re.search(r"\b(?:permanent resident|PR)\b", message, re.I):
        draft["residency"] = "PR"
        draft.pop("valid_pass", None)
    elif re.search(r"\b(?:foreigner|foreign national)\b", message, re.I):
        draft["residency"] = "foreigner"
    if draft.get("residency") == "foreigner":
        if re.search(r"\b(?:do not|don't|don’t)\s+(?:have|hold)\s+(?:a\s+)?valid pass\b", message, re.I):
            draft["valid_pass"] = False
        elif re.search(r"\b(?:have|hold|with)\s+(?:a\s+)?valid pass\b", message, re.I):
            draft["valid_pass"] = True
    payment = numbered.get("7", message).strip(" .\n")
    if match := re.search(r"\b(?:SkillsFuture(?: Credit)?|SFC)\s*(?:of\s*)?S?\$\s*(\d+(?:\.\d{1,2})?)", payment, re.I):
        draft.update(payment_mode="skillsfuture", skillsfuture_amount=match[1])
    elif re.search(r"^(?:(?:oh )?ok[., ]+)?PayNow(?:\s+then)?$|"
                   r"^(?:pay(?: everything| in full)? (?:by|via)|payment mode\s*:)\s*PayNow\b|"
                   r"\bI(?: will|['’]ll) pay(?: everything| in full)? (?:by|via)\s*PayNow\b", payment, re.I):
        draft["payment_mode"] = "paynow"
        draft.pop("skillsfuture_amount", None)
    missing = tuple(corrections.get(field, label) for field, label in FIELDS.items()
                    if field in corrections or not draft.get(field))
    return draft, missing, corrections
