#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Package and verify the pinned unsigned device candidate, without signing."""
import argparse
import hashlib
import io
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
import zlib

COMMIT = "2d12a158c6fc936857f63f7ac79193b37d67a9b4"
TREE = "d14659db8c35c5b8517430ae40e354de59e80df7"
PREFIX = "TimeTrace-v0.1-build3-2d12a15"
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
XCODE_RE = re.compile(r"Xcode ([0-9]+(?:\.[0-9]+){0,2})\nBuild version [A-Za-z0-9]+")
SDK_RE = re.compile(r"[0-9]+(?:\.[0-9]+){1,2}")

def require(ok, message):
    if not ok:
        raise ValueError(message)

def require_current_toolchain(xcode, sdk):
    """Current D-PRE device candidate only; historical Phase D is separate."""
    match = XCODE_RE.fullmatch(xcode) if isinstance(xcode, str) else None
    require(match is not None and isinstance(sdk, str) and SDK_RE.fullmatch(sdk) is not None,
            "Unapproved toolchain metadata")
    require(int(match.group(1).split(".")[0]) >= 26 and int(sdk.split(".")[0]) >= 26,
            "Current device qualification requires Xcode 26+ and iOS SDK 26+")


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
            and name.removesuffix("/") == p.as_posix()
            and all(re.fullmatch(r"[A-Za-z0-9_.@+-]+", segment) and
                    not segment.endswith(".") for segment in p.parts),
            "Unsafe archive member name")
    return p

def git_hash(typ, data):
    return hashlib.sha1(typ.encode() + b" " + str(len(data)).encode() + b"\0" + data).digest()

def source_bytes(path):
    """A single gzip stream, one global commit record and no unlisted TAR data."""
    compressed = path.read_bytes()
    require(len(compressed) >= 18 and compressed[:3] == b"\x1f\x8b\x08"
            and compressed[3] in (0, 8), "Unexpected gzip metadata")
    if compressed[3] == 8:
        require(compressed[10:].startswith(SOURCE_ARCHIVE.removesuffix(".gz").encode() + b"\0"),
                "Unapproved gzip filename")
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        raw = decoder.decompress(compressed, MAX_BYTES + 1)
    except zlib.error as exc:
        raise ValueError("Invalid compressed source") from exc
    require(len(raw) <= MAX_BYTES and decoder.eof and not decoder.unused_data
            and not decoder.unconsumed_tail, "Incomplete or extra gzip data")
    require(len(raw) % 512 == 0, "Truncated TAR block")
    pos = 0
    while pos + 512 <= len(raw):
        header = raw[pos:pos + 512]
        if not any(header):
            break
        for start, stop in ((0, 100), (265, 297), (297, 329)):
            _, _, extra = header[start:stop].partition(b"\0")
            require(not any(extra), "Unlisted TAR header data")
        require(header[257:265] == b"ustar\x0000" and not any(header[157:257])
                and not any(header[345:]), "Unexpected TAR header fields")
        for start, stop in ((100, 108), (108, 116), (116, 124), (124, 136), (136, 148),
                            (148, 156), (329, 337), (337, 345)):
            require(re.fullmatch(rb"[0-7]*[\x00 ]*", header[start:stop]), "Invalid TAR numeric field")
        require(header[156:157] in ((b"g",) if pos == 0 else (b"0", b"5")), "Unexpected TAR record")
        length = int(header[124:136].strip(b" \0"), 8)
        end = pos + 512 + length
        following = (end + 511) // 512 * 512
        require(following <= len(raw) and not any(raw[end:following]), "Unlisted TAR payload data")
        if pos == 0:
            require(header[:100].rstrip(b"\0") in (b"pax_global_header", b"././@PaxHeader")
                    and raw[512:end] == ("52 comment=" + COMMIT + "\n").encode(),
                    "Unexpected source provenance record")
        pos = following
    require(pos > 0 and pos + 1024 <= len(raw) and not any(raw[pos:]), "Invalid TAR ending")
    return raw


def source_tree(archive):
    """Reconstruct Git tree from the archive's actual regular files and modes."""
    root = {}
    files = {}
    directories = set()
    total = 0
    require(not archive.is_symlink() and archive.stat().st_size < MAX_BYTES, "Source archive size/type")
    require(archive.is_file() and archive.stat().st_nlink == 1, "Expected unique regular archive")
    raw = source_bytes(archive)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        for member in tar:
            require(member.pax_headers == {"comment": COMMIT} and not member.linkname
                    and not member.issparse() and member.uid == member.gid == 0
                    and member.uname == member.gname == "root", "Untrusted source metadata")
            name = safe_name(member.name)
            require(name.parts[0] == "TimeTrace-source", "Unexpected source archive root")
            require(not (member.mode & 0o7000), "Unexpected special permission bits")
            if member.isdir():
                require(member.size == 0 and name not in directories and len(directories) < 64,
                        "Invalid source directory inventory")
                directories.add(name)
                continue
            require(member.mode in (0o644, 0o664, 0o755, 0o775), "Unexpected source file mode")
            require(member.type == tarfile.REGTYPE and len(name.parts) > 1, "Unexpected nonregular source entry")
            total += member.size
            require(0 <= member.size and total <= MAX_BYTES and len(files) < 45,
                    "Source archive size/inventory exceeded")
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
        require(not any(raw[tar.offset:]), "Unexpected trailing source data")
    require(len(files) == 45, "Unexpected source inventory")
    parents = {parent for path in files
               for parent in (PurePosixPath("TimeTrace-source") / path).parents}
    require(directories <= parents, "Unrelated source directory")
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
        require(size >= 8 and size % 8 == 0 and cursor + size <= 32 + cmd_bytes,
                "Invalid Mach-O load command size")
        if cmd == 0x32:  # LC_BUILD_VERSION
            require(size >= 24, "Invalid build version command")
            platform, minos, sdk, tools = struct.unpack_from("<4I", data, cursor + 8)
            require(size == 24 + 8 * tools and sdk >= minos, "Invalid SDK or tool table")
            builds.append((platform, minos, sdk))
        elif cmd == 0x1D:  # LC_CODE_SIGNATURE
            require(size >= 16, "Invalid signature command")
            signed = True
        elif cmd in (0x24, 0x25, 0x2F, 0x30, 0x21):
            raise ValueError("Conflicting legacy platform or encryption command")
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
    # This exact iPhone target has no embedded frameworks, extensions,
    # localizations or arbitrary resources. Review new outputs explicitly.
    require(path in {"Info.plist", "TimeTrace", "Assets.car", "PrivacyInfo.xcprivacy", "PkgInfo",
                     "AppIcon60x60@2x.png", "AppIcon60x60@3x.png"},
            "Unexpected app member")

# Only metadata emitted for this target is eligible. New SDK output must
# be reviewed on the runner, never accepted merely because a key is familiar.
INFO_KEYS = set(EXPECTED_PLIST) | {
    "BuildMachineOSBuild", "CFBundleDevelopmentRegion", "CFBundleDisplayName",
    "CFBundleIcons", "CFBundleIcons~ipad", "CFBundleInfoDictionaryVersion",
    "CFBundleName", "CFBundleSignature", "DTCompiler", "DTPlatformBuild",
    "DTPlatformVersion", "DTSDKBuild", "DTSDKName", "DTXcode", "DTXcodeBuild",
    "LSRequiresIPhoneOS", "UIApplicationSceneManifest", "UIApplicationSupportsIndirectInputEvents",
    "UILaunchScreen", "UIRequiredDeviceCapabilities", "UISupportedInterfaceOrientations",
    "UISupportedInterfaceOrientations~iphone", "UISupportedInterfaceOrientations~ipad"
}


def exact(left, right):
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def check_bytes(data):
    # Targeted leakage checks. An opaque binary can never be cleared for
    # publication by these checks alone. Bind to a separately verified digest.
    require(not re.search(rb"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----|github_pat_[A-Za-z0-9_]{30,}"
                          rb"|gh[pousr]_[a-zA-Z0-9]{30,}|AKIA[0-9A-Z]{16}|/(?:home|Users)/[^/ ]+/"
                          rb"|(?:\"message\"\s*:.*\"createdAt\"|\"createdAt\"\s*:.*\"message\")",
                          data), "Potential private material in package")


def verify_zip_layout(raw, archive):
    """Reject unlisted data and discrepancies between local and central records.

    The packer emits a small, single-disk, non-ZIP64 archive with no data
    descriptors, extra fields, comments or padding. Check its complete layout
    before trusting zipfile's central-directory inventory.
    """
    end = len(raw) - 22
    _, disk, cd_disk, disk_count, count, cd_size, cd_start, comment = struct.unpack_from(
        "<4s4H2IH", raw, end)
    require(disk == cd_disk == comment == 0 and disk_count == count == len(archive.infolist())
            and cd_start == archive.start_dir and cd_start + cd_size == end,
            "Unexpected ZIP end directory")
    local = 0
    central = cd_start
    for entry in archive.infolist():
        require(entry.header_offset == local and local + 30 <= cd_start
                and raw[local:local+4] == b"PK\x03\x04",
                "Unexpected ZIP local record layout")
        require(central + 46 <= end and raw[central:central+4] == b"PK\x01\x02",
                "Unexpected ZIP central record layout")
        version, flags, method, mtime, mdate, crc, compressed, size, names, extras = struct.unpack_from(
            "<5H3I2H", raw, local+4)
        cversion, cflags, cmethod, ctime, cdate, ccrc, ccompressed, csize, cnames, cextra, ccomment = struct.unpack_from(
            "<5H3I3H", raw, central+6)
        require((version, flags, method, mtime, mdate, crc, compressed, size, names, extras)
                == (cversion, cflags, cmethod, ctime, cdate, ccrc, ccompressed, csize, cnames, cextra)
                and flags == extras == ccomment == 0 and version < 45
                and crc == entry.CRC and compressed == entry.compress_size and size == entry.file_size
                and method == entry.compress_type
                and struct.unpack_from("<H", raw, central+34)[0] == 0
                and struct.unpack_from("<I", raw, central+42)[0] == local,
                "Mismatched or unsupported ZIP record metadata")
        local_name = raw[local+30:local+30+names]
        central_name = raw[central+46:central+46+cnames]
        require(local_name == central_name == entry.filename.encode("ascii"),
                "Mismatched ZIP entry name")
        data_start = local + 30 + names
        local = data_start + compressed
        central += 46 + cnames
        require(local <= cd_start and central <= end, "Truncated ZIP entry")
        if method == zipfile.ZIP_STORED:
            require(compressed == size, "Stored ZIP entry size mismatch")
        else:
            require(method == zipfile.ZIP_DEFLATED, "Unsupported ZIP compression")
            # zipfile may ignore bytes following the end of the deflate stream.
            # Verify the entire compressed payload without unbounded expansion.
            try:
                inflater = zlib.decompressobj(-15)
                decoded = inflater.decompress(raw[data_start:local], size + 1)
                require(len(decoded) == size and inflater.eof and not inflater.unused_data
                        and not inflater.unconsumed_tail, "Unexpected deflate payload")
            except zlib.error as exc:
                raise ValueError("Invalid deflate payload") from exc
    require(local == cd_start and central == end, "Unlisted ZIP bytes")


def inspect_ipa(path, source):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size < MAX_BYTES, "IPA size limit exceeded")
    raw = path.read_bytes()
    require(raw.startswith(b"PK\x03\x04") and raw[-22:-18] == b"PK\x05\x06"
            and raw[-2:] == b"\0\0", "Unexpected ZIP preamble or trailer")
    with zipfile.ZipFile(path) as z:
        require(not z.comment, "Unapproved ZIP metadata")
        require(len(z.infolist()) < 100 and len(z.namelist()) == len(set(z.namelist())),
                "Unexpected or duplicate IPA inventory")
        require(sum(i.file_size for i in z.infolist()) < 4 * MAX_BYTES, "IPA expanded size limit exceeded")
        verify_zip_layout(raw, z)
        for entry in z.infolist():
            safe_name(entry.filename)
            require(entry.orig_filename == entry.filename, "Noncanonical IPA name")
            require(entry.filename.startswith(APP_ROOT), "Unexpected IPA root")
            reject_private_app_member(entry.filename[len(APP_ROOT):])
            mode = entry.external_attr >> 16
            require(not entry.extra and not entry.comment and entry.flag_bits == 0
                    and entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    "Invalid IPA entry metadata")
            require(stat.S_ISREG(mode) and not (mode & 0o7002), "Invalid IPA file mode")
            require(not (mode & 0o111) or entry.filename == APP_ROOT + "TimeTrace",
                    "Unexpected executable resource")
        require(APP_ROOT + "Assets.car" in z.namelist(), "Missing compiled assets")
        required = {"Info.plist", "PrivacyInfo.xcprivacy", "TimeTrace"}
        require({APP_ROOT + name for name in required} <= set(z.namelist()), "Missing required member")
        require(z.testzip() is None, "IPA CRC failure")
        for item in z.infolist():
            content = z.read(item)
            check_bytes(content)
            if item.filename.endswith("Assets.car"):
                require(content.startswith(b"BOMStore"), "Unrecognized compiled assets")
            if item.filename.endswith("PkgInfo"):
                require(content == b"APPL????", "Unexpected PkgInfo")
            if item.filename.endswith(".png"):
                require(content.startswith(b"\x89PNG\r\n\x1a\n") and
                        content.endswith(b"IEND\xaeB\x60\x82"), "Unexpected icon payload")
        info = plistlib.loads(z.read(APP_ROOT + "Info.plist"))
        require(isinstance(info, dict) and set(info) <= INFO_KEYS
                and all(exact(info.get(k), v) for k, v in EXPECTED_PLIST.items())
                and info.get("CFBundleDisplayName", "TimeTrace") == "TimeTrace"
                and info.get("CFBundleName", "TimeTrace") == "TimeTrace",
                "Bundle metadata does not match qualified app")
        require(exact(plistlib.loads(z.read(APP_ROOT + "PrivacyInfo.xcprivacy")),
                      plistlib.loads(source["TimeTrace/PrivacyInfo.xcprivacy"])), "Privacy manifest mismatch")
        entry = z.getinfo(APP_ROOT + "TimeTrace")
        require(bool((entry.external_attr >> 16) & 0o100), "Device executable mode missing")
        metadata = macho_metadata(z.read(entry))
        metadata.update({"bundle_identifier": info["CFBundleIdentifier"],
                         "version": info["CFBundleShortVersionString"],
                         "build": info["CFBundleVersion"],
                         "privacy_manifest_matches_source": True})
        return metadata

def testing_notice():
    return (
        "# TimeTrace v0.1 (build 3) — unsigned development build\n\n"
        "For isolated fictional-data physical acceptance testing only. Not an installable "
        "signed app, release or claim of sensitive-data readiness. Use owner-controlled "
        "signing with a disposable test installation; never overwrite real data.\n\n"
        "Source: https://github.com/SmithSoftwareDev/TimeTrace_iOS/commit/" + COMMIT + "\n"
        "Exact corresponding source archive and AGPL-3.0-only license included. "
        "Reproduce on macOS/Xcode by checking out that exact Git commit and using "
        "build-device.sh with the checkout and a fresh output directory. "
        "Use device_package.py verify DIRECTORY to check hashes, archive structure, "
        "binary metadata and corresponding source tree.\n").encode("utf-8")


def verify(directory):
    trusted = Path(__file__).resolve()
    require(not directory.is_symlink() and directory.resolve() != trusted.parent,
            "Use a separate trusted verifier for the package")
    require({p.name for p in directory.iterdir()} == CONTENT_NAMES | {CHECKSUM},
            "Unexpected package inventory")
    require(all(p.is_file() and not p.is_symlink() and p.stat().st_nlink == 1
                and not p.stat().st_mode & 0o7002 for p in directory.iterdir()),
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
    require((directory / "README-TESTING.md").read_bytes() == testing_notice(),
            "Unexpected testing notice")
    for name in ["build-device.sh", "device_package.py"]:
        require((directory / name).read_bytes() == (trusted.parent / name).read_bytes(),
                "Untrusted harness copy")
    source = source_tree(directory / SOURCE_ARCHIVE)
    require((directory / "LICENSE").read_bytes() == source["LICENSE"], "License mismatch")
    meta = json.loads((directory / "BUILD_INFO.json").read_text())
    require(set(meta) == {"commit", "tree", "configuration", "source_inventory", "xcode",
                         "iphoneos_sdk", "device_binary", "ipa_sha256", "corresponding_source_sha256"}
            and (directory / "BUILD_INFO.json").read_bytes() ==
            (json.dumps(meta, indent=2, sort_keys=True, allow_nan=False)+"\n").encode(),
            "Unexpected build record shape")
    require(meta["commit"] == COMMIT and meta["tree"] == TREE and
            meta["configuration"] == "Release" and type(meta["source_inventory"]) is int
            and meta["source_inventory"] == 45,
            "Build metadata identity mismatch")
    require_current_toolchain(meta["xcode"], meta["iphoneos_sdk"])
    actual = inspect_ipa(directory / IPA, source)
    declared = tuple(map(int, meta["iphoneos_sdk"].split(".")))
    require(declared + (0,) * (3 - len(declared)) == tuple(map(int, actual["sdk"].split("."))),
            "Mach-O and selected SDK disagree")
    require(exact(actual, meta["device_binary"]) and
            meta["ipa_sha256"] == expected[IPA] and
            meta["corresponding_source_sha256"] == expected[SOURCE_ARCHIVE],
            "Binary metadata mismatch")
    print("TIMETRACE_DEVICE_EVIDENCE " + json.dumps({
        "commit": COMMIT, "tree": TREE, "configuration": "Release",
        "xcode": meta["xcode"], "iphoneos_sdk": meta["iphoneos_sdk"],
        "device_binary": actual, "ipa_sha256": expected[IPA],
        "corresponding_source_sha256": expected[SOURCE_ARCHIVE],
        "source_inventory": 45, "package_bytes": sum(p.stat().st_size for p in directory.iterdir()),
        "checksum_inventory": expected, "physical_acceptance": "not performed"
    }, sort_keys=True, separators=(",", ":")))

def pack(source, app, directory, xcode, sdk, shell):
    require(not directory.is_symlink() and not any(directory.iterdir()), "Package directory not empty")
    require(app.name == "TimeTrace.app" and app.is_dir() and not app.is_symlink(), "Missing built app")
    require_current_toolchain(xcode, sdk)
    actual_commit = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    actual_tree = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD^{tree}"], text=True).strip()
    clean = subprocess.check_output(["git", "-C", str(source), "status", "--porcelain", "--untracked-files=all", "--ignored"])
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
        require(not p.is_dir() and p.stat().st_nlink == 1, "Unexpected directory or hard link")
        require(p.is_file(), "Unexpected app nonregular file")
        files.append((p, APP_ROOT + relative))
    require(0 < len(files) < 100 and sum(p.stat().st_size for p, _ in files) < MAX_BYTES,
            "App inventory/size exceeds cap")
    with zipfile.ZipFile(directory / IPA, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p, name in files:
            z.write(p, name)
    actual = inspect_ipa(directory / IPA, public_source)
    meta = {"commit": COMMIT, "tree": TREE, "configuration": "Release",
            "xcode": xcode, "iphoneos_sdk": sdk, "source_inventory": 45,
            "device_binary": actual, "ipa_sha256": digest_file(directory / IPA),
            "corresponding_source_sha256": digest_file(directory / SOURCE_ARCHIVE)}
    (directory / "BUILD_INFO.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    (directory / "LICENSE").write_bytes(public_source["LICENSE"])
    shutil.copy2(shell, directory / "build-device.sh")
    shutil.copy2(Path(__file__), directory / "device_package.py")
    (directory / "README-TESTING.md").write_bytes(testing_notice())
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
    preflight = sub.add_parser("preflight")
    preflight.add_argument("xcode")
    preflight.add_argument("sdk")
    v = sub.add_parser("verify")
    v.add_argument("directory", type=Path)
    a = ap.parse_args()
    try:
        if a.command == "pack":
            pack(a.source, a.app, a.directory, a.xcode, a.sdk, a.shell)
        elif a.command == "preflight":
            require_current_toolchain(a.xcode, a.sdk)
        else:
            verify(a.directory)
    except ValueError:
        raise SystemExit("Device package verification failed. Inspect private diagnostics.")
    except Exception:
        raise SystemExit("Device package operation failed; inspect controlled local diagnostics.")
if __name__ == "__main__":
    main()
