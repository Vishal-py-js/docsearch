"""
File Upload Route - Accepts raw files, extracts text, and indexes as documents.

Supported formats:
  - .txt, .md       Plain text (read directly)
  - .pdf            Text extraction via pypdf (falls back to raw bytes decode)
  - .docx           Text extraction via python-docx
  - .html / .htm    Tag stripping via html.parser

Design: This endpoint is an ingestion convenience layer. It extracts text from
the uploaded file and delegates to the same elasticsearch_service.index_document()
path as POST /documents — no special storage, no binary blobs.

File size limit: 20MB (configurable via MAX_UPLOAD_MB env var).
"""
import io
import logging
import os
import html
from html.parser import HTMLParser

from fastapi import APIRouter, Request, UploadFile, File, HTTPException, status
from fastapi.responses import JSONResponse

from app.services.elasticsearch_service import es_service
from app.services.cache_service import cache_service

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "20"))
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

SUPPORTED_TYPES = {
    ".txt", ".md", ".pdf", ".docx", ".html", ".htm", ".csv"
}


# ── Text extraction helpers ───────────────────────────────────────────────────

def extract_txt(data: bytes) -> str:
    for enc in ("utf-8", "latin-1", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def extract_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        pages = []
        for page in reader.pages:
            text = page.extract_text()
            if text:
                pages.append(text.strip())
        return "\n\n".join(pages)
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="PDF extraction requires 'pypdf'. Install with: pip install pypdf"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Failed to parse PDF: {e}"
        )


def extract_docx(data: bytes) -> str:
    try:
        import docx
        doc = docx.Document(io.BytesIO(data))
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        # Also extract text from tables
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    if cell.text.strip():
                        paragraphs.append(cell.text.strip())
        return "\n\n".join(paragraphs)
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="DOCX extraction requires 'python-docx'. Install with: pip install python-docx"
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Failed to parse DOCX: {e}"
        )


class _HTMLTextExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self._parts = []
        self._skip = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip = True

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = False

    def handle_data(self, data):
        if not self._skip and data.strip():
            self._parts.append(data.strip())

    def get_text(self):
        return "\n".join(self._parts)


def extract_html(data: bytes) -> str:
    raw = extract_txt(data)
    parser = _HTMLTextExtractor()
    parser.feed(raw)
    return parser.get_text()


def extract_csv(data: bytes) -> str:
    """Convert CSV to readable text — each row as a line."""
    import csv
    text = extract_txt(data)
    reader = csv.reader(io.StringIO(text))
    rows = [", ".join(row) for row in reader if any(cell.strip() for cell in row)]
    return "\n".join(rows)


EXTRACTORS = {
    ".txt":  extract_txt,
    ".md":   extract_txt,
    ".pdf":  extract_pdf,
    ".docx": extract_docx,
    ".html": extract_html,
    ".htm":  extract_html,
    ".csv":  extract_csv,
}


# ── Route ─────────────────────────────────────────────────────────────────────

@router.post("/upload", status_code=status.HTTP_201_CREATED)
async def upload_document(
    request: Request,
    file: UploadFile = File(..., description="File to index (.txt .md .pdf .docx .html .csv)"),
):
    """
    Upload a file and index its extracted text as a searchable document.

    The file is read, text is extracted based on file type, then indexed
    identically to POST /documents. No binary file is stored — only the
    extracted text enters the search index.

    Supported: .txt, .md, .pdf, .docx, .html, .htm, .csv
    Max size: 20MB (configurable via MAX_UPLOAD_MB env var)
    """
    tenant_id = request.state.tenant_id

    # Validate filename / extension
    filename = file.filename or "untitled"
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if ext not in SUPPORTED_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                f"Unsupported file type '{ext}'. "
                f"Supported: {', '.join(sorted(SUPPORTED_TYPES))}"
            )
        )

    # Read with size guard
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds {MAX_UPLOAD_MB}MB limit"
        )

    # Extract text
    extractor = EXTRACTORS[ext]
    try:
        content = extractor(data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Text extraction failed: {e}"
        )

    content = content.strip()
    if not content:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No text could be extracted from the file"
        )

    # Build document — title = filename without extension
    title = filename.rsplit(".", 1)[0].replace("_", " ").replace("-", " ").title()
    doc = {
        "title": title,
        "content": content,
        "metadata": {
            "source_filename": filename,
            "file_type": ext.lstrip("."),
            "file_size_bytes": len(data),
            "word_count_extracted": len(content.split()),
        },
        "tags": [ext.lstrip(".")],
    }

    doc_id = await es_service.index_document(tenant_id, doc)
    await cache_service.invalidate_tenant_searches(tenant_id)

    logger.info(
        f"Uploaded file={filename} ext={ext} size={len(data)} "
        f"words={doc['metadata']['word_count_extracted']} "
        f"doc_id={doc_id} tenant={tenant_id}"
    )

    return {
        "id": doc_id,
        "tenant_id": tenant_id,
        "filename": filename,
        "file_type": ext.lstrip("."),
        "words_indexed": doc["metadata"]["word_count_extracted"],
        "message": "File uploaded and indexed successfully",
    }
