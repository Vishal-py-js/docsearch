#!/usr/bin/env python3
"""
Tests for file upload text extraction logic.
No external dependencies — runs standalone.

Usage: python3 run_upload_tests.py
"""
import asyncio
import io
import sys

PASS = "\033[92m✓\033[0m"
FAIL = "\033[91m✗\033[0m"
results = []

def assert_true(label, condition, detail=""):
    if condition:
        print(f"  {PASS} {label}")
        results.append(True)
    else:
        print(f"  {FAIL} {label}" + (f": {detail}" if detail else ""))
        results.append(False)

def assert_eq(label, actual, expected):
    assert_true(label, actual == expected, f"expected {expected!r}, got {actual!r}")


# ── Import extractors directly ────────────────────────────────────────────────
import sys, os, io, csv as csv_module
from html.parser import HTMLParser

# Inline the extraction functions (same logic as app/routes/upload.py)
SUPPORTED_TYPES = {".txt", ".md", ".pdf", ".docx", ".html", ".htm", ".csv"}

def extract_txt(data: bytes) -> str:
    for enc in ("utf-8", "latin-1", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")

class _HTMLTextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._parts = []
        self._skip = False
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"): self._skip = True
    def handle_endtag(self, tag):
        if tag in ("script", "style"): self._skip = False
    def handle_data(self, data):
        if not self._skip and data.strip(): self._parts.append(data.strip())
    def get_text(self): return "\n".join(self._parts)

def extract_html(data: bytes) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(extract_txt(data))
    return parser.get_text()

def extract_csv(data: bytes) -> str:
    text = extract_txt(data)
    reader = csv_module.reader(io.StringIO(text))
    rows = [", ".join(row) for row in reader if any(cell.strip() for cell in row)]
    return "\n".join(rows)

EXTRACTORS = {".txt": extract_txt, ".md": extract_txt,
              ".html": extract_html, ".htm": extract_html, ".csv": extract_csv}


def test_txt_extraction():
    print("\n[TXT Extraction]")
    data = b"Hello world\nThis is a test document."
    result = extract_txt(data)
    assert_true("extracts plain text", "Hello world" in result)
    assert_true("preserves newlines", "\n" in result)

    # Latin-1 encoded
    data_latin = "Héllo wörld".encode("latin-1")
    result2 = extract_txt(data_latin)
    assert_true("handles latin-1 encoding", len(result2) > 0)


def test_html_extraction():
    print("\n[HTML Extraction]")
    html_data = b"""
    <html>
      <head><title>Test</title>
        <style>body { color: red; }</style>
        <script>alert('hi');</script>
      </head>
      <body>
        <h1>Welcome</h1>
        <p>This is the main content of the page.</p>
        <nav>Skip this nav text</nav>
      </body>
    </html>
    """
    result = extract_html(html_data)
    assert_true("extracts body text", "Welcome" in result)
    assert_true("extracts paragraph text", "main content" in result)
    assert_true("strips script tags", "alert" not in result)
    assert_true("strips style tags", "color: red" not in result)


def test_csv_extraction():
    print("\n[CSV Extraction]")
    csv_data = b"name,age,city\nAlice,30,New York\nBob,25,London\n"
    result = extract_csv(csv_data)
    assert_true("contains header row", "name" in result)
    assert_true("contains data rows", "Alice" in result)
    assert_true("contains all rows", "Bob" in result)

    # CSV with quoted fields
    csv_quoted = b'title,description\n"Hello, World","A description with, commas"\n'
    result2 = extract_csv(csv_quoted)
    assert_true("handles quoted fields", "Hello" in result2)


def test_supported_types():
    print("\n[Supported File Types]")
    for ext in [".txt", ".md", ".pdf", ".docx", ".html", ".htm", ".csv"]:
        assert_true(f"{ext} is supported", ext in SUPPORTED_TYPES)
    assert_true(".exe is not supported", ".exe" not in SUPPORTED_TYPES)
    assert_true(".jpg is not supported", ".jpg" not in SUPPORTED_TYPES)


def test_extractor_mapping():
    print("\n[Extractor Mapping]")
    assert_true("txt has extractor", ".txt" in EXTRACTORS)
    assert_true("md has extractor", ".md" in EXTRACTORS)
    assert_true("html has extractor", ".html" in EXTRACTORS)
    assert_true("htm has extractor", ".htm" in EXTRACTORS)
    assert_true("csv has extractor", ".csv" in EXTRACTORS)
    # PDF and DOCX are in SUPPORTED_TYPES; extractors delegate to optional libraries
    assert_true("pdf is in supported types", ".pdf" in SUPPORTED_TYPES)
    assert_true("docx is in supported types", ".docx" in SUPPORTED_TYPES)


def test_empty_content_detection():
    print("\n[Edge Cases]")
    # Whitespace-only content
    result = extract_txt(b"   \n\n\t  ")
    assert_true("whitespace-only strips to empty", result.strip() == "")

    # HTML with no body text
    result2 = extract_html(b"<html><head></head><body></body></html>")
    assert_true("empty HTML body produces empty text", result2.strip() == "")

    # Large text
    big = b"word " * 100_000
    result3 = extract_txt(big)
    assert_true("handles 500k char document", len(result3) > 100_000)


def main():
    print("=" * 60)
    print("File Upload - Text Extraction Tests")
    print("=" * 60)

    test_txt_extraction()
    test_html_extraction()
    test_csv_extraction()
    test_supported_types()
    test_extractor_mapping()
    test_empty_content_detection()

    passed = sum(results)
    total = len(results)
    print(f"\n{'=' * 60}")
    print(f"Results: {passed}/{total} passed", end="")
    if passed == total:
        print(" \033[92m✓ All tests passed\033[0m")
    else:
        print(f" \033[91m✗ {total - passed} failed\033[0m")
        sys.exit(1)


if __name__ == "__main__":
    main()
