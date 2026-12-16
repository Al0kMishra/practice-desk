"""Blob storage on the local filesystem (object storage in production).

Originals are content-addressed under their tenant prefix:
    blobs/<firm_id>/<workspace_id>/<sha256>
Rendered page images (used by the evidence viewer):
    renders/<document_id>/p<page>.jpg
Paths are built only from server-generated ids and hex digests, never from the
uploaded filename, so a hostile filename cannot escape the data directory.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from PIL import Image

from .config import get_settings

_ID = re.compile(r"^[a-z]+_[0-9a-f]{32}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")


def _check(*parts: str) -> None:
    for p in parts:
        if not (_ID.match(p) or _HEX.match(p)):
            raise ValueError("invalid storage key")


def blob_path(firm_id: str, workspace_id: str, sha256: str) -> Path:
    _check(firm_id, workspace_id, sha256)
    return get_settings().blob_dir / firm_id / workspace_id / sha256


def put_blob(firm_id: str, workspace_id: str, sha256: str, data: bytes) -> Path:
    p = blob_path(firm_id, workspace_id, sha256)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, p)  # atomic publish of the blob
    return p


def read_blob(firm_id: str, workspace_id: str, sha256: str) -> bytes:
    return blob_path(firm_id, workspace_id, sha256).read_bytes()


def render_path(document_id: str, page_no: int) -> Path:
    _check(document_id)
    return get_settings().render_dir / document_id / f"p{int(page_no)}.jpg"


def save_renders(document_id: str, images: list[Image.Image]) -> list[tuple[int, Path, int, int]]:
    out = []
    d = get_settings().render_dir / document_id
    d.mkdir(parents=True, exist_ok=True)
    for i, im in enumerate(images, start=1):
        p = render_path(document_id, i)
        tmp = p.with_suffix(".tmp.jpg")
        im.convert("RGB").save(tmp, "JPEG", quality=85)
        os.replace(tmp, p)
        out.append((i, p, im.width, im.height))
    return out


def delete_document_files(document_id: str) -> None:
    _check(document_id)
    shutil.rmtree(get_settings().render_dir / document_id, ignore_errors=True)
