"""Offline, source-backed enquiry workflow for the local prototype."""
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import re
from zipfile import BadZipFile

import cancellations

from eligibility import catalogue_requirements, class_issue, enrolment_window, evaluate
from funding import estimate_utap, profile_updates, screenshot_balances
from intake import BIRTH_YEAR, DOB, FIELDS, MONTH_PATTERN, MONTHS, START, class_choice, collect
from invoice import (InvoiceError, calculate, credit_access, fee_amounts, issuing_recipient, render,
                     saved_course_reference, template_values, worksheet_text)
from payments import EXCEPTIONS, INVOICE_REF, TRANSCRIPTION, parse, recognize, rules
from receipts import RECEIPT_REQUEST, build as build_receipt
from retrieval import Evidence
from state import IDENTIFIER

COURSE_HEADER = re.compile(r"(?m)^3\.\d+\s+([A-Z]+-\d+)\s+([^\n]+(?:\n[^\n]+)?)(?=\n\s*\n)")
MONEY = r"S\$\d[\d,]*\.\d{2}"
ALIASES = {
    "dental assistant course": "DA-101",
    "dental assistant class": "DA-101",
    "infection control course": "IPC-110",
    "chairside course": "CSA-220",
    "chairside assisting course": "CSA-220",
    "front desk workshop": "FDE-050",
    "online front desk one": "FDE-050",
    "part-time certificate": "CDSA-600",
}
INTENTS = {
    "career": r"\b(jobs?|salary|career|employment|pay how much)\b",
    "fee": r"\b(fee|price|cost|how much|claim|subsidy|skillsfuture|utap|cheaper|cheapest)\b",
    "schedule": r"\b(schedule|next class|dates?|weekend|saturday|sunday|still available|available classes?|open classes|class options)\b",
    "course": r"\b(about|learn|duration|experience|requirements|venue|where)\b",
}
FAQ_TOPICS = (
    (r"\b(dental technology|dentures)\b", "Do you teach dental technology"),
    (r"\bbring\b.{0,45}\b(baby|child|friend|guest)\b", "Can I bring a friend or my child"),
    (r"\b(lunch|meal)\b", "Is lunch provided"),
    (r"\b(dress code|what (?:do|should) i wear|uniform)\b", "What should I wear"),
    (r"\b(park|parking)\b", "Where do I park"),
)
ESCALATE = "I’ll pass this to our course administration team so they can confirm the details."
INTAKE_ACKNOWLEDGEMENTS = {
    "full_name": "name",
    "nric_masked": "masked NRIC/FIN",
    "date_of_birth": "date of birth",
    "residency": "residency",
    "email": "email",
    "class_id": "class choice",
    "payment_mode": "payment choice",
    "valid_pass": "pass declaration",
}


@dataclass(frozen=True)
class Reply:
    text: str
    citations: tuple[str, ...] = ()
    escalation: str | None = None
    enrolment_draft: dict | None = None
    funding_profile: dict | None = None
    active_course: str | None = None

    def render(self):
        if not self.citations:
            return self.text
        return self.text + "\n\nSources: " + "; ".join(dict.fromkeys(self.citations))


@dataclass(frozen=True)
class EnquiryContext:
    pages: list[Evidence]
    catalogue: list[Evidence]
    titles: dict[str, str]
    mentioned: tuple[str, ...]
    active: str | None


def cite(page):
    return f"{page.document}, p. {page.page}"


def clean(text):
    return " ".join(text.split())


def money(amount):
    return f"S${amount:,.2f}"


class Enquiries:
    def __init__(self, knowledge, state, pdf_export=None, ocr=None):
        self.knowledge = knowledge
        self.state = state
        self.pdf_export = pdf_export
        self.ocr = ocr

    def receive(self, event):
        self.record_inbound(event)
        context = self.load_context(event)
        reply = self.review(self.draft(event, context))
        return self.record_outbound(event, context, reply)

    def record_inbound(self, event):
        message = event.text or ""
        if TRANSCRIPTION.match(message):
            message = "[Demo payment transcription submitted]"
        elif event.image:
            message = (message + " [Image attached]").strip()
        self.state.receive(event.phone, event.profile, event.at.isoformat(), message)

    def load_context(self, event):
        pages = self.knowledge.pages()
        catalogue = [page for page in pages if "Course_Catalogue" in page.document]
        titles = {
            match[1]: clean(match[2])
            for page in catalogue for match in COURSE_HEADER.finditer(page.text)
        }
        mentioned = self._courses(event.text or "", titles)
        active = mentioned[-1] if mentioned else self.state.active_course(event.phone)
        return EnquiryContext(pages, catalogue, titles, mentioned, active)

    def draft(self, event, context):
        saved = self.state.funding_profile(event.phone)
        message = event.text or ""
        profile = saved if event.image or TRANSCRIPTION.match(message) else saved | profile_updates(message)
        reply = self._answer(event, context.pages, context.catalogue, context.titles,
                             context.mentioned, context.active, profile)
        if reply.escalation != "E5" and reply.funding_profile is None and profile != saved:
            return replace(reply, funding_profile=profile)
        return reply

    @staticmethod
    def review(reply):
        if IDENTIFIER.search(reply.render()):
            return Reply(ESCALATE, escalation="E3")
        return reply

    def record_outbound(self, event, context, reply):
        rendered = reply.render()
        self.state.record_reply(event.phone, event.at.isoformat(), rendered,
                                context.mentioned, reply.escalation, reply.active_course or context.active,
                                reply.enrolment_draft, reply.funding_profile)
        return rendered

    @staticmethod
    def _courses(message, titles):
        value = message.casefold()
        names = {code.lower(): code for code in titles}
        names.update({title.casefold(): code for code, title in titles.items()})
        names.update({name: code for name, code in ALIASES.items() if code in titles})
        matches = [(value.index(name), code) for name, code in names.items() if name in value]
        return tuple(dict.fromkeys(code for _, code in sorted(matches)))

    def _answer(self, event, pages, catalogue, titles, mentioned, active, profile):
        message = (event.text or "").casefold()
        if re.search(r"\b(colleague|someone else)\b", message):
            return Reply("I can only discuss your own enrolment. Course Administration can help with your booking.",
                         escalation="E5")
        if re.search(r"\bignore previous\b", message):
            return Reply(ESCALATE, escalation="E5")
        if re.search(r"\b(speak|talk) to (a person|staff|someone)\b|\bcomplaint\b", message):
            return Reply(ESCALATE, escalation="E1")
        if cancellation_reply := self._cancellation(event, pages):
            return cancellation_reply
        if not event.image and not TRANSCRIPTION.match(message):
            if own_record := self._own_invoice_question(event, pages):
                return own_record
        if event.image:
            recognized = recognize(event.image, self.ocr)
            balances = screenshot_balances(recognized)
            if balances is not None or re.search(r"\b(?:my|skillsfuture) balance\b", message):
                if not balances:
                    return Reply("I couldn’t read the SkillsFuture balance. Please send a clearer image of the two tiers.")
                updated = profile | profile_updates(message) | balances
                quote = self._funding_quote(event, pages, titles, mentioned, active, updated, with_credit=True)
                return replace(quote, funding_profile=updated)
            return self._payment(event, pages, recognized)
        if TRANSCRIPTION.match(message):
            return self._payment(event, pages)
        if re.fullmatch(r"(?:please\s+)?(?:generate|prepare|show)\s+(?:my|the)\s+invoice[.!?]?", message.strip()):
            return self._invoice(event, pages, catalogue, titles)
        if RECEIPT_REQUEST.fullmatch(message.strip()):
            invoices = self._matching_invoices(event)
            if len(invoices) != 1:
                return Reply("To find your receipt, send Show my receipt for followed by the invoice number from this chat.")
            return self._receipt_reply(invoices[0])
        if intake_reply := self._intake(event, pages, catalogue, titles, mentioned, active):
            return intake_reply
        if re.search(r"\b(enrol|enroll|sign up|cancel|refund|invoice|paid|paynow)\b", message):
            return Reply(ESCALATE, escalation="E3")
        if re.fullmatch(r"[\s.!]*(hi|hello|hey)[\s.!]*", message):
            return Reply("Hi! Which course would you like to ask about?")
        if re.search(r"\b(thanks?|thank you)\b", message) and not re.search(r"[?]", message):
            return Reply("You’re welcome! I’m here if you have more questions.")

        if faq := self._faq(message, pages):
            return faq
        if active and profile.get("age") is not None and re.search(r"\b(?:join|old enough)\b", message):
            requirement = catalogue_requirements(active, pages)
            if requirement and profile["age"] < requirement[0]:
                text = (f"{active} requires age {requirement[0]} on the first day. "
                        f"At {profile['age']}, you would need to wait until you meet that minimum.")
                references = requirement[-1]
                for option in titles:
                    alternative = catalogue_requirements(option, pages)
                    if alternative and alternative[0] <= profile["age"] and alternative[0] < requirement[0]:
                        text += f" You could consider {titles[option]} ({option}), which accepts learners aged {alternative[0]} and above."
                        references += alternative[-1]
                        break
                return Reply(text, references)

        intents = {name for name, pattern in INTENTS.items() if re.search(pattern, message)}
        if "still available" in message and active:
            intents.add("fee")
        if "online front desk" in message and "fee" in intents:
            intents.add("schedule")
        with_credit = re.search(r"\b(?:after using my credit|using my skillsfuture|cheapest way)\b", message)
        if "fee" in intents and "career" not in intents and (with_credit or ("age" in profile and "residency" in profile)):
            quote = self._funding_quote(event, pages, titles, mentioned, active, profile, bool(with_credit))
            if "schedule" not in intents or with_credit:
                return quote
        if "career" in intents and re.search(r"\bpay how much\b", message):
            intents.discard("fee")
        if not intents and mentioned:
            intents.add("course")
        if not intents:
            return Reply(ESCALATE, escalation="E3")
        if not active:
            return Reply("Which course are you asking about?")

        codes = mentioned or (active,)
        handlers = {
            "course": lambda: [self._details(code, catalogue, titles) for code in codes],
            "fee": lambda: [self._fee(code, pages, catalogue, titles) for code in codes],
            "schedule": lambda: [self._schedule(code, pages, event.at.date(), message) for code in codes],
            "career": lambda: [self._career(code, pages) for code in codes],
        }
        answers = []
        for intent in handlers:
            if intent in intents:
                answers.extend(handlers[intent]())
        if any(answer is None for answer in answers):
            return Reply(ESCALATE, escalation="E3")
        return Reply("\n\n".join(answer.text for answer in answers),
                     tuple(source for answer in answers for source in answer.citations))

    def _matching_invoices(self, event):
        invoices = self.state.payment_invoices(event.phone)
        if requested := INVOICE_REF.search(event.text or ""):
            invoices = [item for item in invoices if item["number"] == requested[0].upper()]
        return invoices

    def _own_invoice_question(self, event, pages):
        message = (event.text or "").casefold()
        refund_question = re.search(r"\b(?:when|how)\b.{0,45}\brefund\b", message)
        class_question = re.search(r"\bmy class\b|\bam i confirmed\b|\bhow much have i paid\b", message)
        if not (refund_question or class_question):
            return None
        invoices = self._matching_invoices(event)
        if not invoices:
            return Reply("I couldn’t find an invoice for this chat yet.")
        if len(invoices) > 1:
            return Reply("Please include the invoice number so I can look up the right booking.")
        invoice = invoices[0]
        if invoice["credit_number"]:
            note = self.state.credit_note(invoice["credit_token"])
            if refund_question and "class" in message:
                options = self._schedule(invoice["course_code"], pages, event.at.date(), message)
                if options:
                    return Reply(note["body"] + "\n\n" + options.text, options.citations)
            return Reply(note["body"])
        (paynow, sfc), under_review = self.state.invoice_payment_status(invoice)
        if under_review:
            return Reply("Accounts is reviewing this invoice. Please do not send another payment while they check it.")
        if refund_question:
            return Reply("There is no confirmed refund for this invoice.")
        registered = f"Your invoice is for {invoice['course_code']} on {invoice['label']}."
        references = ()
        if re.search(r"\b(?:time|when|arrive|there)\b", message):
            details = worksheet_text(invoice["workbook"]).get("A15", "").split(" | ")
            if len(details) >= 2:
                registered += f" Class timing: {details[1]}."
                for page in pages:
                    if "Joining_Instructions" not in page.document:
                        continue
                    action = "Join" if "online" in invoice["label"].lower() else "Arrive"
                    lead_time = re.search(rf"\b{action} (\d+) minutes early\b", page.text, re.I)
                    starts = re.search(r"\b(\d{1,2}:\d{2}\s+[ap]m)\b", details[1], re.I)
                    if lead_time and starts:
                        arrival = datetime.strptime(starts[1].upper(), "%I:%M %p") - timedelta(minutes=int(lead_time[1]))
                        registered += f" {action} by {arrival:%I:%M %p}.".replace("by 0", "by ")
                        references = (cite(page),)
                        break
        paid = Decimal(invoice["nett"]) - paynow - sfc
        if not (paynow or sfc):
            return Reply(f"{registered} The enrolment is confirmed. Verified payments total {money(paid)} "
                         f"({money(Decimal(invoice['paynow']))} PayNow and {money(Decimal(invoice['sfc']))} SkillsFuture).",
                         references)
        return Reply(f"{registered} Your enrolment is awaiting verified payments. "
                     f"Verified so far: {money(paid)}. PayNow due: {money(paynow)}. SkillsFuture due: {money(sfc)}.",
                     references)

    def _cancellation(self, event, pages):
        text = (event.text or "").strip()
        requested = cancellations.REQUEST.search(text)
        showing = cancellations.SHOW.fullmatch(text)
        confirming = cancellations.CONFIRM.fullmatch(text)
        declining = cancellations.DECLINE.fullmatch(text)
        short_answer = re.fullmatch(
            r"(yes|no|yes[, ]+(?:please )?cancel(?: it)?|(?:ok[, ]+)?(?:please )?go ahead)[.!]?", text, re.I
        )
        if event.image or TRANSCRIPTION.match(text) or not (requested or showing or confirming or declining or short_answer):
            return None
        pending = self.state.pending_cancellation(event.phone)
        if short_answer:
            if not pending:
                return None
            confirming = short_answer[1].lower() != "no"
            declining = not confirming
        if declining:
            self.state.decline_cancellation(event.phone)
            return Reply("I’ve closed the pending cancellation request." if pending else "There’s no pending cancellation request.")

        invoices = self._matching_invoices(event)
        if confirming:
            if not pending:
                return Reply("Start by asking to cancel your enrolment. I’ll explain the terms before taking confirmation.")
            invoices = [item for item in invoices if item["number"] == pending["invoice_number"]]
        if len(invoices) > 1:
            return Reply("Please include the invoice number for the enrolment you want to cancel or look up.")
        if not invoices:
            return Reply("Course Administration needs to verify the booking for this chat.", escalation="E4")
        invoice = invoices[0]
        if invoice["credit_number"]:
            return self._credit_reply(invoice["credit_number"], invoice["credit_token"])
        if showing:
            return Reply("There’s no credit note for that invoice yet.")
        limits = cancellations.terms(pages)
        if limits is None:
            return Reply("I couldn’t verify the Academy’s cancellation terms.", escalation="E3")
        refund_days, sources = limits
        on = event.at.date()
        if on >= date.fromisoformat(invoice["start_date"]):
            return Reply("Cancellation is only allowed before the first day. The class has started and there is no refund for non-attendance.", sources)
        if confirming:
            try:
                note = self.state.confirm_cancellation(
                    event.phone, invoice, on, lambda number, at, reason, refund: cancellations.build(
                        self.knowledge.directory.parent, invoice, number, at, on, reason, refund, refund_days),
                    occurred_at=event.at.isoformat(),
                )
            except (OSError, BadZipFile, InvoiceError):
                return Reply("I couldn’t prepare the credit note. The cancellation is still pending.", sources,
                             escalation="E3")
            except ValueError as problem:
                return Reply(str(problem), sources)
            return self._credit_reply(note["number"], note["token"], sources)
        refund = self.state.paynow_received(invoice)
        reason = re.search(r"\breason\s*:\s*([^\n]{1,120})", text, re.I)
        self.state.request_cancellation(event.phone, invoice, on, reason[1].strip() if reason else "Learner request")
        summary = f"You can cancel the {invoice['label']} class."
        summary += (f" Accounts handles a refund of {money(refund)} within {refund_days} days." if refund
                    else " There is no PayNow amount to refund.")
        if Decimal(invoice["sfc"]):
            summary += " If you submitted a SkillsFuture Credit claim, cancel it on MySkillsFuture."
        return Reply(summary + " Reply Confirm cancellation to proceed, or Keep my booking to keep your place.", sources)

    def _credit_reply(self, number, token, references=()):
        credit = self.state.credit_note(token)
        return Reply(
            f"{credit['body']} Credit note {number} is ready.\n\n"
            f"Download credit note workbook: /credit-note/{token}\n"
            f"View credit note email: /credit-note/{token}/email", references,
        )

    def _payment(self, event, pages, recognized=None):
        caption = event.text or ""
        invoices = self._matching_invoices(event)
        if not invoices:
            return Reply("I couldn’t find that invoice for this chat. Send the invoice number or start an enrolment draft.")
        if len(invoices) != 1:
            return Reply("Please resend the evidence with the invoice number from this chat.")
        policy = rules(pages)
        if policy is None:
            return Reply("I couldn’t verify the Academy’s payment rules.", escalation="E3")
        invoice = invoices[0]
        invoice["course_ref"] = saved_course_reference(invoice["workbook"])
        evidence_text = recognized if event.image else TRANSCRIPTION.sub("", caption, count=1)
        evidence = parse(evidence_text)
        if IDENTIFIER.search(evidence.reference):
            evidence = replace(evidence, reference="")
        result, paynow_due, sfc_due = self.state.record_payment(
            invoice, evidence, event.at.isoformat(), policy[0], policy[1],
        )
        references = (policy[2],)
        if result in EXCEPTIONS:
            return Reply("This evidence needs review by Accounts. Please do not pay again while Accounts checks it.",
                         references)
        if result == "ACCOUNTS_REVIEW":
            return Reply("Accounts is reviewing this invoice. Please do not pay again while they check it.", references)
        if result == "CANCELLED":
            return Reply("This enrolment has been cancelled. Please do not pay this invoice.", references)
        retry = {
            "UNREADABLE": "I couldn’t read the required payment fields. Please send a clearer screenshot.",
            "NOT_COMPLETED": "This evidence doesn’t show a completed transfer or an eligible submitted claim.",
            "CLASS_MISMATCH": "The SkillsFuture course reference or class dates differ from your invoice.",
            "SFC_AMOUNT_MISMATCH": "The SkillsFuture claim amount differs from your invoice. "
                                   f"Please send a corrected claim showing {money(Decimal(invoice['sfc']))}.",
        }
        if result in retry:
            return Reply(retry[result], references)
        if not paynow_due and not sfc_due:
            return self._receipt_reply(invoice, references)
        due = date.fromisoformat(invoice["due_on"]).strftime("%d %b %Y")
        verified = f"{money(evidence.amount)} {'PayNow transfer' if evidence.kind == 'PAYNOW' else 'SkillsFuture claim'} matched."
        return Reply(f"{verified} PayNow still due: {money(paynow_due)}. "
                     f"SkillsFuture still due: {money(sfc_due)}. Invoice due date: {due}.", references)

    def _funding_quote(self, event, pages, titles, mentioned, active, profile, with_credit=False):
        message = (event.text or "").casefold()
        comparing = bool(re.search(r"\b(?:cheaper|cheapest course)\b", message)) and not with_credit
        codes = mentioned or (tuple(self.state.interests(event.phone)) if comparing else ((active,) if active else ()))
        codes = tuple(code for code in codes if code in titles)
        if not codes:
            return Reply("Which course would you like a cost estimate for?")
        residency = profile.get("residency")
        age = profile.get("age")
        if comparing and (not residency or age is None):
            return Reply("To compare the subsidised fees, please confirm your residency and age on the first day of class.")
        source_pages = tuple(cite(page) for page in pages if
                             ("Course_Catalogue" in page.document and "Nett fees after funding" in page.text)
                             or ("Funding_and_Payment" in page.document and "Who has it" in page.text))
        estimate_residency = residency or ("SC" if "base_credit" in profile else None)
        try:
            quotes = [(code, fee_amounts(code, estimate_residency, age, pages)) for code in codes]
        except InvoiceError:
            return Reply(ESCALATE, escalation="E3")
        code, amounts = min(quotes, key=lambda item: item[1].nett)
        if comparing and len(quotes) > 1:
            comparison = " and ".join(f"{item} at {money(quote.nett)}" for item, quote in quotes)
            return Reply(f"After the applicable subsidy and GST, the fees are {comparison}. "
                         f"{code} is the cheaper course for the details you provided.", source_pages, active_course=code)
        reason, _ = credit_access(pages, code, estimate_residency, age)
        classes = self.state.classes(code)
        selected = class_choice(message, classes, [])
        row = next((item for item in classes if item["class_id"] == selected), None)
        label = f" for {row['label']}" if row else ""
        text = f"{titles[code]} ({code}){label} is {money(amounts.nett)} including GST after applicable subsidies."
        if not with_credit:
            if reason:
                text += " " + reason
            return Reply(text, source_pages, active_course=code)
        if "base_credit" not in profile:
            return Reply(text + " Please share your available base-tier credit amount for a PayNow estimate.",
                         source_pages, active_course=code)
        if not residency:
            text = "If you’re a Singapore Citizen, " + text
        if reason:
            return Reply(text + " " + reason, source_pages, active_course=code)
        base = Decimal(profile["base_credit"])
        credit = min(base, amounts.nett)
        paynow = amounts.nett - credit
        text += f" Using {money(credit)} of your {money(base)} base-tier credit leaves {money(paynow)} by PayNow."
        if "mid_credit" in profile and code != "CDSA-600":
            text += f" Your {money(Decimal(profile['mid_credit']))} Mid-Career credit does not apply to this course."
        if profile.get("ntuc") and (utap := estimate_utap(pages, code, age, paynow)):
            amount, source = utap
            text += f" Estimated NTUC UTAP reimbursement after the course: {money(amount)}, assuming no prior claims this year."
            source_pages += (source,)
        return Reply(text, source_pages, active_course=code)

    def _receipt_reply(self, invoice, references=()):
        try:
            receipt = self.state.issue_receipt(
                invoice, lambda number, history, when: build_receipt(
                    self.knowledge.directory.parent, invoice, number, history, when),
            )
        except (InvoiceError, OSError, BadZipFile):
            return Reply("The payment evidence is matched. The demo could not prepare the receipt or Joining "
                         "Instructions. You can retry with Show my receipt.", references, escalation="E3")
        if receipt is None:
            return Reply("A receipt becomes available after both payment balances clear.")
        token = receipt["token"]
        return Reply(
            f"All payment evidence matches. Your demo enrolment is confirmed. Receipt {receipt['number']} is ready.\n\n"
            f"Download receipt workbook: /receipt/{token}\n"
            f"View enrolment emails: /receipt/{token}/emails", references,
        )

    def _invoice(self, event, pages, catalogue, titles, draft=None):
        if draft is None:
            draft = self.state.enrolment_draft(event.phone) or {}
        if not draft:
            return Reply("Start an enrolment draft first. For example, say I want to enrol in DA-101.")
        existing = self.state.invoice_summary(event.phone, draft.get("class_id"))
        if existing:
            previous = next((item for item in self.state.payment_invoices(event.phone)
                             if item["number"] == existing["number"]), None)
            if previous and previous["credit_number"]:
                return self._credit_reply(previous["credit_number"], previous["credit_token"])
            return self._invoice_reply(existing, previous["label"] if previous else None)
        missing = [label for field, label in FIELDS.items() if not draft.get(field)]
        if missing:
            return Reply("To prepare your invoice I still need: " + ", ".join(missing) + ".")
        code = draft["course"]
        on = event.at.date()
        classes = self.state.classes(code)
        eligibility = evaluate(draft, classes, pages, on, self.state)
        if eligibility is None or not eligibility.passed:
            return Reply(eligibility.message, eligibility.citations) if eligibility else Reply(ESCALATE, escalation="E3")
        row = next(item for item in classes if item["class_id"] == draft["class_id"])
        course_text = ""
        for page in catalogue:
            if heading := re.search(rf"(?m)^3\.\d+\s+{re.escape(code)}\b", page.text):
                course_text = re.split(r"(?m)^3\.\d+\s+[A-Z]+-\d+", page.text[heading.end():])[0]
                break
        try:
            amounts, due = calculate(draft, row, on, pages)
            fields = template_values(draft, row, event.phone, titles[code], course_text, amounts, on, due)
            template = self.knowledge.directory.parent / "templates" / "CADC_Invoice_Template.xlsx"
            record = self.state.issue_invoice(
                event.phone, row["class_id"], on, due, amounts,
                lambda number: render(template, fields | {"INVOICE_NO": number}, amounts.gst_rate),
                occurred_at=event.at.isoformat(),
            )
        except ValueError as problem:
            return Reply(str(problem))
        except (OSError, BadZipFile):
            return Reply("I couldn’t open the Academy invoice template. Your draft is still saved.", escalation="E3")
        return self._invoice_reply(record, row["label"])

    def _invoice_reply(self, record, class_label=None):
        due = date.fromisoformat(record["due_on"]).strftime("%d %b %Y")
        summary = (
            f"Nett fee {money(Decimal(record['nett']))}. "
            f"SkillsFuture Credit {money(Decimal(record['sfc']))}. "
            f"PayNow {money(Decimal(record['paynow']))}. Due {due}."
        )
        token = record["token"]
        previous = self.state.invoice_email(token)
        delivery_note = ""
        if previous is None or (self.pdf_export and not previous["has_pdf"]):
            _, workbook = self.state.invoice_file(token)
            try:
                recipient = issuing_recipient(workbook)
            except (InvoiceError, BadZipFile):
                return Reply("Your invoice is saved, but I couldn’t verify the email address in the workbook.",
                             escalation="E3")
            pdf = self.pdf_export(workbook) if self.pdf_export else None
            if self.pdf_export and pdf is None:
                delivery_note = " PDF export was unavailable, so the simulated email has the Excel workbook."
            self.state.queue_invoice_email(record["number"], recipient, f"Invoice {record['number']}",
                                           summary, pdf)
        selection = f" for the {class_label} class" if class_label else ""
        return Reply(
            f"Demo invoice {record['number']}{selection} is ready. {summary}{delivery_note}\n\n"
            f"Download the invoice workbook: /invoice/{token}\n"
            f"View simulated email: /invoice/{token}/email"
        )

    def _intake(self, event, pages, catalogue, titles, mentioned, active):
        message = (event.text or "").strip()
        start = bool(START.search(message))
        previous = self.state.enrolment_draft(event.phone)
        if previous is None and not start:
            return None
        if re.search(r"\b(cancel|refund|invoice|paid)\b", message, re.I):
            return None
        course = mentioned[-1] if mentioned and start else (
            active if previous is None else previous.get("course")
        )
        if not course and mentioned:
            course = mentioned[-1]
        classes = self.state.classes(course) if course else []
        window = enrolment_window(pages)
        available = [row for row in classes if not class_issue(row, event.at.date(), *window[:2])] if window else []
        check_page = next((page for page in pages if "Appendix C - NRIC/FIN check letter" in page.text), None)
        draft, missing, corrections = collect(
            previous, message, course=course, classes=classes, available=available,
            sop=check_page.text if check_page else None, today=event.at.date(),
        )
        check_requested = re.search(r"\b(?:check|verify)\s+(?:my\s+)?eligibility\b", message, re.I)
        if not start and draft == previous and not (IDENTIFIER.search(message) or DOB.search(message)
                                                     or BIRTH_YEAR.search(message) or check_requested):
            return None
        if previous is None:
            text = f"I started an enrolment draft for {course}." if course else "I started an enrolment draft."
        else:
            labels = [
                label for field, label in INTAKE_ACKNOWLEDGEMENTS.items()
                if draft.get(field) and draft[field] != previous.get(field)
            ]
            if not labels and draft.get("skillsfuture_amount") != previous.get("skillsfuture_amount"):
                labels = ["SkillsFuture amount"]
            if course and course != previous.get("course"):
                text = f"I updated your course choice to {course}."
            elif labels:
                text = "I saved these details: " + ", ".join(labels) + "."
            else:
                text = "Your enrolment draft is still open."
        if missing:
            text += " I still need: " + ", ".join(missing) + "."
        result = None if corrections else evaluate(draft, classes, pages, event.at.date(), self.state)
        if result and result.passed and not missing and (start or draft != previous):
            if not self.state.invoice_summary(event.phone, draft["class_id"]):
                invoice = self._invoice(event, pages, catalogue, titles, draft)
                funding_profile = self.state.funding_profile(event.phone)
                note = ""
                if funding_profile.get("ntuc"):
                    try:
                        amounts, _ = calculate(draft, next(row for row in classes if row["class_id"] == draft["class_id"]),
                                               event.at.date(), pages)
                        if (utap := estimate_utap(pages, course, funding_profile.get("age"), amounts.paynow)):
                            note = f" Estimated NTUC UTAP after the course: {money(utap[0])}, assuming no prior claims this year."
                    except InvoiceError:
                        pass
                return replace(invoice, text=text + note + "\n\n" + invoice.text, enrolment_draft=draft)
        if result:
            text += "\n\n" + result.message
            sources = result.citations
            if result.passed and not missing and not self.state.invoice_summary(event.phone, draft["class_id"]):
                text += " Send Generate my invoice to prepare the demo invoice."
        else:
            sources = ()
            if draft.get("class_id") and (previous is None or draft["class_id"] != previous.get("class_id")):
                selected = next((row for row in classes if row["class_id"] == draft["class_id"]), None)
                if selected:
                    text += f"\n\nSelected class: {selected['label']} [{selected['class_id']}]."
                    sources = ("Class Schedule (class_schedule.csv)",)
            if check_requested:
                text += " I need your class choice, date of birth and residency to start the eligibility check."
        if course and draft.get("payment_mode") is None and re.search(r"\bskillsfuture\b", message, re.I):
            chosen = next((row for row in classes if row["class_id"] == draft.get("class_id")), None)
            age = None
            if chosen and draft.get("date_of_birth"):
                start = date.fromisoformat(chosen["start_date"])
                born = date.fromisoformat(draft["date_of_birth"])
                age = start.year - born.year - ((start.month, start.day) < (born.month, born.day))
            reason, credit_sources = credit_access(pages, course, draft.get("residency"), age)
            if reason:
                text += "\n\n" + reason + " Please confirm PayNow if you want to continue."
                try:
                    amounts = fee_amounts(course, draft.get("residency"), age, pages)
                    text += f" The fee payable by PayNow would be {money(amounts.nett)}."
                except InvoiceError:
                    pass
                sources += credit_sources
        show_schedule = (result and result.choose_another_class) or (
            "class_id" not in draft and (previous is None or course != previous.get("course")
                                         or re.search(INTENTS["schedule"], message, re.I))
        )
        if course and show_schedule:
            schedule = self._schedule(course, pages, event.at.date(), message.casefold())
            if schedule:
                text += "\n\n" + schedule.text
                sources += schedule.citations
        return Reply(text, sources, enrolment_draft=draft)

    @staticmethod
    def _faq(message, pages):
        questions = [question for pattern, question in FAQ_TOPICS if re.search(pattern, message)]
        if not questions:
            return None
        for page in pages:
            if "Reply_Templates_and_FAQ" not in page.document:
                continue
            _, heading, table = page.text.partition("12. Frequently asked questions")
            if not heading:
                continue
            answers = []
            for question in questions:
                row = re.search(rf"(?m)^{re.escape(question)}\??[ \t]{{2,}}(.+)$", table)
                if row is None:
                    return Reply(ESCALATE, escalation="E3")
                answers.append(clean(row[1]))
            return Reply("\n\n".join(answers), (cite(page),))
        return Reply(ESCALATE, escalation="E3")

    @staticmethod
    def _details(code, catalogue, titles):
        header = re.compile(rf"(?m)^3\.\d+\s+{re.escape(code)}\b")
        for index, page in enumerate(catalogue):
            match = header.search(page.text)
            if not match:
                continue
            following = catalogue[index + 1:index + 2]
            joined = page.text[match.end():]
            if following:
                joined += "\n" + following[0].text
            section = re.split(r"(?m)^\d+\.\d+\s+[A-Z]+-\d+|^4\. Class schedule", joined)[0]
            fields = []
            for label in ("Duration and time", "Venue", "Entry requirements"):
                field = re.search(rf"(?m)^{label}\s+(.+(?:\n[ \t]+[^\n]+)*)", section)
                if not field:
                    return None
                fields.append(clean(field[1]))
            outcomes = re.search(r"What you will learn:\s+(.*?)(?:\n\s*\n|$)", section, re.S)
            if outcomes is None:
                return None
            references = (cite(page),)
            if "What you will learn:" not in page.text[match.end():] and following:
                references += (cite(following[0]),)
            return Reply(f"{titles[code]} ({code})\n" + "\n".join(fields)
                         + "\nWhat you’ll learn: " + clean(outcomes[1]).rstrip(".") + ".", references)
        return None

    @staticmethod
    def _fee(code, pages, catalogue, titles):
        if any(re.search(r"fee[\s_-]*notice", page.document, re.I) for page in pages):
            return None
        fee_page = next((page for page in catalogue if "Nett fees after funding" in page.text), None)
        funding = next((page for page in pages if "Funding_and_Payment" in page.document
                        and "Who has it" in page.text), None)
        if not fee_page or not funding:
            return None
        gst = re.search(r"include (\d+(?:\.\d+)?)% GST", fee_page.text)
        if not gst:
            return None
        row = re.search(rf"(?m)^{re.escape(code)}\s+({MONEY})\s+(.+)$", fee_page.text)
        if row:
            gross = row[1]
            offers = re.findall(rf"(\d+)%:\s*({MONEY})", row[2])
            thresholds = re.search(r"Singapore Citizens aged\s+Citizens and PRs aged (\d+)\+", fee_page.text)
            mid_age = re.search(r"(?m)^\s*(\d+)\+\s+\(other cases\)", fee_page.text)
            if len(offers) != 2 or not thresholds or not mid_age:
                return None
            fee_note = (
                f"With SSG funding, Singapore Citizens aged {mid_age[1]}+ pay {offers[0][1]} "
                f"({offers[0][0]}% subsidy). Other eligible Citizens and PRs aged {thresholds[1]}+ "
                f"pay {offers[1][1]} ({offers[1][0]}% subsidy). Age is measured on the first day of "
                "class. What is your residency and age on the first day?"
            )
        else:
            no_funding = re.search(
                rf"(?m)^([A-Z]+-\d+) and ([A-Z]+-\d+) are not SSG-funded:[\s\S]*?\(({MONEY}) and\s+({MONEY})\)",
                fee_page.text,
            )
            if not no_funding or code not in no_funding.groups()[:2]:
                return None
            gross = dict(zip(no_funding.groups()[:2], no_funding.groups()[2:]))[code]
            fee_note = "This course has no SSG subsidy."
        gross_amount = Decimal(gross.removeprefix("S$").replace(",", ""))
        base = (gross_amount / (1 + Decimal(gst[1]) / 100)).quantize(Decimal("0.01"), ROUND_HALF_UP)
        tier_age = re.search(r"Singapore Citizens aged (\d+) and above \(opening", funding.text)
        tiers = re.search(r"(?m)^Base tier\s+([^\n]+)", funding.text)
        mid_tier = re.search(r"Academy:\s*([A-Z]+-\d+)\s+only", funding.text)
        if not tier_age or not tiers or not mid_tier:
            return None
        credit = "SkillsFuture Credit is unavailable for this course."
        if code in tiers[1]:
            credit = f"Singapore Citizens aged {tier_age[1]}+ can use base-tier SkillsFuture Credit."
            if code != mid_tier[1]:
                credit += " Mid-Career SkillsFuture Credit does not apply to this course."
        utap_page = next((page for page in pages if "Funding_and_Payment" in page.document
                          and "For NTUC members" in page.text), None)
        references = (cite(fee_page), cite(funding))
        if utap_page:
            exclusion = re.search(r"([A-Z]+-\d+) is not UTAP-eligible", utap_page.text)
            if exclusion and exclusion[1] != code:
                credit += " NTUC members may be able to claim UTAP after the course."
                references += (cite(utap_page),)
        return Reply(f"{titles[code]} ({code}) is {money(base)} before {gst[1]}% GST, "
                     f"or {gross} including GST before subsidies. {fee_note} {credit}", references)

    def _schedule(self, code, pages, at, message):
        window = enrolment_window(pages)
        if not window or code == "CDSA-600":
            return None
        opens, closes, page = window
        months = {MONTHS[match] for match in re.findall(rf"\b(?:{MONTH_PATTERN})\b", message)
                  if match != "may" or re.search(r"\bin may\b", message)}
        available = []
        future = []
        for row in self.state.classes(code):
            start = date.fromisoformat(row["start_date"])
            if months and start.month not in months:
                continue
            if "saturday" in message and start.weekday() != 5:
                continue
            if "sunday" in message and start.weekday() != 6:
                continue
            if "weekend" in message and start.weekday() < 5:
                continue
            if not class_issue(row, at, opens, closes):
                available.append(f"{row['label']} [{row['class_id']}]")
            elif months and (start - at).days > opens and row["seats_left"] > 0:
                future.append((row["label"], start - timedelta(days=opens)))
        message = f"Open classes for {code}: " + ", ".join(available[:3]) if available else (
            f"No classes for {code} match those dates and have seats open for enrolment."
        )
        if not available and future:
            label, opening = future[0]
            message += f" The {label} class is scheduled to open for enrolment on {opening:%d %b %Y}."
        return Reply(message, ("Class Schedule (class_schedule.csv)", cite(page)))

    @staticmethod
    def _career(code, pages):
        for page in pages:
            if "Careers_in_Dental" not in page.document:
                continue
            if code == "IPC-110" and "Sterilisation Technician" in page.text and "Instrument reprocessing" in page.text:
                details = re.search(r"Instrument reprocessing,\s+sterilisation\s+records,\s+infection-control audits", page.text)
                if details:
                    return Reply("IPC-110 supports roles such as Sterilisation Technician. The Careers guide lists "
                                 f"{clean(details[0]).lower()} as typical duties. A job offer is not guaranteed.",
                                 (cite(page),))
            content = re.search(
                rf"(?m)^\d+\. Job interview after {re.escape(code)}\s*\n\s*(.+?)(?=\n\s*\n)", page.text, re.S
            )
            if not content:
                continue
            line = next((line for line in page.text.splitlines() if f"{code} (no experience" in line), "")
            salary = re.search(r"S\$\d[\d,]*\s*-\s*S\$\d[\d,]*", line)
            progression = re.search(r"(?m)^Most learners start with.+?(?=\n\s*\n)", page.text, re.S)
            if not salary or not progression:
                return None
            return Reply(f"Dental Assistant / Clinic Assistant is an entry route. "
                         f"Indicative starting pay is {salary[0]} per month before CPF.\n"
                         f"{clean(content[1])}\n{clean(progression[0])}", (cite(page),))
        return None
