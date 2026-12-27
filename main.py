#!/usr/bin/env python3
"""Sandbox entrypoint for the Harbor Options Drift entry.

Copies the committed PREDICTED.json (next to this file) to
/output/PREDICTED.json after validating its shape. The output is
deterministic (sorted keys, 2-space indent, trailing newline) and
written atomically with mode 644.

Stdlib only, fully offline, no secrets. The OUTPUT_DIR environment
variable overrides the default /output directory (used for local
testing where /output cannot be created).
"""

import json
import os
import re
import sys
import tempfile
from pathlib import Path

CLIENT_ORDER_ID_RE = re.compile(r"^mf1:[a-z2-7]{40}$")
MAX_INPUT_BYTES = 1024 * 1024


def fail(message):
    print(f"error: {message}", file=sys.stderr)
    return 1


def validate_payload(payload):
    """Raise ValueError with a clear message if the payload is invalid."""
    if not isinstance(payload, dict):
        raise ValueError("PREDICTED.json must be a JSON object")

    handle = payload.get("handle")
    if not isinstance(handle, str) or not handle.strip():
        raise ValueError("handle must be a non-empty string")

    order = payload.get("order")
    if not isinstance(order, dict):
        raise ValueError("order must be a JSON object")

    client_order_id = order.get("client_order_id")
    if not isinstance(client_order_id, str) or not CLIENT_ORDER_ID_RE.match(
        client_order_id
    ):
        raise ValueError(
            "order.client_order_id must match mf1:<40 base32 lowercase chars>"
        )

    receipt = payload.get("receipt")
    if not isinstance(receipt, dict):
        raise ValueError("receipt must be a JSON object")

    version = receipt.get("version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError("receipt.version must be an integer")


def main():
    source = Path(__file__).resolve().parent / "PREDICTED.json"
    output_dir = Path(os.environ.get("OUTPUT_DIR") or "/output")
    destination = output_dir / "PREDICTED.json"

    try:
        size = source.stat().st_size
    except OSError as exc:
        return fail(f"cannot read {source}: {exc}")
    if size > MAX_INPUT_BYTES:
        return fail(
            f"PREDICTED.json is {size} bytes, over the {MAX_INPUT_BYTES}-byte limit"
        )

    try:
        raw = source.read_bytes()
    except OSError as exc:
        return fail(f"cannot read {source}: {exc}")
    if len(raw) > MAX_INPUT_BYTES:
        return fail(
            f"PREDICTED.json is {len(raw)} bytes, over the "
            f"{MAX_INPUT_BYTES}-byte limit"
        )

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return fail(f"PREDICTED.json is not valid UTF-8 JSON: {exc}")

    try:
        validate_payload(payload)
    except ValueError as exc:
        return fail(str(exc))

    rendered = (
        json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return fail(f"cannot create output directory {output_dir}: {exc}")

    tmp_path = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(output_dir), prefix=".PREDICTED.", suffix=".tmp"
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "wb") as handle_file:
            handle_file.write(rendered)
            handle_file.flush()
            os.fsync(handle_file.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, destination)
        tmp_path = None
        os.chmod(destination, 0o644)
    except OSError as exc:
        return fail(f"cannot write {destination}: {exc}")
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass

    return 0


if __name__ == "__main__":
    sys.exit(main())
