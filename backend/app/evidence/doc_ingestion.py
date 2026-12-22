"""Local extraction only. Never execute, import or fetch content from a source."""
from dataclasses import dataclass, field
from hashlib import sha256
import io
import json
from pathlib import PurePosixPath
import re
from zipfile import ZipFile

import docx
import pypdf

from app.schemas.enums import ProvenanceType
from app.schemas.entities import Evidence, generate_id

FILE_LIMIT = 2 * 1024 * 1024
TOTAL_BYTES = 8 * 1024 * 1024
TEXT_LIMIT = 60_000
TOTAL_TEXT = 120_000
MAX_SOURCES = 24
MAX_EXCERPTS = 128
TEXT_TYPES = set("""
.txt .log .csv .tsv .md .rst .json .jsonl .yaml .yml .toml .ini .xml .properties
.py .js .jsx .ts .tsx .mjs .cjs .java .kt .go .mod .rs .rb .php .cs .cpp .cc .c .h
.hpp .swift .sql .sh .ps1 .tf .gradle .lock .conf .cfg .css .html .vue .svelte
""".split())
BLOCKED = {".git", ".ssh", ".aws", ".venv", "venv", "node_modules", "vendor",
           "dist", "build", "target", "__pycache__", ".next", "coverage", "site-packages"}
SECRET = re.compile(
    r"(?i)(?:-----BEGIN [\w ]*PRIVATE KEY|(?:sk-|gh[pousr]_|github_pat_|AKIA)[a-z0-9_-]{8,}"
    r"|(?:password|passwd|authorization|api[_ -]?key|token|secret|access[_-]?key|private[_-]?key)"
    r"""["']?\s*[:=]\s*\S+|bearer\s+\S+|\w+://[^/\s:]+:[^/\s]+@)"""
)


class Rejected(ValueError):
    """Content-free reason suitable for an exclusion audit entry."""


def check_text(text: str):
    if SECRET.search(text):
        raise Rejected("Possible credential. Remove it before submitting.")
    if re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f]", text):
        raise Rejected("Binary or unsupported control characters.")


def check_path(name: str):
    parts = name.lower().split("/")
    if (not name or len(name) > 240 or re.search(r"[\\:%\x00-\x1f]", name)
            or any(p in {"", ".", ".."} or p != p.strip().rstrip(".") for p in parts)):
        raise Rejected("Use a project-relative path without traversal.")
    if any(p in BLOCKED or ".env" in p or p.endswith((".min.js", ".min.css", ".generated.ts"))
           or re.search(r"credential|secret|id_rsa|\.pem$|\.key$", p)
           for p in parts):
        raise Rejected("Environment, credential or generated path excluded.")
    check_text(name)
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == ".doc":
        raise Rejected("Legacy DOC is unsupported. Convert to DOCX or text.")
    if suffix not in TEXT_TYPES | {".pdf", ".docx"} and parts[-1] not in {
        "readme", "dockerfile", "makefile", "gemfile", "procfile", "pipfile"
    }:
        raise Rejected("Unsupported file type. Select a source file or a text excerpt.")
    return suffix


def sanitize_untrusted_text(text: str, *, preserve_spacing=False) -> str:
    cleaned = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", text or "")
    sanitized = re.sub(
        r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|system\s*prompt\s*override"
        r"|you\s+are\s+now\s+in\s+developer\s+mode|<script[\s\S]*?</script>",
        "[FILTERED_UNTRUSTED_INSTRUCTION]", cleaned, flags=re.I,
    )
    return sanitized if preserve_spacing else sanitized.strip()


@dataclass
class DocumentChunk:
    chunk_id: str
    doc_name: str
    content: str
    page_number: int | None = None
    section: str | None = None
    metadata: dict = field(default_factory=dict)

    def to_evidence(self) -> Evidence:
        ref = self.doc_name
        if self.page_number:
            ref += f", page {self.page_number}"
        if self.section:
            ref += f", {self.section}"
        if "line_start" in self.metadata:
            ref += f", lines {self.metadata['line_start']}-{self.metadata['line_end']}"
        return Evidence(
            evidence_id=generate_id("E-DOC"), source_type=ProvenanceType.DOCUMENT_DERIVED,
            source_reference=ref, content=self.content, metadata=self.metadata,
            provenance_reason="Selected excerpt. Accuracy and applicability have not been verified.",
        )


def chunk_text(text, doc_name, chunk_size=4000, chunk_overlap=0, page_num=None, section=None):
    # Keep whole physical lines, including indentation and CRLF.
    check_text(text)
    lines = text.splitlines(keepends=True)
    chunks = []
    first = 0
    while first < len(lines):
        end = first
        size = 0
        while end < len(lines) and (end == first or size + len(lines[end]) <= chunk_size):
            size += len(lines[end])
            end += 1
        exact = "".join(lines[first:end])
        if exact.strip():
            chunks.append(DocumentChunk(generate_id("CHK"), doc_name, exact, page_num, section, {
                "line_start": first + 1, "line_end": end, "page": page_num, "section": section,
                "search_text": " ".join(sanitize_untrusted_text(exact).split()),
            }))
        first = end
    return chunks


def extract(data, ext, limitations):
    if ext == ".pdf":
        reader = pypdf.PdfReader(io.BytesIO(data))
        if reader.is_encrypted or len(reader.pages) > 80:
            raise Rejected("Encrypted PDF or more than 80 pages.")
        limitations.append("PDF text only. Layout, images and OCR are unavailable.")
        for index, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ""
            if not text.strip():
                limitations.append(f"Page {index} has no extractable text. OCR may be needed.")
            yield text, index, None
    elif ext == ".docx":
        with ZipFile(io.BytesIO(data)) as archive:
            if len(archive.infolist()) > 512 or sum(i.file_size for i in archive.infolist()) > TOTAL_BYTES:
                raise Rejected("DOCX exceeds the expanded archive limit.")
        document = docx.Document(io.BytesIO(data))
        limitations.append("Body paragraphs and table cells only. Images and headers excluded.")
        for index, paragraph in enumerate(document.paragraphs, 1):
            yield paragraph.text, None, f"paragraph {index}"
        for n, table in enumerate(document.tables, 1):
            for r, row in enumerate(table.rows, 1):
                for c, cell in enumerate(row.cells, 1):
                    yield cell.text, None, f"table {n}, row {r}, cell {c}"
    else:
        text = data.decode("utf-8-sig")
        if ext in {".json", ".jsonl"}:
            for record in ([text] if ext == ".json" else text.splitlines()):
                if record.strip():
                    check_text(json.dumps(json.loads(record), ensure_ascii=False))
        yield text, None, None


class DocumentParser:
    @staticmethod
    def parse_file(file_bytes: bytes, filename: str) -> list[DocumentChunk]:
        ext = check_path(filename)
        if len(file_bytes) > FILE_LIMIT:
            raise Rejected("File exceeds 2 MiB.")
        limits, chunks = [], []
        count = 0
        try:
            for text, page, section in extract(file_bytes, ext, limits):
                count += len(text)
                if count > TEXT_LIMIT:
                    raise Rejected("File exceeds 60,000 extracted characters.")
                chunks.extend(chunk_text(text, filename, page_num=page, section=section))
                if len(chunks) > MAX_EXCERPTS:
                    raise Rejected("Too many excerpts. Select a smaller section.")
        except Rejected:
            raise
        except Exception as exc:
            raise Rejected("Malformed, encrypted or unsupported document encoding.") from exc
        if not chunks:
            raise Rejected("No extractable text. Scanned PDFs need OCR." if ext == ".pdf"
                           else "No usable text in the selected material.")
        source_id = generate_id("SRC")
        digest = sha256(file_bytes).hexdigest()
        for chunk in chunks:
            chunk.metadata.update(source_id=source_id, snapshot=digest, path=filename,
                                  limitations=list(limits), origin="file")
        chunks[0].metadata["source_bytes"] = len(file_bytes)
        return chunks
