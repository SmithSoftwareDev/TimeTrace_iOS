# SPDX-License-Identifier: AGPL-3.0-only
"""Private evidence from an isolated, newly created simulator only."""
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import plistlib
import re
import stat
import uuid

from ci_gate import parse_evidence, read_evidence, verify_method_urls
from ui_gate import require

OPERATIONS = {"reopen", "calendar", "saveOne", "editOne", "deleteOne", "selected10", "handoff10"}
TIMING = "LogTests/testNativeReopenTimelineAndWriteMetrics()"
FILES = "TimeTraceUITests/testOfflineLocalSaveViaSystemFiles()"
FORMATS = {"md", "txt", "json", "pdf"}


def regular(path, limit):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= limit,
            "Unexpected evidence file")
    return path


def attachment(folder, title, test=TIMING):
    target = "TimeTraceUITests" if test == FILES else "TimeTraceTests"
    require(folder.is_dir() and not folder.is_symlink(), "No measurement export")
    manifest = read_evidence(regular(folder / "manifest.json", 4_000_000))
    require(isinstance(manifest, list), "Missing attachment inventory")
    candidates = []
    for item in manifest:
        for detail in item["attachments"]:
            label = detail.get("suggestedHumanReadableName", "")
            if label.startswith(title):
                require(label in (title, title + ".json"), "Unexpected attachment name")
                require(item["testIdentifier"] in (test, target + "/" + test),
                        "Timing attached to wrong test")
                if test == TIMING:
                    identity = target + "/" + TIMING
                    verify_method_urls(item, identity[:-2])
                    require(item.get("targetName", target) == target and
                            item.get("testName", TIMING.split("/")[1]) == TIMING.split("/")[1] and
                            all(item.get(k, TIMING) in (TIMING, TIMING[:-2], identity, identity[:-2])
                                for k in ("nodeIdentifier", "testIdentifierString")),
                            "Conflicting measurement aliases")
                elif "testIdentifierURL" in item:
                    projects = ("TimeTrace", "TimeTraceUI") if test == FILES else ("TimeTrace",)
                    require(item["testIdentifierURL"] in
                            ["test://com.apple.xcode/" + project + "/" + target + "/" + test
                             for project in projects], "Conflicting attachment identity")
                name = detail["exportedFileName"]
                require(isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,240}", name)
                        and not name.startswith("."), "Unsafe attachment name")
                candidates.append(folder / name)
    require(len(candidates) == 1, "Missing or repeated timing evidence")
    path = regular(candidates[0], 8192)
    raw = path.read_bytes()
    return parse_evidence(raw), hashlib.sha256(raw).hexdigest()


def memory(folder):
    samples, digest = attachment(folder, "TimeTraceHistoryPeakRSSBytes")
    labels = ("baseline", "1000", "10000", "20000")
    require(isinstance(samples, dict) and set(samples) == set(labels),
            "Incomplete memory evidence")
    previous = 0
    for label in labels:
        value = samples[label]
        require(type(value) is int and 0 < value <= 2**63 - 1 and value >= previous,
                "Invalid process high-water mark")
        previous = value
    return {"peak_rss_bytes": samples, "memory_sha256": digest}


def history(folder):
    samples, digest = attachment(folder, "TimeTraceHistoryMilliseconds")
    require(isinstance(samples, dict) and set(samples) == {"1000", "10000", "20000"},
            "Incomplete history workloads")
    for values in samples.values():
        require(isinstance(values, dict) and set(values) == OPERATIONS and all(
            type(v) in (float, int) and 0 < v <= 1_800_000 and math.isfinite(v)
            for v in values.values()), "Invalid duration")
    return {"main_actor_ms": samples, "sha256": digest}


def local_folder(devices, device):
    # Never enumerate existing simulators, app stores or iCloud containers.
    require(str(uuid.UUID(device)).upper() == device, "Invalid disposable simulator identifier")
    groups = devices / device / "data/Containers/Shared/AppGroup"
    require(groups.resolve(strict=True) == devices.resolve(strict=True) / groups.relative_to(devices),
            "Redirected simulator data")
    found = []
    for group in groups.iterdir():
        if group.is_symlink() or not group.is_dir() or not re.fullmatch(r"[0-9A-Fa-f-]{36}", group.name):
            continue
        metadata = group / ".com.apple.mobile_container_manager.metadata.plist"
        if not metadata.exists():
            continue
        identifier = plistlib.loads(regular(metadata, 1024 * 1024).read_bytes()).get("MCMMetadataIdentifier")
        if identifier == "group.com.apple.FileProvider.LocalStorage":
            found.append(group / "File Provider Storage")
    require(len(found) == 1 and not found[0].is_symlink() and found[0].is_dir(),
            "Missing or ambiguous local Files provider")
    return found[0]


# PDFKit runs on the Mac, against the real copy in the simulator's local Files provider.
PDF_READER = """
import Foundation
import PDFKit
guard let document = PDFDocument(url: URL(fileURLWithPath: CommandLine.arguments[1])),
      !document.isEncrypted, document.pageCount == 1,
      let page = document.page(at: 0), page.annotations.isEmpty,
      let content = page.string else { exit(1) }
print(content)
"""


def correction(folder):
    event, digest = attachment(folder, "TimeTraceSelectedEvent", FILES)
    fields = {"created", "corrected", "createdOffset", "correctedOffset"}
    require(isinstance(event, dict) and set(event) == fields and
            all(type(v) is int for v in event.values()), "Invalid observed event")
    for label in ("created", "corrected"):
        require(0 < event[label] < 4_102_444_800 and abs(event[label + "Offset"]) <= 14 * 3600,
                "Invalid event interval")
    created = datetime.fromtimestamp(event["created"] + event["createdOffset"], timezone.utc)
    corrected = datetime.fromtimestamp(event["corrected"] + event["correctedOffset"], timezone.utc)
    require(corrected.day == 15 and corrected.year * 12 + corrected.month + 1 ==
            created.year * 12 + created.month, "Unexpected corrected date")
    return event, digest


def saved_outputs(folder, started, finished, pdf_text, *, observed=None):
    names = {"TimeTrace." + ext for ext in FORMATS}
    require({p.name for p in folder.iterdir() if p.name.casefold().startswith("timetrace")} == names,
            "Missing or repeated local Files output")
    data = {ext: regular(folder / ("TimeTrace." + ext), 4_000_000).read_bytes() for ext in FORMATS}
    rows = json.loads(data["json"].decode("utf-8"))
    require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict),
            "Unexpected export selection")
    stamp = rows[0].get("timestamp")
    require(isinstance(stamp, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", stamp)
            and stamp.isascii(), "Malformed timestamp")
    instant = datetime.fromisoformat(stamp[:-1] + "+00:00").timestamp()
    if observed is None:
        # Uncorrected-format fixtures retain their original interval checks.
        require(started <= instant <= finished, "Stale output")
    else:
        # The spoken UI value has whole-second precision. The formatter can
        # round the final fraction to the following exact millisecond boundary.
        require(math.floor(started) <= observed["created"] <= finished and
                observed["corrected"] <= instant <= observed["corrected"] + 1 and
                instant < started, "Output disagrees with the observed correction")
    expected = [{"message": "701", "timestamp": stamp}]
    require(data["json"] == json.dumps(expected, indent=2, separators=(",", " : ")).encode(),
            "Unexpected JSON bytes")
    line = "701 — " + stamp + "\n"
    require(data["md"] == ("# TimeTrace\n\n- " + line).encode() and data["txt"] == line.encode(),
            "Unexpected text or Markdown bytes")
    require(data["pdf"].startswith(b"%PDF-") and data["pdf"].rstrip().endswith(b"%%EOF") and
            pdf_text(folder / "TimeTrace.pdf").split() == ["TimeTrace", "701", stamp],
            "Unexpected PDF content")
    return {ext: hashlib.sha256(value).hexdigest() for ext, value in data.items()}


def collect(suite, command, result, device, started, finished, progress=None):
    require(suite in ("unit", "ui"), "Unknown evidence type")
    out = result.parent / "attachments"
    require(not out.exists() and not out.is_symlink(), "Stale attachment export")
    command("xcrun", "xcresulttool", "export", "attachments", "--path", str(result),
            "--output-path", str(out))
    if progress is not None:
        progress("attachment_validation")
    if suite == "unit":
        return {**history(out), **memory(out)}
    event, digest = correction(out)
    folder = local_folder(Path.home() / "Library/Developer/CoreSimulator/Devices", device)
    copies = saved_outputs(folder, started, finished,
                           lambda path: command("xcrun", "--sdk", "macosx", "swift",
                                                "-e", PDF_READER, str(path)), observed=event)
    return {"local_files_sha256": copies, "correction_sha256": digest}
