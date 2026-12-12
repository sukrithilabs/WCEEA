"""Page-level lexical retrieval over the approved PDFs. No course rules are embedded here."""
from collections import Counter
from dataclasses import dataclass
from math import log
from pathlib import Path
import re
import subprocess

TOKEN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
STOP_WORDS = frozenset("a an and are as at be can does for from how i in is it my of on or the to was what when which who with you".split())


@dataclass(frozen=True)
class Evidence:
    document: str
    page: int
    text: str


def terms(text):
    return [token for token in TOKEN.findall(text.lower()) if token not in STOP_WORDS]


class KnowledgeBase:
    def __init__(self, directory, pdftotext):
        self.directory = Path(directory)
        self.pdftotext = pdftotext
        self.cache = {}

    def _pages(self):
        files = sorted(p for p in self.directory.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
        if not files:
            raise ValueError(f"No PDFs found in {self.directory}")
        current = {}
        for path in files:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            cached = self.cache.get(path)
            if cached is None or cached[0] != stamp:
                result = subprocess.run(
                    [self.pdftotext, "-layout", "-enc", "UTF-8", str(path), "-"],
                    capture_output=True, check=True, encoding="utf-8", timeout=30,
                )
                pages = []
                for number, text in enumerate(result.stdout.split("\f"), 1):
                    if text.strip():
                        pages.append((Evidence(path.name, number, text.strip()), Counter(terms(text))))
                if not pages:
                    raise ValueError(f"No extractable text in {path.name}")
                cached = (stamp, pages)
            current[path] = cached
        self.cache = current
        return [page for _, pages in current.values() for page in pages]

    def search(self, query, limit=4):
        query_terms = set(terms(query))
        pages = self._pages()
        frequency = Counter(token for _, counts in pages for token in query_terms if token in counts)
        ranked = []
        for evidence, counts in pages:
            score = sum(
                (1 + log(counts[token])) * (1 + log((len(pages) + 1) / (frequency[token] + 1)))
                for token in query_terms & counts.keys()
            )
            if score:
                ranked.append((score, evidence))
        ranked.sort(key=lambda match: (-match[0], match[1].document, match[1].page))
        return [evidence for _, evidence in ranked[:limit]]

    def pages(self):
        return [evidence for evidence, _ in self._pages()]
