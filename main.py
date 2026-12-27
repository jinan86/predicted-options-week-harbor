#!/usr/bin/env python3
"""Sandbox entrypoint for Harbor Options Drift (predicted.gg options race).

Copies the committed PREDICTED.json from the repository root to
/output/PREDICTED.json after validating its structure. The output is a
canonical, deterministic re-serialization (sorted keys, fixed separators,
trailing newline) so repeated runs are byte-identical. The write is atomic
(temp file in the same directory + os.replace) and the result is chmod 644.

Stdlib only. No network, no secrets.
"""

import json
import os
import stat
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.join(HERE, "PREDICTED.json")
OUTPUT_DIR = "/output"
OUTPUT = os.path.join(OUTPUT_DIR, "PREDICTED.json")


def fail(message):
    print("error: " + message, file=sys.stderr)
    return 1


def validate(data):
    """Return an error string, or None when the payload is well-formed."""
    if not isinstance(data, dict):
        return "PREDICTED.json must contain a JSON object"

    handle = data.get("handle")
    if not isinstance(handle, str) or not handle.strip():
        return "handle must be a non-empty string"

    order = data.get("order")
    if not isinstance(order, dict):
        return "order must be an object"
    for field in ("id", "client_order_id", "symbol"):
        value = order.get(field)
        if not isinstance(value, str) or not value.strip():
            return "order.%s must be a non-empty string" % field
    if not str(order["client_order_id"]).startswith("mf1:"):
        return "order.client_order_id must start with 'mf1:'"

    receipt = data.get("receipt")
    if not isinstance(receipt, dict):
        return "receipt must be an object"
    version = receipt.get("version")
    # bool is a subclass of int; reject it explicitly.
    if not isinstance(version, int) or isinstance(version, bool):
        return "receipt.version must be an integer"

    return None


def main():
    try:
        with open(SOURCE, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        return fail("cannot read %s: %s" % (SOURCE, exc))

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return fail("PREDICTED.json is not valid JSON: %s" % exc)

    problem = validate(data)
    if problem:
        return fail(problem)

    canonical = (
        json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        + "\n"
    ).encode("utf-8")

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=OUTPUT_DIR, prefix=".predicted-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(canonical)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, OUTPUT)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    # Re-assert mode in case the filesystem masked it during replace.
    os.chmod(OUTPUT, 0o644)
    mode = stat.S_IMODE(os.stat(OUTPUT).st_mode)
    print(
        "wrote %s (%d bytes, mode %04o, handle=%s)"
        % (OUTPUT, len(canonical), mode, data["handle"])
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
