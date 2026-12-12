# Test cases and documentation

Run the commands in the repository README with the original ITI122 kit. Treat the output as local test evidence. A successful runner exit means the cases executed. For practice correctness, check the `passed` and `checked` counts in `summary.json`. The assessed cases require your own review.

## Read the run output

| File | What it contains |
| --- | --- |
| `results/<run>/summary.json` | Case ID, engine, counts of practice reply checks, invoices, receipts, credit notes and simulated emails |
| `results/<run>/<case>/result.json` | Fixture timestamps, actual replies, executed LangGraph nodes, final state and simulated email records |
| `results/<run>/<case>/attachments/` | Attachments actually generated during that case |
| `suite-summary.json` | Summary of the verified baseline, kept with source code |

Full NRIC/FIN values and temporary download tokens are masked in exported JSON. Each case starts from an empty local database, so document numbering can repeat across independent cases. The runner uses the fixture timestamps even when you run it on a different date.

## Assessed cases

The following outcomes were observed in the verified local run. Review each against the Academy documents and explain any differences in your own words.

| Case | Workflow exercised | Observed local outcome | Sources to consult |
| --- | --- | --- | --- |
| TC1 | Course comparison, SkillsFuture balance screenshot and two-day follow-up | IPC-110 was quoted at S$187.20. The S$150.00 base credit left S$37.20 by PayNow. The S$4,000.00 Mid-Career balance was excluded. No invoice or payment was created. | Catalogue sections 3–5, Funding Guide sections 1–3, Class Schedule and Careers Guide |
| TC2 | Birth-year correction, two PayNow transfers, SkillsFuture claim and weekly report | S$187.20 invoice split into S$87.20 PayNow and S$100.00 SkillsFuture. The 09:00 report showed S$100.00 SkillsFuture still due. The later claim matched and one receipt was issued. | Funding Guide sections 1–3, SOP sections 7–9, Joining Instructions |
| TC3 | Payment screenshot and corrected claim | S$254.00 PayNow matched. A S$350.00 claim was rejected. A corrected S$400.00 claim matched and one receipt was issued. | Funding Guide sections 1–3, SOP sections 7–8, Joining Instructions |
| TC4 | Certificate prerequisite, cancellation and credit note | The Certificate Register supported the CSA-220 booking. S$526.50 PayNow matched. Confirmed cancellation produced one credit note and recorded S$526.50 for Accounts to refund. | Certificate Register, Catalogue sections 3 and 5, SOP sections 6 and 10, Terms section 3 |
| TC5 | Non-claimable workshop, scheduled and overpaid evidence, privacy | The workshop was invoiced at S$196.20 after PayNow confirmation. The scheduled transfer was not applied. The S$216.20 transfer triggered E2 and the colleague-data request triggered E5. No receipt was issued. | Catalogue sections 3 and 5, Funding Guide section 3, SOP sections 8 and 12–13 |

## Practice scenarios

| Case | Coverage | Reply checks |
| --- | --- | ---: |
| S01 | Multi-turn enquiry, fee, schedule and careers | 6/6 |
| S02 | Split payment, receipt and cancellation | 6/6 |
| S03 | One-message intake and payment evidence | 3/3 |
| S04 | Late-night enquiry and later PR funding quote | 2/2 |
| S05 | Outstanding SkillsFuture amount in the weekly report | 5/5 |
| S06 | Underpayment followed by the balance | 4/4 |
| S07 | SkillsFuture tiers, UTAP estimate and corrected ID | 4/4 |
| S08 | Minimum age and alternative workshop | 3/3 |
| S09 | Intake across separate messages and a mid-flow FAQ | 5/5 |
| S10 | Class selection changes and final invoice | 4/4 |
| S11 | SkillsFuture minimum age and first-day cancellation cutoff | 4/4 |
| S12 | Document-backed FAQ and E3 handoff | 3/3 |
| **Total** | **Supplied practice reply patterns** | **49/49** |

## Complete the assessment documentation

1. Use the lecturer’s **Answer Sheet A** and reproduce each reply from the same run used for the walkthrough. Record the source document and section, your correctness judgment, and the root cause of any problem.
2. Use **Answer Sheet B** for the final record. Check the lead, masked learner record, selected class, invoice totals and due date, payment attempts, receipt, cancellation, escalations and email attachments. Mark fields that do not apply as instructed by the guide.
3. Capture browser screenshots of the actual conversations, relevant email previews and generated attachments. Keep the case IDs and invoice or receipt numbers consistent with the run.
4. Confirm with the lecturer whether the local JSON output and workbook attachments can stand in for the official simulator export and PDF output. Keep the local evidence pack separate from the source repository.

Reference: ITI122 Student Assignment Guide, Q3.2 and sections 6–7.
