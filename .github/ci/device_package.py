#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Package and verify the pinned unsigned device candidate, without signing."""
import argparse
import hashlib
import json
import os
import plistlib
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import subprocess
import tarfile
import zipfile

COMMIT = "2653e46677e2593613b437cf8a265f760bffc656"
TREE = "798ee24ecd39fe325c96cf6a9b5dfcb7192b1cf0"
PREFIX = "TimeTrace-v0.1-build3-2653e46"
IPA = PREFIX + "-unsigned.ipa"
SOURCE_ARCHIVE = PREFIX + "-source.tar.gz"
CHECKSUM = "SHA256SUMS.txt"
CONTENT_NAMES = {IPA, SOURCE_ARCHIVE, "BUILD_INFO.json", "LICENSE",
                 "build-device.sh", "device_package.py", "README-TESTING.md"}
MAX_BYTES = 20 * 1024 * 1024
APP_ROOT = "Payload/TimeTrace.app/"
EXPECTED_PLIST = {"CFBundleIdentifier": "org.example.MomentLine",
                  "CFBundleExecutable": "TimeTrace",
                  "CFBundlePackageType": "APPL",
                  "CFBundleVersion": "3", "CFBundleShortVersionString": "0.1",
                  "MinimumOSVersion": "17.0", "CFBundleSupportedPlatforms": ["iPhoneOS"],
                  "UIDeviceFamily": [1], "DTPlatformName": "iphoneos"}
XCODE_RE = re.compile(r"Xcode [0-9.]+\nBuild version [A-Za-z0-9]+")
SDK_RE = re.compile(r"[0-9]+(?:\.[0-9]+){1,2}")

def require(ok, message):
    if not ok:
        raise ValueError(message)

def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()

def digest_file(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for buf in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(buf)
    return h.hexdigest()

def safe_name(name):
    p = PurePosixPath(name)
    require(not p.is_absolute() and bool(p.parts) and
            all(part not in (".", "..") for part in p.parts)
            and "\\" not in name and "\x00" not in name
            and name.rstrip("/") == p.as_posix(),
            "Unsafe archive member name")
    return p

def git_hash(typ, data):
    return hashlib.sha1(typ.encode() + b" " + str(len(data)).encode() + b"\0" + data).digest()

def source_tree(archive):
    """Reconstruct Git tree from the archive's actual regular files and modes."""
    root = {}
    files = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            name = safe_name(member.name)
            require(name.parts[0] == "TimeTrace-source", "Unexpected source archive root")
            if member.isdir():
                continue
            require(member.isfile() and len(name.parts) > 1, "Unexpected nonregular source entry")
            require(member.size <= MAX_BYTES and len(files) < 35, "Source archive size/inventory exceeded")
            path = "/".join(name.parts[1:])
            require(path not in files, "Duplicate source entry")
            data = tar.extractfile(member).read()
            require(len(data) == member.size, "Truncated source archive member")
            files[path] = data
            node = root
            for part in name.parts[1:-1]:
                node = node.setdefault(part, {})
                require(isinstance(node, dict), "Directory/file collision")
            filename = name.parts[-1]
            require(filename not in node, "Duplicate source path")
            node[filename] = ("100755" if member.mode & 0o111 else "100644",
                              git_hash("blob", data))
    require(len(files) == 35, "Unexpected source inventory")
    def tree_hash(node):
        items = []
        for name, value in node.items():
            is_dir = isinstance(value, dict)
            mode, sha = ("40000", tree_hash(value)) if is_dir else value
            sort_key = name.encode() + (b"/" if is_dir else b"")
            items.append((sort_key, mode.encode() + b" " + name.encode() + b"\0" + sha))
        return git_hash("tree", b"".join(item[1] for item in sorted(items)))
    require(tree_hash(root).hex() == TREE, "Corresponding source tree mismatch")
    return files

def macho_metadata(data):
    require(len(data) >= 32 and data[:4] == b"\xcf\xfa\xed\xfe", "Not a thin little-endian Mach-O 64 binary")
    _, cpu, _, kind, count, cmd_bytes, _, _ = struct.unpack_from("<8I", data)
    require(cpu == 0x0100000C and kind == 2, "Not an arm64 device executable")
    require(0 < count <= 4096 and 32 + cmd_bytes <= len(data), "Invalid Mach-O load command table")
    cursor, builds, signed = 32, [], False
    for _ in range(count):
        require(cursor + 8 <= 32 + cmd_bytes, "Truncated Mach-O load command")
        cmd, size = struct.unpack_from("<2I", data, cursor)
        require(size >= 8 and size % 4 == 0 and cursor + size <= 32 + cmd_bytes,
                "Invalid Mach-O load command size")
        if cmd == 0x32:  # LC_BUILD_VERSION
            require(size >= 24, "Invalid build version command")
            platform, minos, sdk, _ = struct.unpack_from("<4I", data, cursor + 8)
            builds.append((platform, minos, sdk))
        elif cmd == 0x1D:  # LC_CODE_SIGNATURE
            require(size >= 16, "Invalid signature command")
            _, sigsize = struct.unpack_from("<2I", data, cursor + 8)
            signed |= sigsize != 0
        elif cmd == 0x2C:  # LC_ENCRYPTION_INFO_64
            require(size >= 24, "Invalid encryption command")
            _, _, cryptid, _ = struct.unpack_from("<4I", data, cursor + 8)
            require(cryptid == 0, "Unexpected encrypted executable")
        cursor += size
    require(cursor == 32 + cmd_bytes and len(builds) == 1, "Unexpected build command inventory")
    platform, minos, sdk = builds[0]
    require(platform == 2 and minos == (17 << 16), "Not iOS device platform / minimum iOS 17.0")
    require(not signed, "Unexpected embedded Mach-O signature")
    v = lambda n: f"{n >> 16}.{(n >> 8) & 255}.{n & 255}"
    return {"architecture": "arm64", "platform": "iOS device",
            "minimum_os": v(minos), "sdk": v(sdk), "unsigned": True,
            "executable_sha256": digest_bytes(data)}

def reject_private_app_member(path):
    parts = PurePosixPath(path).parts
    require(not any(part in {"_CodeSignature", "SC_Info", "embedded.mobileprovision",
                             "Frameworks", "PlugIns", ".git", "__MACOSX", ".DS_Store"}
                    for part in parts), "Unexpected signed, embedded or private app content")
    require(not PurePosixPath(path).suffix.lower() in
            {".mobileprovision", ".p12", ".pem", ".key", ".cer", ".xcresult",
             ".dsym", ".log", ".sqlite", ".sqlite3"}, "Unexpected app member")

def inspect_ipa(path, source):
    require(path.is_file() and path.stat().st_size < MAX_BYTES, "IPA size limit exceeded")
    with zipfile.ZipFile(path) as z:
        require(len(z.infolist()) < 100 and len(z.namelist()) == len(set(z.namelist())),
                "Unexpected or duplicate IPA inventory")
        require(sum(i.file_size for i in z.infolist()) < 4 * MAX_BYTES, "IPA expanded size limit exceeded")
        for entry in z.infolist():
            safe_name(entry.filename)
            require(entry.filename.startswith(APP_ROOT), "Unexpected IPA root")
            reject_private_app_member(entry.filename[len(APP_ROOT):])
            require(not stat.S_ISLNK(entry.external_attr >> 16), "Unexpected IPA symlink")
        require(z.testzip() is None, "IPA CRC failure")
        info = plistlib.loads(z.read(APP_ROOT + "Info.plist"))
        require(all(info.get(k) == v for k, v in EXPECTED_PLIST.items()),
                "Bundle metadata does not match qualified app")
        require(plistlib.loads(z.read(APP_ROOT + "PrivacyInfo.xcprivacy")) ==
                plistlib.loads(source["TimeTrace/PrivacyInfo.xcprivacy"]), "Privacy manifest mismatch")
        entry = z.getinfo(APP_ROOT + "TimeTrace")
        require(bool((entry.external_attr >> 16) & 0o111), "Device executable mode missing")
        metadata = macho_metadata(z.read(entry))
        metadata.update({"bundle_identifier": info["CFBundleIdentifier"],
                         "version": info["CFBundleShortVersionString"],
                         "build": info["CFBundleVersion"],
                         "privacy_manifest_matches_source": True})
        return metadata

def verify(directory):
    require({p.name for p in directory.iterdir()} == CONTENT_NAMES | {CHECKSUM},
            "Unexpected package inventory")
    require(all(p.is_file() and not p.is_symlink() for p in directory.iterdir()),
            "Package contains a symlink/nonregular file")
    require(sum(p.stat().st_size for p in directory.iterdir()) < MAX_BYTES, "Package exceeds size cap")
    expected = {}
    for line in (directory / CHECKSUM).read_text().splitlines():
        require(re.fullmatch(r"[0-9a-f]{64}  [A-Za-z0-9._-]+", line) is not None, "Malformed checksums")
        sha, name = line.split("  ", 1)
        require(name not in expected, "Duplicate checksum")
        expected[name] = sha
    require(set(expected) == CONTENT_NAMES, "Checksum inventory mismatch")
    require(all(digest_file(directory / name) == sha for name, sha in expected.items()),
            "Package member SHA-256 mismatch")
    source = source_tree(directory / SOURCE_ARCHIVE)
    require((directory / "LICENSE").read_bytes() == source["LICENSE"], "License mismatch")
    meta = json.loads((directory / "BUILD_INFO.json").read_text())
    require(meta["commit"] == COMMIT and meta["tree"] == TREE and
            meta["configuration"] == "Release" and meta["source_inventory"] == 35,
            "Build metadata identity mismatch")
    require(XCODE_RE.fullmatch(meta["xcode"]) is not None and
            SDK_RE.fullmatch(meta["iphoneos_sdk"]) is not None, "Unapproved toolchain metadata")
    actual = inspect_ipa(directory / IPA, source)
    require(actual == meta["device_binary"] and
            meta["ipa_sha256"] == expected[IPA] and
            meta["corresponding_source_sha256"] == expected[SOURCE_ARCHIVE],
            "Binary metadata mismatch")
    print("TIMETRACE_DEVICE_EVIDENCE " + json.dumps({
        "commit": COMMIT, "tree": TREE, "configuration": "Release",
        "xcode": meta["xcode"], "iphoneos_sdk": meta["iphoneos_sdk"],
        "device_binary": actual, "ipa_sha256": expected[IPA],
        "corresponding_source_sha256": expected[SOURCE_ARCHIVE],
        "source_inventory": 35, "package_bytes": sum(p.stat().st_size for p in directory.iterdir()),
        "checksum_inventory": expected, "physical_acceptance": "not performed"
    }, sort_keys=True, separators=(",", ":")))

def pack(source, app, directory, xcode, sdk, shell):
    require(not any(directory.iterdir()), "Package directory not empty")
    require(app.name == "TimeTrace.app" and app.is_dir() and not app.is_symlink(), "Missing built app")
    require(XCODE_RE.fullmatch(xcode) is not None and SDK_RE.fullmatch(sdk) is not None,
            "Unexpected toolchain version output")
    actual_commit = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    actual_tree = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD^{tree}"], text=True).strip()
    clean = subprocess.check_output(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=all"])
    require(actual_commit == COMMIT and actual_tree == TREE and not clean, "Source checkout mismatch")
    with (directory / SOURCE_ARCHIVE).open("wb") as f:
        subprocess.run(["git", "-C", str(source), "archive", "--format=tar.gz",
                        "--prefix=TimeTrace-source/", COMMIT], check=True, stdout=f)
    public_source = source_tree(directory / SOURCE_ARCHIVE)
    files = []
    for p in sorted(app.rglob("*")):
        require(not p.is_symlink(), "Unexpected app symlink")
        relative = p.relative_to(app).as_posix()
        reject_private_app_member(relative)
        if p.is_dir():
            continue
        require(p.is_file(), "Unexpected app nonregular file")
        files.append((p, APP_ROOT + relative))
    require(0 < len(files) < 100 and sum(p.stat().st_size for p, _ in files) < MAX_BYTES,
            "App inventory/size exceeds cap")
    with zipfile.ZipFile(directory / IPA, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p, name in files:
            z.write(p, name)
    actual = inspect_ipa(directory / IPA, public_source)
    meta = {"commit": COMMIT, "tree": TREE, "configuration": "Release",
            "xcode": xcode, "iphoneos_sdk": sdk, "source_inventory": 35,
            "device_binary": actual, "ipa_sha256": digest_file(directory / IPA),
            "corresponding_source_sha256": digest_file(directory / SOURCE_ARCHIVE)}
    (directory / "BUILD_INFO.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    (directory / "LICENSE").write_bytes(public_source["LICENSE"])
    shutil.copy2(shell, directory / "build-device.sh")
    shutil.copy2(Path(__file__), directory / "device_package.py")
    (directory / "README-TESTING.md").write_text(
        "# TimeTrace v0.1 (build 3) — unsigned development build\n\n"
        "For isolated fictional-data physical acceptance testing only. Not an installable "
        "signed app, release or claim of sensitive-data readiness. Use owner-controlled "
        "signing with a disposable test installation; never overwrite real data.\n\n"
        "Source: https://github.com/SmithSoftwareDev/TimeTrace_iOS/commit/" + COMMIT + "\n"
        "Exact corresponding source archive and AGPL-3.0-only license included. "
        "Reproduce on macOS/Xcode by checking out that exact Git commit and using "
        "build-device.sh with the checkout and a fresh output directory. "
        "Use device_package.py verify DIRECTORY to check hashes, archive structure, "
        "binary metadata and corresponding source tree.\n")
    (directory / CHECKSUM).write_text("".join(
        f"{digest_file(directory / name)}  {name}\n" for name in sorted(CONTENT_NAMES)))
    verify(directory)

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pack")
    p.add_argument("source", type=Path)
    p.add_argument("app", type=Path)
    p.add_argument("directory", type=Path)
    p.add_argument("xcode")
    p.add_argument("sdk")
    p.add_argument("shell", type=Path)
    v = sub.add_parser("verify")
    v.add_argument("directory", type=Path)
    a = ap.parse_args()
    try:
        if a.command == "pack":
            pack(a.source, a.app, a.directory, a.xcode, a.sdk, a.shell)
        else:
            verify(a.directory)
    except ValueError as exc:
        raise SystemExit("Device package verification failed: " + str(exc))
    except Exception:
        raise SystemExit("Device package operation failed; inspect controlled local diagnostics.")
if __name__ == "__main__":
    main()
