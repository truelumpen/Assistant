"""Voice input: the browser records a clip, Whisper turns it into text.

The text goes back into the message box, so the user can check it before sending.
"""

import asyncio
import tempfile

from fastapi import APIRouter, Depends, HTTPException, UploadFile

from app.auth import current_user
from app.config import settings

router = APIRouter(prefix="/api")

MAX_BYTES = 10 * 1024 * 1024  # a few minutes of compressed audio
_model = None
# One clip at a time: transcription already uses every CPU core it is given.
_lock = asyncio.Lock()


def _transcribe(path: str) -> str:
    global _model
    if _model is None:
        # Imported and loaded on first use: the model download and load take a few seconds.
        from faster_whisper import WhisperModel

        _model = WhisperModel(
            settings.whisper_model,
            device=settings.whisper_device,
            compute_type="int8",  # smaller and faster, with barely any loss in accuracy
            download_root=f"{settings.data_dir}/whisper",
        )
    # vad_filter skips silence, which also stops Whisper inventing words in it.
    segments, _ = _model.transcribe(path, vad_filter=True)
    return " ".join(segment.text.strip() for segment in segments)


@router.post("/transcribe")
async def transcribe(audio: UploadFile, user: dict = Depends(current_user)):
    data = await audio.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(status_code=413, detail="Recording too long.")
    # Whisper reads from a file; the browser's webm/ogg is decoded by PyAV.
    with tempfile.NamedTemporaryFile() as f:
        f.write(data)
        f.flush()
        async with _lock:
            text = await asyncio.to_thread(_transcribe, f.name)
    return {"text": text}
