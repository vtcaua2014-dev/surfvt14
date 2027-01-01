#!/usr/bin/env python3
"""Patch the in-game tap-to-play localization to Press space to play in Unity WebGL builds."""
import hashlib
import io
import json
import os
import re
import struct
import urllib.request
from pathlib import Path

REPO = os.environ.get("GITHUB_REPOSITORY", "vtcaua2014-dev/surfvt14")
SHA = os.environ.get("GITHUB_SHA", "HEAD")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
OUT = Path("patched-output")
OUT.mkdir(exist_ok=True)

TARGETS = [
    "public/maps/bangkok/build/bangkok/bangkok.alt.data.unityweb",
    "public/maps/venice-normal/build/venice/venice.alt.data.unityweb",
]
# The Bangkok framework only mentions the old brand in a code comment (not
# visible on screen), so it is intentionally not byte-patched.
RAW_TARGETS = []
MAGIC = b"UnityWebData1.0\x00"
KEY_PATTERN = re.compile(r'("FRONT_UI_TAP_TO_PLAY"\s*:\s*")(SurfVT14|Player14)(")')

def tap_value(asset_name):
    name = (asset_name or "").lower()
    if "pt" in name:
        return "Toque para jogar"
    if "es" in name:
        return "Pulsa Espacio para jugar"
    return "Press space to play"

def request_bytes(url):
    headers = {"User-Agent": "Player14-localization-patcher"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=240) as response:
        return response.read()

def parse_webdata(raw, label):
    if not raw.startswith(MAGIC):
        raise ValueError(f"{label}: not a UnityWebData1.0 container")
    if len(raw) < 20:
        raise ValueError(f"{label}: container header is truncated")
    header_size = struct.unpack_from("<I", raw, 16)[0]
    if header_size < 20 or header_size > len(raw):
        raise ValueError(f"{label}: invalid header size {header_size}")
    position = 20
    entries = []
    while position + 12 <= header_size:
        offset, size, name_length = struct.unpack_from("<III", raw, position)
        position += 12
        if not name_length or name_length > 4096 or position + name_length > header_size:
            break
        name_bytes = raw[position:position + name_length]
        name = name_bytes.decode("utf-8")
        position += name_length
        if offset > len(raw) or size > len(raw) - offset:
            raise ValueError(f"{label}: entry {name} extends past container")
        entries.append((name, name_bytes, raw[offset:offset + size]))
    if not entries:
        raise ValueError(f"{label}: no entries found")
    return entries

def build_webdata(entries):
    header_size = 20 + sum(12 + len(name_bytes) for _, name_bytes, _ in entries)
    offset = header_size
    header = bytearray(MAGIC + struct.pack("<I", header_size))
    body = []
    for name, name_bytes, payload in entries:
        header.extend(struct.pack("<III", offset, len(payload), len(name_bytes)))
        header.extend(name_bytes)
        body.append(payload)
        offset += len(payload)
    return bytes(header) + b"".join(body)

def patch_bundle(bundle, label):
    import UnityPy

    env = UnityPy.load(io.BytesIO(bundle))
    replacements = []
    for obj in env.objects:
        if getattr(getattr(obj, "type", None), "name", "") != "TextAsset":
            continue
        data = obj.read()
        if getattr(data, "m_Name", "") != "en-US_locale":
            continue
        script = getattr(data, "m_Script", None)
        if not isinstance(script, str):
            continue
        new_value = tap_value(getattr(data, "m_Name", ""))
        updated, count = KEY_PATTERN.subn(r"\1" + new_value + r"\3", script)
        if count:
            data.m_Script = updated
            data.save()
            replacements.append({
                "path_id": int(getattr(obj, "path_id", 0)),
                "asset": data.m_Name,
                "key": "FRONT_UI_TAP_TO_PLAY",
                "old": "SurfVT14/Player14",
                "new": new_value,
                "replacement_count": count,
            })
    if not replacements:
        return bundle, []
    saved = env.file.save(packer="original")
    if not saved or not saved.startswith(b"UnityFS"):
        raise ValueError(f"{label}: UnityPy output is not a UnityFS bundle")
    # Re-open the serialized bundle and verify the exact localization key.
    check = UnityPy.load(io.BytesIO(saved))
    verified = 0
    for obj in check.objects:
        if getattr(getattr(obj, "type", None), "name", "") != "TextAsset":
            continue
        data = obj.read()
        if getattr(data, "m_Name", "") == "en-US_locale":
            script = getattr(data, "m_Script", "")
            if isinstance(script, str) and KEY_PATTERN.search(script) is None and re.search(
                r'"FRONT_UI_TAP_TO_PLAY"\s*:\s*"(Press space to play|Toque para jogar|Pulsa Espacio para jugar)"', script
            ):
                verified += 1
    if verified < len(replacements):
        raise ValueError(f"{label}: post-save verification failed ({verified}/{len(replacements)})")
    return saved, replacements

def main():
    report = {"repository": REPO, "commit": SHA, "patched": [], "raw_patched": [], "skipped": [], "errors": []}
    for path in TARGETS:
        try:
            raw = request_bytes(f"https://raw.githubusercontent.com/{REPO}/{SHA}/{path}")
            entries = parse_webdata(raw, path)
            found = False
            new_entries = []
            item = {"file": path, "input_bytes": len(raw), "output_bytes": None,
                    "input_sha256": hashlib.sha256(raw).hexdigest(), "replacements": []}
            for name, name_bytes, payload in entries:
                if name == "data.unity3d":
                    found = True
                    updated, matches = patch_bundle(payload, path)
                    item["replacements"].extend(matches)
                    new_entries.append((name, name_bytes, updated))
                else:
                    new_entries.append((name, name_bytes, payload))
            if not found:
                raise ValueError("data.unity3d entry not found")
            if not item["replacements"]:
                report["skipped"].append({"file": path, "reason": "no matching localization string"})
                continue
            output = build_webdata(new_entries)
            # Verify the new outer header and ensure all entry ranges remain valid.
            verified_entries = parse_webdata(output, path + " [patched]")
            if len(verified_entries) != len(entries):
                raise ValueError("outer UnityWebData entry count changed")
            target = OUT / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(output)
            item["output_bytes"] = len(output)
            item["output_sha256"] = hashlib.sha256(output).hexdigest()
            item["verified_outer_entries"] = len(verified_entries)
            report["patched"].append(item)
            print("PATCHED=" + json.dumps(item, ensure_ascii=False), flush=True)
        except Exception as exc:
            report["errors"].append({"file": path, "error": str(exc)})
            print("PATCH_ERROR=" + path + " :: " + str(exc), flush=True)
    for path in RAW_TARGETS:
        try:
            raw = request_bytes(f"https://raw.githubusercontent.com/{REPO}/{SHA}/{path}")
            count = raw.count(b"SurfVT14")
            if not count:
                report["skipped"].append({"file": path, "reason": "no raw SurfVT14 bytes"})
                continue
            updated = raw.replace(b"SurfVT14", b"Player14")
            if len(updated) != len(raw) or b"SurfVT14" in updated:
                raise ValueError("raw replacement changed the file size or left old branding")
            target = OUT / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(updated)
            item = {
                "file": path,
                "replacement_count": count,
                "input_bytes": len(raw),
                "output_bytes": len(updated),
                "input_sha256": hashlib.sha256(raw).hexdigest(),
                "output_sha256": hashlib.sha256(updated).hexdigest(),
                "verified": True,
            }
            report["raw_patched"].append(item)
            print("RAW_PATCHED=" + json.dumps(item, ensure_ascii=False), flush=True)
        except Exception as exc:
            report["errors"].append({"file": path, "error": str(exc)})
            print("RAW_PATCH_ERROR=" + path + " :: " + str(exc), flush=True)
    (OUT / "patch-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PATCH_SUMMARY=" + json.dumps({
        "patched_files": len(report["patched"]),
        "raw_patched_files": len(report["raw_patched"]),
        "skipped_files": len(report["skipped"]),
        "errors": len(report["errors"]),
        "replacement_count": sum(x["replacement_count"] for item in report["patched"] for x in item["replacements"]) + sum(x["replacement_count"] for x in report["raw_patched"])
    }, ensure_ascii=False), flush=True)
    if report["errors"]:
        raise SystemExit(1)

if __name__ == "__main__":
    main()
