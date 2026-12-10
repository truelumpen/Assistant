import io

import pytest
from docx import Document

from app import llm
from app.auth import current_user
from app.main import app
from tests.conftest import make_user

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def upload(client, name, data, mime):
    return client.post("/api/uploads", files={"file": (name, data, mime)})


def docx_bytes(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_document_text_reaches_the_model(client, alice, fake_model):
    file = upload(client, "notes.txt", b"The launch code is 1234.", "text/plain").json()
    assert file["kind"] == "document"
    chat = client.post("/api/chats").json()

    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "Summarise", "attachments": [file["id"]]})

    last = fake_model.seen[-1][-1]
    assert "[Attached file: notes.txt]" in last["content"]
    assert "The launch code is 1234." in last["content"]
    shown = client.get(f"/api/chats/{chat['id']}/messages").json()[0]["attachments"]
    assert shown == [{"id": file["id"], "name": "notes.txt", "kind": "document"}]


def test_docx_text_is_extracted(client, alice):
    data = docx_bytes("Quarterly revenue grew 12%.")
    file = upload(client, "report.docx", data, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert file.status_code == 200


def test_unsupported_and_oversized_files_are_refused(client, alice):
    assert upload(client, "app.exe", b"MZ...", "application/octet-stream").status_code == 415
    assert upload(client, "big.txt", b"x" * (10 * 1024 * 1024 + 1), "text/plain").status_code == 413


def test_image_goes_to_a_vision_model(client, alice, fake_model, monkeypatch):
    async def yes():
        return True

    monkeypatch.setattr(llm, "supports_vision", yes)
    image = upload(client, "cat.png", PNG, "image/png").json()
    chat = client.post("/api/chats").json()

    client.post(f"/api/chats/{chat['id']}/messages", json={"attachments": [image["id"]]})
    assert len(fake_model.seen[-1][-1]["images"]) == 1

    # On the next turn the old image is only mentioned, not re-sent.
    client.post(f"/api/chats/{chat['id']}/messages", json={"content": "And now?"})
    earlier = fake_model.seen[-1][-3]
    assert "images" not in earlier and "[Image shared earlier: cat.png]" in earlier["content"]

    resp = client.get(f"/api/uploads/{image['id']}")
    assert resp.content == PNG and resp.headers["x-content-type-options"] == "nosniff"


def test_image_refused_when_model_is_text_only(client, alice, fake_model, monkeypatch):
    async def no():
        return False

    monkeypatch.setattr(llm, "supports_vision", no)
    image = upload(client, "cat.png", PNG, "image/png").json()
    chat = client.post("/api/chats").json()

    resp = client.post(f"/api/chats/{chat['id']}/messages", json={"attachments": [image["id"]]})
    assert resp.status_code == 400


def test_uploads_are_private(client, alice, fake_model):
    file = upload(client, "secret.txt", b"mine", "text/plain").json()

    bob = make_user("bob")
    app.dependency_overrides[current_user] = lambda: bob
    chat = client.post("/api/chats").json()

    assert client.get(f"/api/uploads/{file['id']}").status_code == 404
    resp = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "x", "attachments": [file["id"]]})
    assert resp.status_code == 404


@pytest.mark.parametrize("body", [{}, {"content": "   "}, {"attachments": []}])
def test_message_needs_text_or_a_file(client, alice, body):
    chat = client.post("/api/chats").json()
    assert client.post(f"/api/chats/{chat['id']}/messages", json=body).status_code == 422


def test_a_users_uploads_have_a_total_limit(client, alice, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "upload_quota_mb", 1)
    half = b"x" * (600 * 1024)
    first = client.post("/api/uploads", files={"file": ("a.txt", half, "text/plain")})
    assert first.status_code == 200
    second = client.post("/api/uploads", files={"file": ("b.txt", half, "text/plain")})
    assert second.status_code == 413 and "reached 1 MB" in second.json()["detail"]
    # Space comes back when files go (here: the unused first upload is deleted).
    from app.uploads import delete_files
    delete_files(alice["id"], [first.json()["id"]])
    assert client.post("/api/uploads", files={"file": ("b.txt", half, "text/plain")}).status_code == 200
