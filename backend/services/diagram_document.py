from pathlib import Path
from zipfile import ZipFile
import io
import json

from fastapi import HTTPException

from backend.services.file_extraction import _extract_docx, _extract_excel, _extract_pdf

MAX_DIAGRAM_FILE_BYTES = 20 * 1024 * 1024
MAX_DIAGRAM_DOCUMENT_CHARS = 40_000
DIAGRAM_FILE_TYPES = {".docx", ".pdf", ".xlsx", ".csv", ".txt", ".md", ".json"}


def extract_diagram_document(filename: str, content: bytes) -> str:
    """Extract readable document text without treating binary fragments as facts."""
    ext = Path(filename).suffix.lower()
    if ext not in DIAGRAM_FILE_TYPES:
        raise HTTPException(415, "不支持此文件格式，请上传 DOCX、PDF、XLSX、CSV、TXT、MD 或 JSON。")
    if len(content) > MAX_DIAGRAM_FILE_BYTES:
        raise HTTPException(413, "文件超过 20 MB，请拆分后上传。")
    if not content:
        raise HTTPException(400, "文件为空。")
    try:
        # Office files are ZIP containers; bound the expanded data before parsing.
        if ext in {".docx", ".xlsx"}:
            with ZipFile(io.BytesIO(content)) as archive:
                entries = archive.infolist()
                if len(entries) > 2000 or sum(entry.file_size for entry in entries) > 100 * 1024 * 1024:
                    raise HTTPException(413, "Office document exceeds the extraction limit.")
        if ext == ".docx":
            text = _extract_docx(content)["text"]
        elif ext == ".pdf":
            text = _extract_pdf(content)
        elif ext == ".xlsx":
            text = _extract_excel(content, ext)
        else:
            text = ""
            encodings = ("utf-16", "utf-8-sig", "gb18030") if content.startswith((b"\xff\xfe", b"\xfe\xff")) else ("utf-8-sig", "gb18030")
            for encoding in encodings:
                try:
                    candidate = content.decode(encoding)
                except UnicodeError:
                    continue
                if candidate and sum(c.isprintable() or c in "\r\n\t" for c in candidate) / len(candidate) >= 0.95:
                    text = candidate
                    break
            if ext == ".json" and text.strip():
                json.loads(text)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, "无法解析文件，请确认文件格式正确且未加密。") from exc

    text = text.strip()
    if len(text) < 5:
        raise HTTPException(422, "未提取到足够的可读文字；扫描版 PDF 请先进行 OCR。")
    if len(text) > MAX_DIAGRAM_DOCUMENT_CHARS:
        raise HTTPException(413, "提取的文字超过 40,000 字符，请按相关项或章节拆分文件后上传。")
    return text
