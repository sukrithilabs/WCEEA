"""Export the Academy's filled Excel invoice using an installed Windows Excel."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def export_pdf(workbook):
    with TemporaryDirectory(prefix="cadc-invoice-") as directory:
        source = Path(directory) / "invoice.xlsx"
        target = source.with_suffix(".pdf")
        source.write_bytes(workbook)
        try:
            process = subprocess.run(
                [sys.executable, "-B", str(Path(__file__).resolve()), str(source), str(target)],
                capture_output=True, text=True, timeout=25,
            )
            if process.returncode or not target.is_file():
                return None
            data = target.read_bytes()
            return data if data.startswith(b"%PDF-") else None
        except (OSError, subprocess.TimeoutExpired):
            return None


def convert(source, target):
    import win32com.client

    excel = win32com.client.DispatchEx("Excel.Application")
    try:
        excel.Visible = False
        excel.DisplayAlerts = False
        excel.AutomationSecurity = 3  # Disable workbook macros.
        book = excel.Workbooks.Open(source, UpdateLinks=0, ReadOnly=True)
        try:
            book.Worksheets(1).ExportAsFixedFormat(0, target)
        finally:
            book.Close(False)
    finally:
        excel.Quit()


if __name__ == "__main__":
    convert(sys.argv[1], sys.argv[2])
