"""Build the Academy's staff-only weekly report from a dated snapshot."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from invoice import worksheet_text

SINGAPORE = timezone(timedelta(hours=8))
RECIPIENTS = ("Course Administration Executive", "Accounts")


def singapore_time(value):
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    return value.astimezone(SINGAPORE) if value.tzinfo else value.replace(tzinfo=SINGAPORE)


def _stamp(value, fallback):
    return singapore_time(value or fallback)


def generate(state, at):
    at = singapore_time(at)
    snapshot = state.report_snapshot()
    verified = defaultdict(list)
    for row in snapshot["payments"]:
        if singapore_time(row["occurred_at"]) <= at:
            verified[row["number"]].append(row)

    # Current seats include the original schedule plus active local reservations.
    live_holds = Counter(row["class_id"] for row in snapshot["invoices"] if not row["confirmed_on"])
    active_on_date = Counter()
    fully_paid_by_class = Counter()
    outstanding = []
    for row in snapshot["invoices"]:
        if _stamp(row["issued_at"], row["issued_on"]) > at:
            continue
        if row["confirmed_on"] and _stamp(row["confirmed_at"], row["confirmed_on"]) <= at:
            continue
        class_id = row["class_id"]
        active_on_date[class_id] += 1
        paynow, sfc = state.payment_position(row, verified[row["number"]])
        if not (paynow or sfc):
            fully_paid_by_class[class_id] += 1
            continue
        paid_part = bool(verified[row["number"]])
        due_on = date.fromisoformat(row["due_on"])
        cells = worksheet_text(row["workbook"])
        outstanding.append({
            "invoice": row["number"], "learner": cells.get("A9", ""),
            "course": row["course_code"], "class_id": class_id, "dates": row["label"],
            "paynow": f"{paynow:.2f}", "sfc": f"{sfc:.2f}",
            "due_on": due_on.isoformat(), "overdue": due_on < at.date(),
            "status": "PARTIALLY_PAID" if paid_part else "INVOICED",
        })
    outstanding.sort(key=lambda row: (row["due_on"], row["invoice"]))

    ongoing = []
    for row in snapshot["classes"]:
        class_id = row["class_id"]
        if not active_on_date[class_id] or date.fromisoformat(row["end_date"]) < at.date():
            continue
        seats_taken = row["seats_taken"] - live_holds[class_id] + active_on_date[class_id]
        ongoing.append({
            "class_id": class_id, "course": row["course_code"], "dates": row["label"],
            "capacity": row["capacity"], "seats_taken": seats_taken, "seats_left": row["capacity"] - seats_taken,
            "fully_paid": fully_paid_by_class[class_id],
            "not_fully_paid": active_on_date[class_id] - fully_paid_by_class[class_id],
        })
    report = {
        "as_of": at.isoformat(), "subject": f"Weekly Report - {at:%d %b %Y}",
        "to": list(RECIPIENTS), "outstanding": outstanding, "ongoing": ongoing,
    }
    return state.save_weekly_report(report)


def format_email(report):
    lines = [f"Subject: {report['subject']}", f"To: {', '.join(report['to'])}",
             f"As of: {singapore_time(report['as_of']):%d %b %Y %H:%M} (Singapore time)",
             "", "Part A - Outstanding payments"]
    for row in report["outstanding"]:
        deadline = date.fromisoformat(row["due_on"]).strftime("%d %b %Y")
        overdue = " | OVERDUE" if row["overdue"] else ""
        lines.append(
            f"{row['invoice']} | {row['learner']} | {row['course']} ({row['class_id']}) {row['dates']} | "
            f"PayNow S${row['paynow']} | SkillsFuture S${row['sfc']} | due {deadline} | {row['status']}{overdue}"
        )
    if not report["outstanding"]:
        lines.append("No outstanding payments.")
    lines.extend(("", "Part B - Ongoing courses"))
    for row in report["ongoing"]:
        lines.append(
            f"{row['class_id']} | {row['course']} | {row['dates']} | capacity {row['capacity']} | "
            f"seats taken {row['seats_taken']} | seats left {row['seats_left']} | "
            f"fully paid {row['fully_paid']} | not yet fully paid {row['not_fully_paid']}"
        )
    if not report["ongoing"]:
        lines.append("No ongoing classes with enrolments.")
    return "\n".join(lines)
