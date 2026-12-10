"""File and image uploads.

Files are uploaded as soon as the user picks them, before the message is sent.
Documents have their text extracted once, at upload; that text is what the
model reads. Images are passed to the model as they are.
"""

import asyncio
import io
import json
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.auth import current_user
from app.config import settings
from app.db import get_db

router = APIRouter(prefix="/api")

MAX_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_UNPACKED = 100 * 1024 * 1024
DOC_CHARS = 12_000  # about 3,000 tokens: a long document still leaves room to talk
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
TEXT_SUFFIXES = {
    ".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".xml", ".html", ".log",
    ".py", ".js", ".ts", ".java", ".c", ".cpp", ".go", ".rs", ".sh", ".sql",
}


def upload_dir() -> Path:
    return Path(settings.data_dir) / "uploads"


def extract_text(name: str, data: bytes) -> str | None:
    """The readable text of a document, or None if the type isn't supported."""
    suffix = Path(name).suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        # Page by page, stopping once there's enough: a small file can hold
        # thousands of pages, and reading them all would tie up the server.
        text = ""
        for page in PdfReader(io.BytesIO(data)).pages[:MAX_PDF_PAGES]:
            text += (page.extract_text() or "") + "\n\n"
            if len(text) > DOC_CHARS:
                break
    elif suffix == ".docx":
        import zipfile

        from docx import Document

        # A .docx is a zip: a 10 MB one can unpack to gigabytes and fill the memory.
        if sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(data)).infolist()) > MAX_UNPACKED:
            raise ValueError("unpacks too large")
        text = "\n".join(p.text for p in Document(io.BytesIO(data)).paragraphs)
    elif suffix in TEXT_SUFFIXES:
        text = data.decode("utf-8", errors="replace")
    else:
        return None
    text = text.strip()
    if len(text) > DOC_CHARS:
        text = text[:DOC_CHARS] + "\n\n[document cut off here]"
    return text


def has_room(user_id: int, size: int) -> bool:
    """Whether `size` more bytes fit in this user's share of the disk. Files stay
    for as long as their chat does, so without a total one account could fill
    the disk the database lives on, 10 MB at a time."""
    with get_db() as db:
        ids = [r["id"] for r in db.execute("SELECT id FROM uploads WHERE user_id = ?", (user_id,))]
    used = sum(path.stat().st_size for i in ids if (path := upload_dir() / i).exists())
    return used + size <= settings.upload_quota_mb * 1024 * 1024


@router.post("/uploads")
async def upload(file: UploadFile, user: dict = Depends(current_user)):
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Files can be at most 10 MB.")
    if not has_room(user["id"], len(data)):
        raise HTTPException(
            status_code=413,
            detail=f"Your files have reached {settings.upload_quota_mb} MB. Delete chats with files you no longer need.",
        )

    name = Path(file.filename or "file").name
    if file.content_type in IMAGE_TYPES:
        kind, text = "image", None
    else:
        kind = "document"
        try:
            text = await asyncio.to_thread(extract_text, name, data)
        except Exception:
            raise HTTPException(status_code=422, detail=f"Couldn't read {name}.") from None
        if text is None:
            raise HTTPException(
                status_code=415, detail="Supported: images, PDF, Word (.docx) and text files."
            )
        if not text:
            raise HTTPException(status_code=422, detail=f"{name} has no readable text.")

    upload_id = save_file(user["id"], name, kind, file.content_type or "application/octet-stream", data, text)
    return {"id": upload_id, "name": name, "kind": kind}


def save_file(user_id: int, name: str, kind: str, mime: str, data: bytes, text: str | None = None) -> str:
    """Stores a file for this user and returns its id. Also used for screenshots
    the assistant takes, so they stay with the chat."""
    upload_id = secrets.token_hex(16)
    upload_dir().mkdir(parents=True, exist_ok=True)
    (upload_dir() / upload_id).write_bytes(data)
    with get_db() as db:
        db.execute(
            "INSERT INTO uploads (id, user_id, name, kind, mime, text) VALUES (?, ?, ?, ?, ?, ?)",
            (upload_id, user_id, name, kind, mime, text),
        )
    return upload_id


def delete_files(user_id: int, ids) -> None:
    """Removes these uploads of this user, rows and files on disk."""
    ids = list(ids)
    if not ids:
        return
    with get_db() as db:
        rows = db.execute(
            # The ids travel as one JSON list, so the statement is the same text for any number of them.
            "DELETE FROM uploads WHERE user_id = ? AND id IN (SELECT value FROM json_each(?)) RETURNING id",
            (user_id, json.dumps(ids)),
        ).fetchall()
    for row in rows:
        (upload_dir() / row["id"]).unlink(missing_ok=True)


@router.get("/uploads/{upload_id}")
def download(upload_id: str, user: dict = Depends(current_user)):
    row = get_uploads(user["id"], [upload_id])
    if not row:
        raise HTTPException(status_code=404, detail="File not found")
    item = row[0]
    return FileResponse(
        upload_dir() / item["id"],
        # The type stored at upload; nosniff stops the browser from guessing
        # otherwise, so an "image" can never be run as a page.
        media_type=item["mime"],
        headers={"X-Content-Type-Options": "nosniff"},
        content_disposition_type="inline" if item["kind"] == "image" else "attachment",
        filename=item["name"],
    )


def get_uploads(user_id: int, ids: list[str]) -> list[dict]:
    """This user's uploads with these ids, in the given order. Others' ids are skipped."""
    if not ids:
        return []
    with get_db() as db:
        rows = db.execute(
            "SELECT * FROM uploads WHERE user_id = ? AND id IN (SELECT value FROM json_each(?))",
            (user_id, json.dumps(ids)),
        ).fetchall()
    by_id = {r["id"]: dict(r) for r in rows}
    return [by_id[i] for i in ids if i in by_id]


def read_image(upload_id: str) -> bytes:
    return (upload_dir() / upload_id).read_bytes()
