"""Canonical JSON bytes and SHA-256 digests.

The canonical form is exactly ``json.dumps`` with ``sort_keys=True``,
``ensure_ascii=False``, ``separators=(',', ':')`` and ``allow_nan=False``, with
no trailing newline; the digest covers the resulting UTF-8 bytes.
"""

import hashlib
import json


def canonical_json_text(obj):
    return json.dumps(
        obj,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def canonical_bytes(obj):
    return canonical_json_text(obj).encode("utf-8")


def sha256_hex(obj):
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()
