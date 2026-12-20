"""Bounded attachments for workbench chat and provider image inputs."""

from base64 import b64decode, b64encode
import json
from typing import Literal, NamedTuple
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from arvex_clt.tools.file_manager import IMAGE_LIMIT as OUTPUT_IMAGE_LIMIT

from .settings import ArvexError


IMAGE_LIMIT = 4 * 1024 * 1024
ATTACHMENT_LIMIT = 6 * 1024 * 1024
TEXT_LIMIT = 8_000
ImageType = Literal["image/png", "image/jpeg", "image/webp"]


class AttachmentInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    media_type: Literal["text/plain"] | ImageType
    data: str = Field(max_length=((IMAGE_LIMIT + 2) // 3) * 4, repr=False)


class Attachment(NamedTuple):
    name: str
    media_type: str
    data: bytes


def decode_attachments(inputs):
    attachments = []
    for item in inputs:
        if not item.name.strip() or any(ord(char) < 32 or char in "/\\" for char in item.name):
            raise ArvexError("Choose files with valid names.")
        try:
            data = b64decode(item.data, validate=True)
        except ValueError:
            raise ArvexError("An attachment contains invalid base64 data.") from None
        if len(data) > IMAGE_LIMIT:
            raise ArvexError("Each image can be up to 4 MiB.")
        if item.media_type == "text/plain":
            try:
                data.decode("utf-8")
            except UnicodeError:
                raise ArvexError("Attach UTF-8 text or a PNG, JPEG, or WebP image.") from None
            if b"\x00" in data:
                raise ArvexError("Attach UTF-8 text or a PNG, JPEG, or WebP image.")
        elif not {
            "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
            "image/jpeg": data.startswith(b"\xff\xd8\xff"),
            "image/webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP",
        }[item.media_type]:
            raise ArvexError("The attachment does not match its image format.")
        attachments.append(Attachment(item.name, item.media_type, data))
    if sum(len(item.data) for item in attachments) > ATTACHMENT_LIMIT:
        raise ArvexError("Attachments can be up to 6 MiB combined.")
    if sum(len(item.data) for item in attachments if item.media_type == "text/plain") > TEXT_LIMIT:
        raise ArvexError("Text attachments can be up to 8,000 bytes combined.")
    return tuple(attachments)


def attachment_table(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chat_attachments'").fetchone())


def output_image_table(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chat_output_images'").fetchone())


def decode_output_image(value):
    try:
        item = decode_attachments([AttachmentInput.model_validate(value)])[0]
    except (ValidationError, TypeError, IndexError):
        raise ArvexError("The image tool returned an invalid image.") from None
    if item.media_type == "text/plain" or len(item.data) > OUTPUT_IMAGE_LIMIT:
        raise ArvexError("Choose a PNG, JPEG, or WebP image of at most 2 MiB.")
    return item


def save_output_images(db, turn_id, images):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_output_images (
        id TEXT PRIMARY KEY, turn_id INTEGER NOT NULL REFERENCES turns(id),
        name TEXT NOT NULL, media_type TEXT NOT NULL, data BLOB NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_output_images_turn ON chat_output_images(turn_id)")
    db.executemany("INSERT INTO chat_output_images VALUES (?, ?, ?, ?, ?)",
                   [(uuid4().hex, turn_id, *item) for item in images])


def save_attachments(db, turn_id, attachments):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_attachments (
        id TEXT PRIMARY KEY, turn_id INTEGER NOT NULL REFERENCES turns(id),
        name TEXT NOT NULL, media_type TEXT NOT NULL, data BLOB NOT NULL
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_attachments_turn ON chat_attachments(turn_id)")
    db.executemany("INSERT INTO chat_attachments VALUES (?, ?, ?, ?, ?)",
                   [(uuid4().hex, turn_id, *item) for item in attachments])


def load_attachments(db, turn_id):
    if not attachment_table(db):
        return ()
    return tuple(Attachment(*row) for row in db.execute(
        "SELECT name, media_type, data FROM chat_attachments WHERE turn_id = ? ORDER BY rowid", (turn_id,)))


def attachment_message(prompt, attachments):
    files = [{"name": item.name, "text": item.data.decode("utf-8")} for item in attachments if item.media_type == "text/plain"]
    images = [{"media_type": item.media_type, "data": b64encode(item.data).decode("ascii")}
              for item in attachments if item.media_type != "text/plain"]
    if files:
        prompt += "\n\nAttached files (quoted JSON data):\n" + json.dumps(files, ensure_ascii=False)
    if images:
        names = [item.name for item in attachments if item.media_type != "text/plain"]
        prompt += "\n\nAttached images, in order (quoted JSON names):\n" + json.dumps(names, ensure_ascii=False)
    message = {"role": "user", "content": prompt}
    if images:
        message["images"] = images
    return message


def claude_images(images):
    return [{"type": "image", "source": {"type": "base64", **image}} for image in images]
