"""SQLite lead history and schedule, using student-kit data as the seed."""
from contextlib import closing
import csv
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import re
import secrets
import sqlite3

from payments import EXCEPTIONS, check

IDENTIFIER = re.compile(r"\b([STFGM])\d{4}(\d{3}[A-Z])\b", re.IGNORECASE)
PHONE = re.compile(r"\+[1-9]\d{6,14}")


class State:
    def __init__(self, database):
        self.database = database
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS leads (
                    phone TEXT PRIMARY KEY, name TEXT,
                    first_contact TEXT NOT NULL, last_contact TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'NEW'
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY, phone TEXT NOT NULL REFERENCES leads(phone),
                    occurred_at TEXT NOT NULL, role TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS classes (
                    class_id TEXT PRIMARY KEY, course_code TEXT NOT NULL,
                    start_date TEXT NOT NULL, end_date TEXT NOT NULL, label TEXT NOT NULL,
                    capacity INTEGER NOT NULL, seats_taken INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS interests (
                    id INTEGER PRIMARY KEY, phone TEXT NOT NULL REFERENCES leads(phone),
                    course TEXT NOT NULL, UNIQUE(phone, course)
                );
                CREATE TABLE IF NOT EXISTS escalations (
                    id INTEGER PRIMARY KEY, phone TEXT NOT NULL REFERENCES leads(phone),
                    occurred_at TEXT NOT NULL, code TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS conversation_context (
                    phone TEXT PRIMARY KEY REFERENCES leads(phone), value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS enrolment_drafts (
                    phone TEXT PRIMARY KEY REFERENCES leads(phone), details TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS certificates (
                    certificate_no TEXT PRIMARY KEY, learner_name TEXT NOT NULL,
                    nric_masked TEXT NOT NULL, course_code TEXT NOT NULL, completion_date TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS invoices (
                    number TEXT PRIMARY KEY, phone TEXT NOT NULL REFERENCES leads(phone),
                    class_id TEXT NOT NULL REFERENCES classes(class_id), issued_on TEXT NOT NULL,
                    due_on TEXT NOT NULL, nett TEXT NOT NULL, sfc TEXT NOT NULL, paynow TEXT NOT NULL,
                    token TEXT NOT NULL UNIQUE, workbook BLOB NOT NULL,
                    UNIQUE(phone, class_id)
                );
                CREATE TABLE IF NOT EXISTS invoice_outbox (
                    invoice_number TEXT PRIMARY KEY REFERENCES invoices(number),
                    recipient TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
                    pdf BLOB
                );
                CREATE TABLE IF NOT EXISTS payment_attempts (
                    id INTEGER PRIMARY KEY, number TEXT NOT NULL REFERENCES invoices(number),
                    occurred_at TEXT NOT NULL, kind TEXT NOT NULL,
                    reference TEXT NOT NULL, amount TEXT, result TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    invoice_number TEXT PRIMARY KEY REFERENCES invoices(number),
                    number TEXT NOT NULL UNIQUE, token TEXT NOT NULL UNIQUE,
                    recipient TEXT NOT NULL, workbook BLOB NOT NULL, joining BLOB NOT NULL,
                    receipt_body TEXT NOT NULL, confirmation_body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cancellation_requests (
                    phone TEXT PRIMARY KEY REFERENCES leads(phone), invoice_number TEXT NOT NULL REFERENCES invoices(number),
                    requested_on TEXT NOT NULL, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cancellations (
                    invoice_number TEXT PRIMARY KEY REFERENCES invoices(number), number TEXT NOT NULL UNIQUE,
                    token TEXT NOT NULL UNIQUE, confirmed_on TEXT NOT NULL, refund TEXT NOT NULL,
                    workbook BLOB NOT NULL, recipient TEXT NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS weekly_reports (
                    as_of TEXT PRIMARY KEY, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS funding_profiles (
                    phone TEXT PRIMARY KEY REFERENCES leads(phone), details TEXT NOT NULL
                );
            """)
            for table, column in (("invoices", "issued_at"), ("cancellations", "confirmed_at")):
                columns = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                if column not in columns:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")

    def _connect(self):
        db = sqlite3.connect(self.database)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def import_schedule(self, file):
        with Path(file).open(encoding="utf-8-sig", newline="") as rows:
            schedule = list(csv.DictReader(rows))
        with closing(self._connect()) as db, db:
            db.executemany("""
                INSERT INTO classes
                    (class_id, course_code, start_date, end_date, label, capacity, seats_taken)
                VALUES (:class_id, :course_code, :start_date, :end_date, :label, :capacity, :seats_taken)
                ON CONFLICT (class_id) DO NOTHING
            """, schedule)

    def classes(self, course_code):
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute("""
                SELECT *, capacity - seats_taken AS seats_left
                FROM classes WHERE course_code = ? ORDER BY start_date, class_id
            """, (course_code.upper(),))]

    def import_certificates(self, file):
        with Path(file).open(encoding="utf-8-sig", newline="") as rows:
            records = [
                (row["certificate_no"], " ".join(row["name"].casefold().split()),
                 row["nric_masked"].upper(), row["course_code"], row["completion_date"])
                for row in csv.DictReader(rows)
            ]
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM certificates")
            db.executemany("INSERT INTO certificates VALUES (?, ?, ?, ?, ?)", records)

    def completed_course(self, name, nric_masked, course, on):
        with closing(self._connect()) as db:
            return db.execute("""
                SELECT 1 FROM certificates
                WHERE learner_name = ? AND nric_masked = ? AND course_code = ? AND completion_date <= ?
                LIMIT 1
            """, (" ".join(name.casefold().split()), nric_masked.upper(), course, on.isoformat())).fetchone() is not None

    def receive(self, phone, name, occurred_at, body):
        if not PHONE.fullmatch(phone):
            raise ValueError("Use an international phone number, for example +6591100101.")
        with closing(self._connect()) as db, db:
            db.execute("""
                INSERT INTO leads (phone, name, first_contact, last_contact)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (phone) DO UPDATE SET
                    name = coalesce(excluded.name, leads.name),
                    first_contact = min(leads.first_contact, excluded.first_contact),
                    last_contact = max(leads.last_contact, excluded.last_contact)
            """, (phone, self._mask(name) if name else None, occurred_at, occurred_at))
            self._record(db, phone, occurred_at, "learner", body)

    def record_reply(self, phone, occurred_at, body, courses=(), escalation=None, active=None, draft=None,
                     funding_profile=None):
        with closing(self._connect()) as db, db:
            self._record(db, phone, occurred_at, "assistant", body)
            db.execute("UPDATE leads SET status = 'ENGAGED' WHERE phone = ? AND status = 'NEW'", (phone,))
            for course in courses:
                db.execute("""
                    INSERT INTO interests (phone, course) VALUES (?, ?)
                    ON CONFLICT(phone, course) DO NOTHING
                """, (phone, course))
            if active:
                db.execute("""
                    INSERT INTO conversation_context (phone, value) VALUES (?, ?)
                    ON CONFLICT(phone) DO UPDATE SET value = excluded.value
                """, (phone, active))
            if escalation:
                db.execute("INSERT INTO escalations (phone, occurred_at, code) VALUES (?, ?, ?)",
                           (phone, occurred_at, escalation))
            if draft is not None:
                db.execute("""
                    INSERT INTO enrolment_drafts (phone, details) VALUES (?, ?)
                    ON CONFLICT(phone) DO UPDATE SET details = excluded.details
                """, (phone, self._mask(json.dumps(draft, ensure_ascii=False))))
            if funding_profile is not None:
                db.execute("""
                    INSERT INTO funding_profiles (phone, details) VALUES (?, ?)
                    ON CONFLICT(phone) DO UPDATE SET details = excluded.details
                """, (phone, json.dumps(funding_profile)))

    def funding_profile(self, phone):
        with closing(self._connect()) as db:
            row = db.execute("SELECT details FROM funding_profiles WHERE phone = ?", (phone,)).fetchone()
            return json.loads(row["details"]) if row else {}

    def enrolment_draft(self, phone):
        with closing(self._connect()) as db:
            row = db.execute("SELECT details FROM enrolment_drafts WHERE phone = ?", (phone,)).fetchone()
            return json.loads(row["details"]) if row else None

    def invoice_summary(self, phone, class_id):
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT number, due_on, nett, sfc, paynow, token
                FROM invoices WHERE phone = ? AND class_id = ?
            """, (phone, class_id)).fetchone()
            return dict(row) if row else None

    def payment_invoices(self, phone):
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute("""
                SELECT i.number, i.issued_on, i.due_on, i.nett, i.paynow, i.sfc, i.workbook,
                       c.start_date, c.end_date, c.label, c.class_id, c.course_code,
                       x.number AS credit_number, x.token AS credit_token
                FROM invoices i JOIN classes c ON c.class_id = i.class_id
                LEFT JOIN cancellations x ON x.invoice_number = i.number
                WHERE i.phone = ? ORDER BY i.issued_on, i.number
            """, (phone,))]

    def invoice_payment_status(self, invoice):
        with closing(self._connect()) as db:
            history = db.execute("""
                SELECT kind, amount, result FROM payment_attempts WHERE number = ?
            """, (invoice["number"],)).fetchall()
            balances = self.payment_position(invoice, history)
            return balances, any(row["result"] in EXCEPTIONS for row in history)

    def record_payment(self, invoice, evidence, occurred_at, payee, claim_statuses):
        number = invoice["number"]
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            history = db.execute("""
                SELECT kind, amount, result FROM payment_attempts WHERE number = ?
            """, (number,)).fetchall()
            outstanding, sfc_due = self.payment_position(invoice, history)
            if db.execute("SELECT 1 FROM cancellations WHERE invoice_number = ?", (number,)).fetchone():
                return "CANCELLED", outstanding, sfc_due
            if any(row["result"] in EXCEPTIONS for row in history):
                return "ACCOUNTS_REVIEW", outstanding, sfc_due
            duplicate = bool(evidence.reference and db.execute("""
                SELECT 1 FROM payment_attempts WHERE kind = ? AND reference = ?
                AND result IN ('MATCHED', 'PARTIAL', 'OVERPAID') LIMIT 1
            """, (evidence.kind, evidence.reference)).fetchone())
            result = check(evidence, invoice, outstanding, not sfc_due, duplicate, payee, claim_statuses)
            if result != "ALREADY_MATCHED":
                db.execute("""
                    INSERT INTO payment_attempts (number, occurred_at, kind, reference, amount, result)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (number, occurred_at, evidence.kind, evidence.reference,
                      str(evidence.amount) if evidence.amount is not None else None, result))
            if result in EXCEPTIONS:
                db.execute("""
                    INSERT INTO escalations (phone, occurred_at, code)
                    SELECT phone, ?, 'E2' FROM invoices WHERE number = ?
                """, (occurred_at, number))
            if result in ("MATCHED", "PARTIAL"):
                if evidence.kind == "PAYNOW":
                    outstanding -= evidence.amount
                else:
                    sfc_due = Decimal("0.00")
            return result, outstanding, sfc_due

    @staticmethod
    def payment_position(invoice, history):
        paynow = sum((Decimal(row["amount"]) for row in history if row["kind"] == "PAYNOW"
                      and row["result"] in ("MATCHED", "PARTIAL")), Decimal("0.00"))
        sfc = any(row["kind"] == "SFC" and row["result"] == "MATCHED" for row in history)
        return Decimal(invoice["paynow"]) - paynow, Decimal("0.00") if sfc else Decimal(invoice["sfc"])

    def issue_receipt(self, invoice, make_documents):
        number = invoice["number"]
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT number, token FROM receipts WHERE invoice_number = ?", (number,)).fetchone()
            if existing:
                return dict(existing)
            if db.execute("SELECT 1 FROM cancellations WHERE invoice_number = ?", (number,)).fetchone():
                return None
            history = db.execute("""
                SELECT occurred_at, kind, reference, amount, result
                FROM payment_attempts WHERE number = ? ORDER BY id
            """, (number,)).fetchall()
            if not history or any(self.payment_position(invoice, history)):
                return None
            when = max(date.fromisoformat(row["occurred_at"][:10]) for row in history
                       if row["result"] in ("MATCHED", "PARTIAL"))
            prefix = f"REC-{when.year}-"
            next_number = db.execute("""
                SELECT coalesce(max(CAST(substr(number, ?) AS INTEGER)), 0) + 1
                FROM receipts WHERE number LIKE ?
            """, (len(prefix) + 1, prefix + "%")).fetchone()[0]
            receipt = f"{prefix}{next_number:04d}"
            documents = make_documents(receipt, history, when)
            token = secrets.token_hex(16)
            db.execute("""
                INSERT INTO receipts VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (number, receipt, token, documents.recipient, documents.workbook, documents.joining,
                  documents.receipt_body, documents.confirmation_body))
            return {"number": receipt, "token": token}

    def receipt_documents(self, token):
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM receipts WHERE token = ?", (token,)).fetchone()
            return dict(row) if row else None

    def paynow_received(self, invoice):
        with closing(self._connect()) as db:
            return self._paynow_received(db, invoice["number"])

    @staticmethod
    def _paynow_received(db, number):
        return sum((Decimal(row["amount"]) for row in db.execute("""
            SELECT amount FROM payment_attempts
            WHERE number = ? AND kind = 'PAYNOW' AND result IN ('PARTIAL', 'MATCHED')
        """, (number,))), Decimal("0.00"))

    def request_cancellation(self, phone, invoice, on, reason):
        with closing(self._connect()) as db, db:
            db.execute("""
                INSERT INTO cancellation_requests VALUES (?, ?, ?, ?)
                ON CONFLICT(phone) DO UPDATE SET invoice_number = excluded.invoice_number,
                    requested_on = excluded.requested_on, reason = excluded.reason
            """, (phone, invoice["number"], on.isoformat(), self._mask(reason)))

    def pending_cancellation(self, phone):
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM cancellation_requests WHERE phone = ?", (phone,)).fetchone()
            return dict(row) if row else None

    def decline_cancellation(self, phone):
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM cancellation_requests WHERE phone = ?", (phone,))

    def confirm_cancellation(self, phone, invoice, on, make_credit_note, *, occurred_at=None):
        number = invoice["number"]
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            request = db.execute("""
                SELECT r.requested_on, r.reason FROM cancellation_requests r
                JOIN invoices i ON r.invoice_number = i.number AND i.phone = r.phone
                WHERE r.phone = ? AND i.number = ?
            """, (phone, number)).fetchone()
            if request is None:
                raise ValueError("Start a cancellation request before confirming it.")
            existing = db.execute("""
                SELECT number, token, refund FROM cancellations WHERE invoice_number = ?
            """, (number,)).fetchone()
            if existing:
                return dict(existing)
            if on >= date.fromisoformat(invoice["start_date"]):
                raise ValueError("The class has started. Cancellation and a refund are no longer available.")
            changed = db.execute("""
                UPDATE classes SET seats_taken = seats_taken - 1 WHERE class_id = ? AND seats_taken > 0
            """, (invoice["class_id"],)).rowcount
            if changed != 1:
                raise ValueError("I couldn’t release the saved class seat. Staff review is needed.")
            prefix = f"CN-{on.year}-"
            start = len(prefix) + 1
            sequence = db.execute("""
                SELECT coalesce(max(CAST(substr(number, ?) AS INTEGER)), 0) + 1
                FROM cancellations WHERE number LIKE ?
            """, (start, prefix + "%")).fetchone()[0]
            credit = f"{prefix}{sequence:04d}"
            refund = self._paynow_received(db, number)
            document = make_credit_note(credit, date.fromisoformat(request["requested_on"]), request["reason"], refund)
            token = secrets.token_hex(16)
            db.execute("""
                INSERT INTO cancellations (invoice_number, number, token, confirmed_on, refund, workbook,
                                           recipient, body, confirmed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (number, credit, token, on.isoformat(), str(refund), document.workbook,
                  document.recipient, document.body, occurred_at))
            return {"number": credit, "token": token, "refund": str(refund)}

    def credit_note(self, token):
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM cancellations WHERE token = ?", (token,)).fetchone()
            return dict(row) if row else None

    def invoice_file(self, token):
        with closing(self._connect()) as db:
            row = db.execute("SELECT number, workbook FROM invoices WHERE token = ?", (token,)).fetchone()
            return (row["number"], row["workbook"]) if row else None

    def invoice_email(self, token):
        with closing(self._connect()) as db:
            record = db.execute("""
                SELECT e.invoice_number, e.recipient, e.subject, e.body, e.pdf IS NOT NULL AS has_pdf
                FROM invoice_outbox e JOIN invoices i ON i.number = e.invoice_number
                WHERE i.token = ?
            """, (token,)).fetchone()
            return dict(record) if record else None

    def invoice_pdf(self, token):
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT i.number, e.pdf FROM invoices i JOIN invoice_outbox e ON e.invoice_number = i.number
                WHERE i.token = ? AND e.pdf IS NOT NULL
            """, (token,)).fetchone()
            return (row["number"], row["pdf"]) if row else None

    def queue_invoice_email(self, number, recipient, subject, body, pdf):
        with closing(self._connect()) as db, db:
            db.execute("""
                INSERT INTO invoice_outbox (invoice_number, recipient, subject, body, pdf)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(invoice_number) DO UPDATE SET pdf = coalesce(invoice_outbox.pdf, excluded.pdf)
            """, (number, recipient, subject, body, pdf))

    def issue_invoice(self, phone, class_id, on, due, amounts, make_workbook, *, occurred_at=None):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT number, due_on, nett, sfc, paynow, token
                FROM invoices WHERE phone = ? AND class_id = ?
            """, (phone, class_id)).fetchone()
            if existing:
                return dict(existing)
            changed = db.execute("""
                UPDATE classes SET seats_taken = seats_taken + 1
                WHERE class_id = ? AND seats_taken < capacity
            """, (class_id,)).rowcount
            if changed != 1:
                raise ValueError("That class no longer has a seat available. Please choose another class.")
            prefix = f"INV-{on.year}-"
            last = db.execute("""
                SELECT max(CAST(substr(number, ?) AS INTEGER)) FROM invoices WHERE number LIKE ?
            """, (len(prefix) + 1, prefix + "%")).fetchone()[0]
            number = f"{prefix}{(last or 0) + 1:04d}"
            record = {
                "number": number, "due_on": due.isoformat(), "nett": str(amounts.nett),
                "sfc": str(amounts.sfc), "paynow": str(amounts.paynow),
                "token": secrets.token_hex(16),
            }
            db.execute("""
                INSERT INTO invoices (number, phone, class_id, issued_on, due_on, nett, sfc,
                                      paynow, token, workbook, issued_at)
                VALUES (:number, :phone, :class_id, :issued_on, :due_on,
                    :nett, :sfc, :paynow, :token, :workbook, :issued_at)
            """, record | {"phone": phone, "class_id": class_id, "issued_on": on.isoformat(),
                            "workbook": make_workbook(number), "issued_at": occurred_at})
            db.execute("UPDATE leads SET status = 'CONVERTED' WHERE phone = ?", (phone,))
            return record

    def report_snapshot(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            queries = {
                "classes": "SELECT * FROM classes ORDER BY start_date, class_id",
                "invoices": """
                    SELECT i.number, i.class_id, i.issued_on, i.issued_at, i.due_on,
                           i.paynow, i.sfc, i.workbook, c.course_code, c.label, x.confirmed_on, x.confirmed_at
                    FROM invoices i JOIN classes c ON i.class_id = c.class_id
                    LEFT JOIN cancellations x ON x.invoice_number = i.number
                """,
                "payments": """
                    SELECT number, occurred_at, kind, amount, result FROM payment_attempts
                    WHERE result IN ('MATCHED', 'PARTIAL')
                """,
            }
            return {name: [dict(row) for row in db.execute(query)] for name, query in queries.items()}

    def save_weekly_report(self, report):
        with closing(self._connect()) as db, db:
            db.execute("""
                INSERT INTO weekly_reports (as_of, payload) VALUES (?, ?)
                ON CONFLICT(as_of) DO NOTHING
            """, (report["as_of"], json.dumps(report, ensure_ascii=False)))
            row = db.execute("SELECT payload FROM weekly_reports WHERE as_of = ?", (report["as_of"],)).fetchone()
            return json.loads(row["payload"])

    def latest_weekly_report(self):
        with closing(self._connect()) as db:
            row = db.execute("SELECT payload FROM weekly_reports ORDER BY as_of DESC LIMIT 1").fetchone()
            return json.loads(row["payload"]) if row else None

    def interests(self, phone):
        with closing(self._connect()) as db:
            return [row["course"] for row in db.execute(
                "SELECT course FROM interests WHERE phone = ? ORDER BY id", (phone,))]

    def active_course(self, phone):
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT value FROM conversation_context WHERE phone = ?", (phone,)).fetchone()
            return row["value"] if row else None

    def history(self, phone):
        with closing(self._connect()) as db:
            return [dict(row) for row in db.execute("""
                SELECT occurred_at, role, body FROM messages
                WHERE phone = ? ORDER BY occurred_at, id
            """, (phone,))]

    @staticmethod
    def _mask(text):
        return IDENTIFIER.sub(lambda match: f"{match[1]}****{match[2]}", text)

    def _record(self, db, phone, occurred_at, role, body):
        db.execute("INSERT INTO messages (phone, occurred_at, role, body) VALUES (?, ?, ?, ?)",
                   (phone, occurred_at, role, self._mask(body)))
