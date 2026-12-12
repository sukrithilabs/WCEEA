# ITI122 WhatsApp Course Enquiry and Enrolment Assistant

A local prototype for the fictional Cendana Academy. It answers course questions from the Academy PDFs and schedule, keeps enrolment state in SQLite, reads demo payment screenshots, and generates template workbooks and simulated emails. LangGraph orchestrates the same deterministic workflow as the offline engine. The browser demo binds to localhost.

## Requirements

- Python 3.12. The verified run used LangGraph 1.3.2.
- Poppler `pdftotext` for the Academy PDFs.
- Tesseract 5 with English language data for payment and balance screenshots. The verified run used Tesseract 5.4.0.
- The original ITI122 student kit, stored outside this repository. Point to the directory that directly contains `knowledge_base`, `seed_data`, `simulator`, `templates`, `test_cases` and `test_scenarios`.

## Setup on Windows

Open PowerShell in the repository root. Use the Python 3.12 executable on your machine. The first command below uses the Windows Python launcher. If the launcher cannot locate Python, call the full path to your Python 3.12 executable for the first command.

```powershell
py -3.12 -m venv .venv
$python = '.\.venv\Scripts\python.exe'
& $python -m pip install -r .\requirements.txt
& $python -c "from langgraph.graph import StateGraph; print('LangGraph import OK')"
```

Set the kit path and the executables to their locations on your PC. These assignments last for your current PowerShell session.

```powershell
$kit = 'C:\path\to\student_kit'
$pdf = 'C:\Program Files\Git\mingw64\bin\pdftotext.exe'
$ocr = 'C:\Program Files\Tesseract-OCR\tesseract.exe'
Test-Path (Join-Path $kit 'test_cases\TC1.json')
& $pdf -v
& $ocr --list-langs
```

The kit check should return `True` and the language list should include `eng`. If Windows Application Control blocks the LangGraph dependency, use an approved environment for the LangGraph run. The same application can be tested locally with `--engine offline`.

## Run every supplied case

This runs all 12 practice scenarios and all five assessed cases. Each case gets a fresh SQLite database and the original simulated timestamps. The command does not need the browser server.

```powershell
$run = Join-Path '.\results' ('all-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
& $python -B .\suite.py --kit $kit --pdftotext $pdf --ocr $ocr --engine langgraph --output $run
```

To run only the five assessed cases:

```powershell
$run = Join-Path '.\results' ('assessed-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
& $python -B .\suite.py --kit $kit --pdftotext $pdf --ocr $ocr --engine langgraph --case TC1 TC2 TC3 TC4 TC5 --output $run
```

To isolate one case, use `--case TC3` and a new output directory. See [Test cases and documentation](docs/TEST-CASES.md) for what to verify and how to transfer evidence to the answer sheets.

## Start the browser demo

```powershell
& $python -B .\web.py --kit $kit --pdftotext $pdf --ocr $ocr --engine langgraph --db .\cadc-demo.sqlite
```

Open [the local chat](http://127.0.0.1:8000/). Use fictional learner data. The browser chat and the scenario runner use separate databases. Browser messages use current Singapore time and the runner uses fixture time. Open **Staff report** in the chat header to generate the local staff email. Press **Ctrl+C** in PowerShell to stop the server.

## Verified baseline and limits

The included [suite summary](suite-summary.json) records **49 of 49 practice reply checks** on the documented local run. The five assessed fixtures withhold their answers, so the runner captures their output for manual review. The official simulator and export schema were unavailable. Invoices, receipts and credit notes are generated as Academy Excel workbooks. The optional invoice PDF export needs a working Excel automation environment. Emails and refunds remain simulated.

See [Private GitHub publishing and submission](docs/GITHUB-AND-SUBMISSION.md) for publishing, screenshots, attribution and the final checklist.
