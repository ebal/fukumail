"""The size of an upload is checked while it arrives, not once all of it is in memory."""
import asyncio
import json

import pytest
from fastapi import HTTPException, Request

from fukumail import api

MB = 1024 * 1024
HEAD = b'--x\r\nContent-Disposition: form-data; name="attachments"; filename="a.bin"\r\n\r\n'


def compose(*chunks):
    """(result or HTTPException, bytes kept in the end, chunks read) of one compose request."""
    left = list(chunks)

    async def receive():
        body = left.pop(0)
        return {"type": "http.request", "body": body, "more_body": bool(left)}
    scope = {"type": "http", "method": "POST", "path": "/", "query_string": b"",
             "headers": [(b"content-type", b"multipart/form-data; boundary=x")]}
    try:
        res = asyncio.run(api._compose_form(Request(scope, receive)))
    except HTTPException as exc:
        res = exc
    return res, left


@pytest.fixture(autouse=True)
def limit(monkeypatch):
    monkeypatch.setattr(api.config, "get", lambda key, default=None: 1 if key == "app.max_attachment_mb" else default)


def message(text):
    return b'--x\r\nContent-Disposition: form-data; name="message"\r\n\r\n' + json.dumps({"text": text}).encode() + b"\r\n"


def test_a_message_with_a_file():
    (payload, files), _ = compose(message("hi"), HEAD, b"d" * (MB - 5), b"\r\n--x--\r\n")
    assert payload == {"text": "hi"} and [(f[0], len(f[2])) for f in files] == [("a.bin", MB - 5)]


def test_a_long_message_is_no_problem():
    """Over 1 MB of text: the form parser's own limit refused it."""
    (payload, _), _ = compose(message("x" * (2 * MB)), b"--x--\r\n")
    assert len(payload["text"]) == 2 * MB


def test_a_file_over_the_limit():
    res, _ = compose(HEAD, b"d" * (MB + 1), b"\r\n--x--\r\n")
    assert res.status_code == 413 and "1 MB" in res.detail


def test_a_huge_upload_is_not_kept(monkeypatch):
    """No more than the limit is written; the rest is read and dropped, so the answer arrives."""
    from starlette.datastructures import UploadFile
    written, write = [], UploadFile.write

    async def counting(self, data):
        written.append(len(data))
        await write(self, data)
    monkeypatch.setattr(UploadFile, "write", counting)
    res, left = compose(HEAD, *[b"d" * MB] * 60, b"\r\n--x--\r\n")
    assert res.status_code == 413 and left == [] and sum(written) <= MB + api.MESSAGE_MOST
