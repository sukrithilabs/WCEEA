"""Run the supplied scenarios in isolated local databases and retain their actual outputs."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from replay import load_events
from reports import format_email, generate
from state import IDENTIFIER
from web import application

LOCAL_LINK = re.compile(r"(/(?:invoice|receipt|credit-note)/)[a-f0-9]{32}")
SOURCE_TABLES = {
    "leads": "SELECT phone, name, first_contact, last_contact, status FROM leads ORDER BY phone",
    "interests": "SELECT phone, course FROM interests ORDER BY id",
    "drafts": "SELECT phone, details FROM enrolment_drafts ORDER BY phone",
    "funding_profiles": "SELECT phone, details FROM funding_profiles ORDER BY phone",
    "invoices": "SELECT number, phone, class_id, issued_on, due_on, nett, sfc, paynow FROM invoices ORDER BY number",
    "payments": "SELECT number, occurred_at, kind, reference, amount, result FROM payment_attempts ORDER BY id",
    "receipts": "SELECT invoice_number, number, recipient FROM receipts ORDER BY number",
    "cancellations": "SELECT invoice_number, number, confirmed_on, refund, recipient FROM cancellations ORDER BY number",
    "escalations": "SELECT phone, occurred_at, code FROM escalations ORDER BY id",
}


def redact(value):
    masked = IDENTIFIER.sub(lambda match: f"{match[1]}****{match[2]}", value)
    return LOCAL_LINK.sub(r"\1[local-download]", masked)


def write_json(path, payload):
    path.write_text(redact(json.dumps(payload, ensure_ascii=False, indent=2)) + "\n", encoding="utf-8")


def patterns(reply, expected):
    missing = [group for group in expected.get("include", [])
               if not any(re.search(pattern, reply, re.I) for pattern in group)]
    forbidden = [pattern for pattern in expected.get("exclude", []) if re.search(pattern, reply, re.I)]
    return {"passed": not (missing or forbidden), "missing": missing, "forbidden": forbidden}


def _save_document(folder, filename, content):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / filename
    path.write_bytes(content)
    return f"attachments/{path.name}"


def capture(database, folder):
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        state = {name: [dict(row) for row in db.execute(query)] for name, query in SOURCE_TABLES.items()}
        for table in ("drafts", "funding_profiles"):
            for item in state[table]:
                item["details"] = json.loads(item["details"])
        emails = []
        attachments = folder / "attachments"
        for row in db.execute("""
            SELECT i.number, i.workbook, o.recipient, o.subject, o.body, o.pdf
            FROM invoices i JOIN invoice_outbox o ON i.number = o.invoice_number ORDER BY i.number
        """):
            filename, content = (f"{row['number']}.pdf", row["pdf"]) if row["pdf"] else (
                f"{row['number']}.xlsx", row["workbook"])
            emails.append({"to": [row["recipient"]], "subject": row["subject"], "body": row["body"],
                           "attachment": _save_document(attachments, filename, content)})
        for row in db.execute("""
            SELECT invoice_number, number, recipient, workbook, joining, receipt_body, confirmation_body
            FROM receipts ORDER BY number
        """):
            workbook = _save_document(attachments, f"{row['number']}.xlsx", row["workbook"])
            joining = _save_document(attachments, "Joining-Instructions.pdf", row["joining"])
            emails.extend((
                {"to": [row["recipient"]], "cc": ["Accounts"], "subject": f"Receipt {row['number']}",
                 "body": row["receipt_body"], "attachment": workbook},
                {"to": [row["recipient"]], "subject": f"Enrolment Confirmed for {row['invoice_number']}",
                 "body": row["confirmation_body"], "attachment": joining},
            ))
        for row in db.execute("SELECT number, recipient, body, workbook FROM cancellations ORDER BY number"):
            emails.append({
                "to": [row["recipient"]], "cc": ["Course Administration Executive", "Accounts"],
                "subject": f"Credit Note {row['number']}", "body": row["body"],
                "attachment": _save_document(attachments, f"{row['number']}.xlsx", row["workbook"]),
            })
        for row in db.execute("SELECT payload FROM weekly_reports ORDER BY as_of"):
            report = json.loads(row["payload"])
            emails.append({"to": report["to"], "subject": report["subject"], "body": format_email(report)})
    return state, emails


def run_scenario(kit, pdf, ocr, fixture, folder, engine="offline"):
    fixture_data = json.loads(fixture.read_text(encoding="utf-8-sig"))
    scenario_id = fixture_data["id"]
    folder.mkdir(parents=True, exist_ok=True)
    log = []
    with TemporaryDirectory() as temp:
        database = Path(temp) / "suite.sqlite"
        app = application(kit, pdf, database, engine=engine, ocr=ocr)
        for event, step in zip(load_events(fixture, kit / "simulator/media"), fixture_data["steps"], strict=True):
            turn = {"step": event.number, "at": event.at.isoformat(), "event": event.kind}
            if event.kind == "msg":
                if engine == "langgraph":
                    reply, nodes = app.receive_with_trace(event)
                    turn["nodes"] = nodes
                else:
                    reply = app.receive(event)
                turn.update({"phone": event.phone, "input": event.text,
                             "image": event.image.name if event.image else None, "reply": reply})
            elif event.kind == "report":
                turn["reply"] = format_email(generate(app.state, event.at))
                turn["nodes"] = ["generate_weekly_report"]
            if "reply" in turn and "expect" in step and not fixture_data.get("answers_withheld"):
                turn["pattern_check"] = patterns(turn["reply"], step["expect"])
            log.append(turn)
        state, emails = capture(database, folder)
    checks = [turn["pattern_check"] for turn in log if "pattern_check" in turn]
    summary = {
        "case": scenario_id, "engine": engine, "messages": sum(turn["event"] == "msg" for turn in log),
        "checked": len(checks), "passed": sum(check["passed"] for check in checks),
        "invoices": len(state["invoices"]), "receipts": len(state["receipts"]),
        "credit_notes": len(state["cancellations"]), "emails": len(emails),
    }
    write_json(folder / "result.json", {"summary": summary, "turns": log, "state": state, "emails": emails})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--pdftotext", default=os.environ.get("PDFTOTEXT", "pdftotext"))
    parser.add_argument("--ocr", default=os.environ.get("TESSERACT"))
    parser.add_argument("--engine", choices=("offline", "langgraph"), default="offline")
    parser.add_argument("--output", type=Path, required=True, help="New or empty output directory")
    parser.add_argument("--case", nargs="+", help="Optional case IDs, for example S01 TC2")
    args = parser.parse_args()
    fixtures = {
        path.stem: path
        for directory in ("test_scenarios/visible", "test_cases")
        for path in sorted((args.kit / directory).glob("*.json"))
    }
    requested = args.case or list(fixtures)
    unknown = sorted(set(requested) - fixtures.keys())
    if unknown:
        parser.error("Unknown scenario IDs: " + ", ".join(unknown))
    if args.output.exists() and (not args.output.is_dir() or any(args.output.iterdir())):
        parser.error("Choose a new or empty output directory to preserve earlier runs.")
    if not requested:
        parser.error("No scenario files found in the student kit.")
    if args.engine == "langgraph":
        try:
            import langgraph.graph
        except ImportError as error:
            parser.error(f"LangGraph could not start: {error} Use --engine offline to continue local testing.")
    summary = []
    for case in dict.fromkeys(requested):
        result = run_scenario(args.kit, args.pdftotext, args.ocr, fixtures[case], args.output / case, args.engine)
        summary.append(result)
        checks = f"{result['passed']}/{result['checked']} reply checks" if result["checked"] else "answers withheld"
        print(f"{case}: {checks}, {result['invoices']} invoice(s), {result['emails']} email(s)")
    write_json(args.output / "summary.json", summary)


if __name__ == "__main__":
    main()
