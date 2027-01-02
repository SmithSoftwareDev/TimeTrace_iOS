# SPDX-License-Identifier: AGPL-3.0-only
"""Isolated second pass. Import only the reviewed source readers and the R6 replay gate."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import qualify as q
from device_package import require as demand


def check(value):
    demand(value, "Replay rejected")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def replay(source, path):
    scripts = source / "scripts"
    sys.path.insert(0, str(scripts))
    import qualify_simulator as reader
    import ci_gate
    import native_evidence as native
    for module in (reader, ci_gate, native):
        check(Path(module.__file__).resolve() == scripts / (module.__name__ + ".py"))
    check(reader.expected_tests is ci_gate.expected_tests and reader.native_evidence is native)
    q.SOURCE = source
    context = reader.parse_evidence((path / "receipt.json").read_bytes())
    data, device, proof = context["data"], context["device"], context["proof"]
    summary, tree = path / "summary.json", path / "tests.json"
    q.replay_unit(reader, data, summary, tree, device, "26.5")
    folder = path / "attachments"
    raw = native.regular(folder / "manifest.json", 4_000_000).read_bytes()
    check(sha(raw) == proof["manifest"])
    row, = reader.parse_evidence(raw)
    key = "TimeTraceTests/" + native.TIMING
    aliases = (native.TIMING, native.TIMING[:-2], key, key[:-2])
    check(row["testIdentifier"] in aliases)
    row["testIdentifier"] = key
    tags = ("TimeTraceHistoryMilliseconds", "TimeTraceHistoryPeakRSSBytes")
    found = {}
    for obj in [row, *row["attachments"]]:
        for alias in ("testIdentifier", "testIdentifierString", "nodeIdentifier"):
            check(alias not in obj or obj[alias] in aliases)
        uri = "test://com.apple.xcode/TimeTrace/" + key
        for alias in ("testIdentifierURL", "nodeIdentifierURL"):
            check(alias not in obj or obj[alias] in (uri, uri[:-2]))
        check(obj.get("targetName", "TimeTraceTests") == "TimeTraceTests")
        check(obj.get("testName", key.split("/")[-1]) in (key.split("/")[-1], key.split("/")[-1][:-2]))
        check(obj.get("isAssociatedWithFailure", False) is False and obj.get("result", "Passed") == "Passed")
        check(obj.get("deviceId", device).lower() == device.lower())
        check(type(obj.get("repetitionNumber", 1)) is int and obj.get("repetitionNumber", 1) == 1)
        if obj is row:
            if "testName" in obj:
                obj["testName"] = key.split("/")[-1]
            continue
        check(obj.get("uniformTypeIdentifier", "public.json") == "public.json")
        text = obj["suggestedHumanReadableName"]
        stem, = [s for s in tags if text.startswith(s)]
        suffix = text[len(stem):]
        if suffix in ("", ".json"):
            form = "bare" if not suffix else "json"
        else:
            check(suffix.startswith("_") and suffix.endswith(".json"))
            parts = suffix[1:-5].split("_")
            form = "index" if parts[0] in ("0", "1") else "uuid"
            if form == "index":
                parts = parts[1:]
                if parts:
                    form = "index_uuid"
            if form != "index":
                uuid, = parts
                check(list(map(len, uuid.split("-"))) == [8, 4, 4, 4, 12])
                check(re.fullmatch(r"[0-9a-fA-F]{32}", uuid.replace("-", "")))
        i = tags.index(stem)
        check(stem not in found and proof["forms"][i] == form)
        file = obj["exportedFileName"]
        check(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,239}", file))
        content = native.regular(folder / file, 8192).read_bytes()
        check(sha(content) == proof["bytes_sha256"][i])
        found[stem] = (file, content)
        obj["suggestedHumanReadableName"] = stem
    check(set(found) == set(tags))
    with tempfile.TemporaryDirectory(dir=path) as tmp:
        dest = Path(tmp)
        (dest / "manifest.json").write_text(json.dumps([row], allow_nan=False), encoding="utf8")
        for file, body in found.values():
            with (dest / file).open("xb") as f:
                f.write(body)
        samples = q.replay_measurements(reader, dest)
        check(json.dumps(samples, sort_keys=True, allow_nan=False) ==
              json.dumps(data["supplemental"], sort_keys=True, allow_nan=False))
    check((folder / "manifest.json").read_bytes() == raw)
    check([sha(x.read_bytes()) for x in (summary, tree)] == data["raw_sha256"])


if __name__ == "__main__":
    check(sys.flags.isolated and sys.dont_write_bytecode)
    replay(Path(sys.argv[1]), Path(sys.argv[2]))
