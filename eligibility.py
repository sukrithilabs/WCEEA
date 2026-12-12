"""Evaluate draft eligibility against the supplied catalogue, SOP and seed data."""
from dataclasses import dataclass
from datetime import date
import re


@dataclass(frozen=True)
class Eligibility:
    message: str
    citations: tuple[str, ...]
    choose_another_class: bool = False
    passed: bool = False


def enrolment_window(pages):
    for page in pages:
        if "Course_Admin_SOP" in page.document and "Class rules." in page.text:
            match = re.search(r"starts within (\d+) days.*?no later than (\d+) days", page.text, re.S)
            if match:
                opens, closes = map(int, match.groups())
                return opens, closes, page
    return None


def class_issue(row, on, opens, closes):
    days_before = (date.fromisoformat(row["start_date"]) - on).days
    if days_before > opens:
        return "Enrolment has not opened for that class yet."
    if days_before < closes:
        return "Enrolment has closed for that class."
    if row["seats_left"] <= 0:
        return "That class is full."
    return None


def catalogue_requirements(course, pages):
    catalogue = [page for page in pages if "Course_Catalogue" in page.document]
    for index, page in enumerate(catalogue):
        heading = re.search(rf"(?m)^3\.\d+\s+{re.escape(course)}\b", page.text)
        if not heading:
            continue
        following = catalogue[index + 1:index + 2]
        body = page.text[heading.end():] + "\n" + "\n".join(item.text for item in following)
        section = re.split(r"(?m)^\d+\.\d+\s+[A-Z]+-\d+|^4\. Class schedule", body, maxsplit=1)[0]
        minimum = re.search(r"Minimum age (\d+) on the first day of class", " ".join(section.split()))
        prerequisite = re.search(r"(?m)^Prerequisite[ \t]+([^\n]+)", section)
        audience = re.search(r"(?m)^Open to[ \t]+([^\n]+)", section)
        how = re.search(r"(?m)^How to join[ \t]+([^\n]+)", section)
        if minimum and prerequisite and audience and how:
            references = (f"{page.document}, p. {page.page}",)
            if following and not re.search(r"(?m)^How to join[ \t]+", page.text[heading.end():]):
                references += (f"{following[0].document}, p. {following[0].page}",)
            return int(minimum[1]), prerequisite[1], audience[1], how[1], references
    return None


def evaluate(draft, classes, pages, on, state):
    if not all(draft.get(key) for key in ("course", "class_id", "date_of_birth", "residency")):
        return None
    rules = catalogue_requirements(draft["course"], pages)
    if rules is None:
        return Eligibility("I couldn’t verify the published entry requirements for this course.", ())
    minimum, prerequisite, audience, how, sources = rules
    row = next((item for item in classes if item["class_id"] == draft["class_id"]), None)
    if row is None:
        return Eligibility("The selected class is absent from the current schedule. Please choose another class.",
                           ("Class Schedule (class_schedule.csv)",), True)
    start = date.fromisoformat(row["start_date"])
    born = date.fromisoformat(draft["date_of_birth"])
    age = start.year - born.year - ((start.month, start.day) < (born.month, born.day))
    reasons = []
    if age < minimum:
        reasons.append(f"You would be {age} on the first day. The minimum age for this course is {minimum}.")
    if "Citizens and Permanent Residents only" in audience and draft["residency"] not in ("SC", "PR"):
        reasons.append("This course is open to Singapore Citizens and Permanent Residents.")
    if "admission interview" in how.casefold():
        if reasons:
            return Eligibility(" ".join(reasons), sources)
        return Eligibility("This programme requires an application and an interview with Admissions.", sources)

    window = enrolment_window(pages)
    if window is None:
        return Eligibility("I couldn’t verify the published enrolment window for this class.", sources)
    opens, closes, page = window
    sources += ("Class Schedule (class_schedule.csv)", f"{page.document}, p. {page.page}")
    issue = class_issue(row, on, opens, closes)
    if issue:
        reasons.append(issue + " Please choose another class.")
    if prerequisite.strip().casefold() != "none":
        match = re.search(r"\b[A-Z]+-\d+\b", prerequisite)
        if not match or not draft.get("full_name") or not draft.get("nric_masked"):
            reasons.append("The course prerequisite still needs verification.")
        else:
            completed = state.completed_course(draft["full_name"], draft["nric_masked"], match[0], on)
            if not completed:
                reasons.append(f"I couldn’t verify the required {match[0]} completion in the Certificate Register.")
            sources += ("Certificate Register (certificate_register.csv)",)
    if draft["residency"] == "foreigner" and "valid pass holders" in audience:
        if "valid_pass" not in draft:
            reasons.append("Please confirm whether you hold a valid pass.")
        elif not draft["valid_pass"]:
            reasons.append("A valid pass is required for this course.")
    if reasons:
        return Eligibility(" ".join(reasons), sources, bool(issue))
    return Eligibility(f"{row['label']} has seats available. The checks for age, residency and any recorded "
                       "prerequisite have passed. Any other catalogue entry requirements are self-declared.", sources,
                       passed=True)
