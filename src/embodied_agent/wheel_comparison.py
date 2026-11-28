"""Compare wheel payloads without extraction or executing package code."""

import argparse
import hashlib
import json
import stat
import sys
import zipfile
from pathlib import Path, PurePosixPath


def payload(path):
    path = Path(path)
    if path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("wheel exceeds archive size limit")
    result, total = {}, 0
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > 4096:
            raise ValueError("invalid entry count")
        seen = set()
        for entry in entries:
            name = entry.filename
            parts = PurePosixPath(name).parts
            if (
                not name
                or name in seen
                or "\\" in name
                or name.startswith("/")
                or ".." in parts
                or any(p in ("", ".") for p in name.rstrip("/").split("/"))
            ):
                raise ValueError("unsafe or duplicate archive path")
            seen.add(name)
            mode = entry.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise ValueError("symlink entry rejected")
            if entry.is_dir():
                continue
            total += entry.file_size
            if entry.file_size > 16 * 1024 * 1024 or total > 128 * 1024 * 1024:
                raise ValueError("uncompressed payload exceeds limit")
            result[name] = hashlib.sha256(archive.read(entry)).hexdigest()
    if not result:
        raise ValueError("empty wheel payload")
    return result


def compare(reference, rebuilt):
    before, after = payload(reference), payload(rebuilt)
    added = sorted(after.keys() - before.keys())
    removed = sorted(before.keys() - after.keys())
    changed = sorted(k for k in before.keys() & after.keys() if before[k] != after[k])
    return {
        "equivalent": not (added or removed or changed),
        "scope": "uncompressed_file_names_and_bytes_including_metadata",
        "reference_file_count": len(before),
        "rebuilt_file_count": len(after),
        "added": added,
        "removed": removed,
        "changed": changed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True)
    parser.add_argument("--rebuilt", required=True)
    args = parser.parse_args()
    try:
        result = compare(args.reference, args.rebuilt)
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as exc:
        print(json.dumps({"ok": False, "cause_type": type(exc).__name__}), file=sys.stderr)
        return 3
    print(json.dumps({"ok": True, "result": result}))
    return 0 if result["equivalent"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
