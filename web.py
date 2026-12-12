"""Local enquiry chat and S01 replay. Run with Python 3.10+."""
import argparse
import base64
import binascii
from contextlib import ExitStack
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from cancellations import CREDIT_ROUTE

from enquiries import Enquiries
from invoice import INVOICE_ROUTE
from receipts import RECEIPT_ROUTE
from reports import SINGAPORE, format_email, generate as generate_report
from replay import Event, load_events, replay
from retrieval import KnowledgeBase
from state import PHONE, State

CHAT_PAGE = Path(__file__).with_name("chat.html")


def application(kit, pdf, database, engine="offline", pdf_engine="off", ocr=None):
    state = State(database)
    state.import_schedule(kit / "seed_data" / "class_schedule.csv")
    state.import_certificates(kit / "seed_data" / "certificate_register.csv")
    pdf_export = None
    if pdf_engine == "excel":
        from excel_pdf import export_pdf

        pdf_export = export_pdf
    enquiries = Enquiries(KnowledgeBase(kit / "knowledge_base", pdf), state, pdf_export, ocr)
    if engine == "langgraph":
        from enquiry_graph import GraphEnquiries

        return GraphEnquiries(enquiries)
    return enquiries


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def log_request(self, code="-", size="-"):
            if any(route.fullmatch(self.path) for route in (INVOICE_ROUTE, RECEIPT_ROUTE, CREDIT_ROUTE)):
                self.log_message('"%s /[document] %s" %s %s',
                                 self.command, self.request_version, code, size)
            else:
                super().log_request(code, size)

        def send_content(self, status, content_type, body):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, status, payload):
            self.send_content(status, "application/json; charset=utf-8",
                              json.dumps(payload).encode("utf-8"))

        def do_GET(self):
            if self.path == "/admin/report":
                self.send_report_page(app.state.latest_weekly_report())
                return
            if match := INVOICE_ROUTE.fullmatch(self.path):
                self.send_invoice(*match.groups())
                return
            if match := RECEIPT_ROUTE.fullmatch(self.path):
                self.send_receipt(*match.groups())
                return
            if match := CREDIT_ROUTE.fullmatch(self.path):
                self.send_credit_note(*match.groups())
                return
            if self.path != "/":
                self.send_json(404, {"error": "Page not found."})
                return
            self.send_content(200, "text/html; charset=utf-8", CHAT_PAGE.read_bytes())

        def send_invoice(self, token, view):
            if view == "email":
                if email := app.state.invoice_email(token):
                    link = f"/invoice/{token}/pdf" if email["has_pdf"] else f"/invoice/{token}"
                    attachment_type = "PDF" if email["has_pdf"] else "Excel workbook"
                    page = (
                        '<!doctype html><html lang="en"><meta charset="utf-8">'
                        '<meta name="viewport" content="width=device-width,initial-scale=1">'
                        '<title>Simulated invoice email</title>'
                        '<main style="max-width:640px;margin:3rem auto;padding:0 1rem;font:16px system-ui">'
                        '<h1>Simulated invoice email</h1><p>Available in this local demo.</p>'
                        f'<dl><dt>To</dt><dd>{escape(email["recipient"])}</dd>'
                        f'<dt>Subject</dt><dd>{escape(email["subject"])}</dd></dl>'
                        f'<p>{escape(email["body"])}</p>'
                        f'<p><a href="{link}">Download attachment ({attachment_type})</a></p>'
                        '<p><a href="/">Return to chat</a></p></main></html>'
                    )
                    self.send_content(200, "text/html; charset=utf-8", page.encode())
                    return
            else:
                attachment = app.state.invoice_pdf(token) if view == "pdf" else app.state.invoice_file(token)
                if attachment:
                    number, content = attachment
                    suffix = "pdf" if view == "pdf" else "xlsx"
                    content_type = ("application/pdf" if view == "pdf" else
                                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
                    self.send_response(200)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Disposition", f'attachment; filename="{number}.{suffix}"')
                    self.send_header("Content-Length", str(len(content)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(content)
                    return
            self.send_json(404, {"error": "Invoice or attachment not found."})

        def send_receipt(self, token, view):
            receipt = app.state.receipt_documents(token)
            if receipt is None:
                self.send_json(404, {"error": "Receipt or attachment not found."})
                return
            if view == "emails":
                recipient = escape(receipt["recipient"])
                number = escape(receipt["number"])
                invoice = escape(receipt["invoice_number"])
                page = (
                    '<!doctype html><html lang="en"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width,initial-scale=1">'
                    '<title>Simulated enrolment emails</title>'
                    '<main style="max-width:640px;margin:3rem auto;padding:0 1rem;font:16px system-ui">'
                    '<h1>Simulated enrolment emails</h1><p>Available in this local demo.</p>'
                    f'<article><h2>Receipt {number}</h2><p>To: {recipient}<br>Cc: Accounts</p>'
                    f'<p>{escape(receipt["receipt_body"])}</p>'
                    f'<p><a href="/receipt/{token}">Download receipt workbook</a></p></article>'
                    f'<article><h2>Enrolment Confirmed for {invoice}</h2><p>To: {recipient}</p>'
                    f'<p>{escape(receipt["confirmation_body"])}</p>'
                    f'<p><a href="/receipt/{token}/joining">Download Joining Instructions (PDF)</a></p></article>'
                    '<p><a href="/">Return to chat</a></p></main></html>'
                )
                self.send_content(200, "text/html; charset=utf-8", page.encode())
                return
            if view == "joining":
                name, content_type, content = "Joining-Instructions.pdf", "application/pdf", receipt["joining"]
            else:
                name = receipt["number"] + ".xlsx"
                content_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                content = receipt["workbook"]
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def send_credit_note(self, token, view):
            note = app.state.credit_note(token)
            if note is None:
                self.send_json(404, {"error": "Credit note not found."})
                return
            if view == "email":
                page = (
                    '<!doctype html><html lang="en"><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width,initial-scale=1">'
                    '<title>Simulated credit note email</title>'
                    '<main style="max-width:640px;margin:3rem auto;padding:0 1rem;font:16px system-ui">'
                    '<h1>Simulated credit note email</h1><p>Available in this local demo.</p>'
                    f'<h2>Credit Note {escape(note["number"])}</h2>'
                    f'<p>To: {escape(note["recipient"])}<br>Cc: Course Administration Executive, Accounts</p>'
                    f'<p>{escape(note["body"])}</p>'
                    f'<p><a href="/credit-note/{token}">Download credit note workbook</a></p>'
                    '<p><a href="/">Return to chat</a></p></main></html>'
                )
                self.send_content(200, "text/html; charset=utf-8", page.encode())
                return
            content = note["workbook"]
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            self.send_header("Content-Disposition", f'attachment; filename="{note["number"]}.xlsx"')
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self):
            if self.path == "/admin/report":
                report = generate_report(app.state, datetime.now(SINGAPORE))
                if self.headers.get_content_type() == "application/json":
                    self.send_json(200, report)
                else:
                    self.send_report_page(report)
                return
            if self.path != "/chat":
                self.send_json(404, {"error": "Page not found."})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 1 <= size <= 4 * 1024 * 1024 + 8192:
                    raise ValueError
                data = json.loads(self.rfile.read(size))
                phone, message = data["phone"], data["message"].strip()
                encoded = data.get("image")
                image = base64.b64decode(encoded, validate=True) if encoded else None
                if not PHONE.fullmatch(phone) or len(message) > 2000 or not (message or image):
                    raise ValueError
                if image and (len(image) > 3 * 1024 * 1024 or
                              not image.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n"))):
                    raise ValueError
            except (ValueError, TypeError, KeyError, AttributeError, binascii.Error):
                self.send_json(400, {"error": "Enter an international phone number and a message or JPG/PNG up to 3 MB."})
                return
            with ExitStack() as cleanup:
                path = None
                if image:
                    directory = cleanup.enter_context(TemporaryDirectory())
                    suffix = ".png" if image.startswith(b"\x89PNG") else ".jpg"
                    path = Path(directory) / ("evidence" + suffix)
                    path.write_bytes(image)
                event = Event(1, "msg", datetime.now(SINGAPORE), phone, message, image=path)
                self.send_json(200, {"reply": app.receive(event)})

        def send_report_page(self, report):
            preview = ("<pre>" + escape(format_email(report)) + "</pre>") if report else (
                "<p>No report has been generated for this demo yet.</p>"
            )
            page = (
                '<!doctype html><html lang="en"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>Weekly staff report</title>'
                '<style>body{max-width:900px;margin:2rem auto;padding:0 1rem;font:16px system-ui}'
                'pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f0f5f3;padding:1rem}'
                'button{font:inherit;padding:.45rem .75rem}</style>'
                '<main><h1>Weekly staff report</h1><p>Simulated outbox · Local demo</p>'
                '<form method="post" action="/admin/report"><button>Generate report</button></form>'
                f'{preview}<p><a href="/">Return to chat</a></p></main></html>'
            )
            self.send_content(200, "text/html; charset=utf-8", page.encode())

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--pdftotext", default=os.environ.get("PDFTOTEXT", "pdftotext"))
    parser.add_argument("--db", type=Path, default=Path("cadc-demo.sqlite"))
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--scenario", type=Path)
    parser.add_argument("--report", action="store_true", help="Generate a local report and exit")
    parser.add_argument("--engine", choices=("offline", "langgraph"), default="offline")
    parser.add_argument("--invoice-pdf", choices=("off", "excel"), default="off")
    parser.add_argument("--ocr", default=os.environ.get("TESSERACT"), help="Path to a local Tesseract executable")
    args = parser.parse_args()
    if args.engine == "langgraph":
        try:
            import langgraph.graph
        except ModuleNotFoundError as error:
            parser.error(f"LangGraph dependency unavailable ({error.name}). "
                         "Install requirements.txt or use --engine offline.")
        except ImportError as error:
            parser.error(f"LangGraph could not start: {error} "
                         "Use --engine offline to continue local testing.")
    if args.scenario:
        with TemporaryDirectory() as directory:
            app = application(args.kit, args.pdftotext, Path(directory) / "replay.sqlite",
                              args.engine, args.invoice_pdf, args.ocr)
            events = load_events(args.scenario, args.kit / "simulator" / "media")
            for event, reply in replay(events, app.receive,
                                       lambda event: format_email(generate_report(app.state, event.at)),
                                       lambda event: None):
                if reply:
                    print(f"{event.number}. {event.at.isoformat()}\n{reply}\n")
        return
    app = application(args.kit, args.pdftotext, args.db, args.engine, args.invoice_pdf, args.ocr)
    if args.report:
        print(format_email(generate_report(app.state, datetime.now(SINGAPORE))))
        return
    with HTTPServer(("127.0.0.1", args.port), make_handler(app)) as server:
        print(f"Open http://127.0.0.1:{args.port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
