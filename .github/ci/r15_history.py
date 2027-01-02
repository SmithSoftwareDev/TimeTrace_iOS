# SPDX-License-Identifier: AGPL-3.0-only
"""R15 only. Authenticate a fresh, complete export before making private replay views."""
from contextlib import ExitStack
from decimal import Decimal
import hashlib
import json
import math
import os
import re
import tempfile

import r10
import r13_evidence as transport
from r10_evidence import sf, ap, fe, require

HISTORY = transport.HISTORY
ROLE = ("milliseconds", "peak_bytes")
OPERATIONS = {"reopen", "calendar", "saveOne", "editOne", "deleteOne", "selected10", "handoff10"}
SIZES = ("1000", "10000", "20000")
FORMS = {"bare", "json", "index", "uuid", "index_uuid"}
ISSUES = {"title", "extension", "suffix", "suffix_json", "repeated_extension", "owner",
          "context", "repetition", "alias", "cardinality", "missing", "unexpected", "duplicate",
          "timestamp", "file", "changed", "manifest", "type", "payload", "fields", "number",
          "order", "replay", "conflict", "unsupported_metadata", "ordinal", "hex", "numeric", "separator", "elapsed"}
UUID = r"[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}){3}-[A-Fa-f0-9]{12}"
DECORATIONS = (("index", r"_[01]"), ("uuid", "_" + UUID), ("index_uuid", "_[01]_" + UUID))


class Invalid(ValueError):
    def __init__(self, kind, role="history"):
        require(kind in ISSUES and role in (*ROLE, "history"))
        self.kind, self.role = kind, role
        super().__init__(kind)


def check(condition, issue, role="history"):
    if not condition:
        raise Invalid(issue, role)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def label(value):
    check(type(value) is str and 0 < len(value) <= 160 and value.isascii()
          and value.isprintable() and value.strip() == value and not set(value) & set("/%\\"), "title")
    for i, stem in enumerate(HISTORY):
        if value == stem:
            return i, "bare"
        if value == stem + ".json":
            return i, "json"
        for form, pattern in DECORATIONS:
            if re.fullmatch(stem + pattern + r"\.json", value):
                return i, form
        if value.startswith(stem):
            suffix = value[len(stem):]
            if suffix.endswith(".json.json"):
                raise Invalid("repeated_extension", ROLE[i])
            if suffix.startswith("."):
                raise Invalid("extension", ROLE[i])
            if re.fullmatch(r"_[2-9](_" + UUID + r")?\.json", suffix):
                raise Invalid("ordinal", ROLE[i])
            if re.fullmatch(r"_[0-9]{2,19}\.json", suffix):
                raise Invalid("numeric", ROLE[i])
            if re.fullmatch(r"_(?:[01]_)?[A-Fa-f0-9]{8,64}\.json", suffix):
                raise Invalid("hex", ROLE[i])
            if suffix.startswith((" ", "-")):
                raise Invalid("separator", ROLE[i])
            raise Invalid("suffix_json" if suffix.endswith(".json") else "suffix", ROLE[i])
    raise Invalid("unexpected")


def owner(obj, device, values, window, role):
    detail = role != "history"
    allowed = transport.DETAIL_FIELDS if detail else transport.METHOD_FIELDS | {"attachments"}
    check(set(obj) <= allowed, "unsupported_metadata", role)
    check(type(obj.get("repetitionNumber", 1)) is int and obj.get("repetitionNumber", 1) == 1
          and obj.get("arguments", []) == [], "repetition", role)
    check(obj.get("isAssociatedWithFailure", False) is False and obj.get("result", "Passed") == "Passed",
          "context", role)
    if detail:
        check(obj.get("uniformTypeIdentifier", "public.json") == "public.json", "type", role)
        if "timestamp" in obj:
            stamp = obj["timestamp"]
            check(type(stamp) in (int, float) and 0 < stamp < 1e11 and math.isfinite(stamp)
                  and any(window[0] - 10**9 <= (stamp + epoch) * 10**9 <= window[1] + 10**9
                          for epoch in (0, 978307200)), "timestamp", role)
    for field in sf.SHARED:
        if field in obj:
            check(field in values and obj[field] == values[field], "context", role)
    try:
        check(transport.context(obj, ap.METRICS, False, {"deviceId": device}, values, detail) == "exact", "owner", role)
    except (TypeError, KeyError, AttributeError) as exc:
        raise Invalid("owner", role) from exc


def decode(raw, role):
    try:
        # The normal decoder rejects duplicate keys and nonstandard constants.
        result = r10.parse_evidence(raw)
        exact = json.loads(raw.decode("utf8"), parse_float=Decimal)
    except Exception as exc:
        raise Invalid("payload", role) from exc
    check(type(result) is dict, "fields", role)
    if role == ROLE[0]:
        check(set(result) == set(SIZES), "fields", role)
        for key, row in result.items():
            check(type(row) is dict and set(row) == OPERATIONS, "fields", role)
            for op, v in row.items():
                check(type(v) in (float, int) and 0 < v <= 1800000 and math.isfinite(v)
                      and 0 < exact[key][op] <= 1800000, "number", role)
    else:
        check(set(result) == {"baseline", *SIZES}, "fields", role)
        last = 0
        for key in ("baseline", *SIZES):
            n = result[key]
            check(type(n) is int and 0 < n < 2**63, "number", role)
            check(n >= last, "order", role)
            last = n
    return result


def sample(fd, name, window, role, limit=8192):
    try:
        return transport.snapshot(fd, name, limit, window)
    except Exception as exc:
        raise Invalid("file", role) from exc


def snapshot(folder, device, binding, window, ended=None):
    check(r10.canonical_uuid(device) and type(binding) is dict and type(window) is tuple
          and len(window) == 2 and all(type(n) is int for n in window) and 0 < window[0] <= window[1],
          "context")
    stamp_window = window if ended is None else ended
    check(type(stamp_window) is tuple and len(stamp_window) == 2 and
          all(type(n) is int for n in stamp_window) and
          window[0] <= stamp_window[0] <= stamp_window[1] <= window[1], "timestamp")
    epochs = set()
    values = dict(binding)
    with ExitStack() as stack:
        fd = r10.open_folder(stack, folder)
        original = sample(fd, "manifest.json", window, "history", 4_000_000)
        try:
            rows = r10.parse_evidence(original)
        except Exception as exc:
            raise Invalid("manifest") from exc
        check(type(rows) is list, "manifest")
        check(len(rows) == 1 and type(rows[0]) is dict, "cardinality" if rows else "missing")
        row = rows[0]
        check(row.get("testIdentifier") in sf.aliases(ap.METRICS), "owner")
        owner(row, device, values, window, "history")
        items = row.get("attachments")
        check(type(items) is list and len(items) <= 256, "cardinality")
        names, entries = {"manifest.json"}, {}
        for item in items:
            check(type(item) is dict, "manifest")
            idx, form = label(item.get("suggestedHumanReadableName"))
            role = ROLE[idx]
            check(idx not in entries, "duplicate", role)
            owner(item, device, values, stamp_window, role)
            if "timestamp" in item:
                epochs.add(0 if item["timestamp"] * 10**9 >= stamp_window[0] - 10**9 else 978307200)
                check(len(epochs) == 1, "timestamp", role)
            name = item.get("exportedFileName")
            check(type(name) is str and re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,239}", name)
                  and name.casefold() not in names and not name.endswith("."), "alias", role)
            names.add(name.casefold())
            entries[idx] = (name, form)
        for i in range(2):
            check(i in entries, "missing", ROLE[i])
        check(set(os.listdir(fd)) == {"manifest.json", *(n for n, _ in entries.values())}, "unexpected")
        parts = [sample(fd, entries[i][0], window, ROLE[i]) for i in range(2)]
        forms = [entries[i][1] for i in range(2)]
    return original, parts, forms


def private_view(path, original, parts):
    """The export filenames are never used for role inference or destination paths."""
    row, = r10.parse_evidence(original)
    row["testIdentifier"] = ap.METRICS + "()"
    if "testName" in row:
        row["testName"] = ap.METRICS.split("/")[-1] + "()"
    for item in row["attachments"]:
        idx, _ = label(item["suggestedHumanReadableName"])
        item["suggestedHumanReadableName"] = HISTORY[idx]
        item["exportedFileName"] = ROLE[idx] + ".json"
        (path / item["exportedFileName"]).write_bytes(parts[idx])
    (path / "manifest.json").write_text(json.dumps([row], allow_nan=False), encoding="utf8")


def verify(folder, device, binding, window, ended=None):
    try:
        original, parts, forms = snapshot(folder, device, binding, window, ended)
        data = dict(main_actor_ms=decode(parts[0], ROLE[0]), sha256=sha(parts[0]),
                    peak_rss_bytes=decode(parts[1], ROLE[1]), memory_sha256=sha(parts[1]))
        proof = dict(manifest=sha(original), forms=forms, bytes_sha256=list(map(sha, parts)))
        with tempfile.TemporaryDirectory(dir=folder.parent) as scratch:
            view = r10.Path(scratch)
            private_view(view, original, parts)
            import native_evidence as native
            reread = {**native.history(view), **native.memory(view)}
            check(data == reread, "conflict")
            r10.q.measurements({k: data[k] for k in ("main_actor_ms", "sha256")}, view)
            check(r10.q.memory_count(data, view) == 4, "conflict")
        check(snapshot(folder, device, binding, window, ended) == (original, parts, forms), "changed")
        return data, proof
    except Invalid:
        raise
    except Exception as exc:
        raise Invalid("replay") from exc
