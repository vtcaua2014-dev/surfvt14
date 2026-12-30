#!/usr/bin/env python3
"""Audit every tracked SurfVT14 map build for the old brand in source and Unity assets."""
import gc, io, json, os, re, shutil, struct, subprocess, tempfile, urllib.request
from pathlib import Path

REPO = os.environ.get("GITHUB_REPOSITORY", "vtcaua2014-dev/surfvt14")
SHA = os.environ.get("GITHUB_SHA", "HEAD")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
ROOT = Path.cwd()
OUT = ROOT / "audit-output"
OUT.mkdir(exist_ok=True)
HIT = re.compile(r"surf[\s._-]*vt[\s._-]*14", re.I)
TEXT_EXT = {".html",".htm",".js",".mjs",".cjs",".css",".json",".md",".txt",".xml",".yaml",".yml",".ts",".tsx",".jsx",".vue",".svg"}
IMG_EXT = {".png",".jpg",".jpeg",".webp",".bmp",".tga"}
BINARY_EXT = {".bin", ".data", ".wasm", ".resource", ".dat"}
BRAND_BYTES = [b"SurfVT14", b"surfvt14", b"SURFVT14", b"Surf VT14", b"SURF VT14"]

report = {
    "primary_repository": REPO, "primary_commit": SHA, "repositories": [],
    "files_seen": 0, "duplicate_assets": [],
    "source_hits": [], "binary_hits": [], "unity_asset_hits": [],
    "ocr_hits": [], "builds": [], "errors": [], "file_inventory": []
}
tmp = Path(tempfile.mkdtemp(prefix="surfvt-audit-"))
cache = {}

def request_bytes(url, api=False):
    headers = {"User-Agent": "Player14-brand-audit"}
    if TOKEN: headers["Authorization"] = "Bearer " + TOKEN
    if api:
        headers["Accept"] = "application/vnd.github+json"
        if TOKEN: headers["Authorization"] = "Bearer " + TOKEN
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=180) as r:
        return r.read()

def download(path, sha):
    if sha in cache and cache[sha].exists():
        return cache[sha]
    url = f"https://raw.githubusercontent.com/{REPO}/{SHA}/{path}"
    target = tmp / (sha + ".blob")
    if not target.exists():
        data = request_bytes(url)
        target.write_bytes(data)
    cache[sha] = target
    return target

def strings_from_bytes(data):
    out = []
    try:
        s = data.decode("utf-8", "ignore")
        for m in HIT.finditer(s):
            out.append(("utf8", m.group(0), s[max(0,m.start()-100):m.end()+100].replace("\x00"," ")))
    except Exception: pass
    try:
        s = data.decode("utf-16le", "ignore")
        for m in HIT.finditer(s):
            out.append(("utf16le", m.group(0), s[max(0,m.start()-100):m.end()+100].replace("\x00"," ")))
    except Exception: pass
    return out

def walk_strings(value, where="$", depth=0):
    if depth > 30: return
    if isinstance(value, str):
        for m in HIT.finditer(value):
            yield {"field": where, "match": m.group(0), "context": value[max(0,m.start()-100):m.end()+100]}
    elif isinstance(value, (bytes, bytearray, memoryview)) and len(value) <= 33554432:
        raw = bytes(value)
        for encoding in ("utf-8", "utf-16le"):
            decoded = raw.decode(encoding, "ignore")
            for m in HIT.finditer(decoded):
                yield {"field": where + " [" + encoding + "]", "match": m.group(0), "context": decoded[max(0,m.start()-100):m.end()+100]}
    elif isinstance(value, dict):
        for k,v in value.items():
            yield from walk_strings(v, f"{where}.{k}", depth+1)
    elif isinstance(value, (list, tuple)):
        for i,v in enumerate(value):
            yield from walk_strings(v, f"{where}[{i}]", depth+1)
    elif hasattr(value, "__dict__"):
        try: yield from walk_strings(vars(value), where, depth+1)
        except Exception: pass

def ocr_image(image, label):
    if not shutil.which("tesseract"): return
    try:
        p = subprocess.run(["tesseract", str(image), "stdout", "--psm", "11"],
                           capture_output=True, text=True, timeout=12)
        txt = p.stdout.strip()
        normalized = re.sub(r"[^a-z0-9]", "", txt.lower())
        if "surfvt14" in normalized or re.search(r"surf.{0,3}vt.{0,3}14", txt, re.I):
            report["ocr_hits"].append({"file": label, "text": txt[:1000]})
            target = OUT / "ocr-candidates"
            target.mkdir(exist_ok=True)
            shutil.copy2(image, target / (re.sub(r"[^a-zA-Z0-9_.-]","_",label)[-160:] + ".png"))
    except subprocess.TimeoutExpired:
        report["errors"].append({"file":label,"stage":"ocr","error":"timeout"})
    except Exception as e:
        report["errors"].append({"file":label,"stage":"ocr","error":str(e)[:300]})

def inspect_unity_bundle(payload, map_path):
    try:
        import UnityPy
        env = UnityPy.load(payload)
    except Exception as e:
        report["errors"].append({"file":map_path,"stage":"UnityPy.load","error":str(e)[:700]})
        return
    item = {"file": map_path, "objects": 0, "textures": 0, "text_assets": 0, "mono_behaviours": 0}
    tex_count = 0
    for obj in env.objects:
        item["objects"] += 1
        typ = getattr(getattr(obj, "type", None), "name", str(getattr(obj,"type","unknown")))
        try:
            data = obj.read()
        except Exception:
            data = None
        name = ""
        if data is not None:
            name = str(getattr(data, "m_Name", "") or getattr(data, "name", "") or "")
        try:
            tree = obj.read_typetree()
        except Exception:
            tree = None
        candidates = []
        if tree is not None: candidates.append(("typetree", tree))
        if data is not None: candidates.append(("object", data))
        for source, candidate in candidates:
            for hit in walk_strings(candidate):
                report["unity_asset_hits"].append({
                    "file": map_path, "path_id": int(getattr(obj,"path_id",0)),
                    "type": typ, "object_name": name, "source": source, **hit
                })
        if typ == "TextAsset":
            item["text_assets"] += 1
        if typ == "MonoBehaviour":
            item["mono_behaviours"] += 1
        if typ == "Texture2D" and data is not None:
            item["textures"] += 1
            tex_count += 1
            if tex_count <= 2500:
                try:
                    image = getattr(data, "image", None)
                    if image is not None and image.width >= 64 and image.height >= 20 and image.width <= 4096 and image.height <= 4096 and image.width * image.height <= 12000000:
                        image_file = tmp / f"tex-{abs(hash((map_path, int(getattr(obj,'path_id',0)))))}.png"
                        image.save(image_file)
                        ocr_image(image_file, f"{map_path} :: {name or obj.path_id}")
                        image_file.unlink(missing_ok=True)
                except Exception as e:
                    report["errors"].append({"file":map_path,"stage":"texture","error":str(e)[:250]})
    report["builds"].append(item)
    del env
    gc.collect()

def inspect_webdata(data, path):
    if not data.startswith(b"UnityWebData1.0\x00"):
        # Some WebGL artifacts are raw wasm, asm.js, Brotli, or UnityFS.
        hits = strings_from_bytes(data)
        if hits:
            report["binary_hits"].append({"file":path,"hits":[{"encoding":a,"match":b,"context":c} for a,b,c in hits[:80]]})
        if data.startswith(b"UnityFS") or b"UnityFS" in data[:128]:
            inspect_unity_bundle(data, path)
        else:
            try:
                import brotli
                decoded = brotli.decompress(data)
                hits = strings_from_bytes(decoded)
                if hits:
                    report["binary_hits"].append({"file":path+" [brotli]","hits":[{"encoding":a,"match":b,"context":c} for a,b,c in hits[:80]]})
                if decoded.startswith(b"UnityFS"): inspect_unity_bundle(decoded,path+" [brotli]")
                if decoded.startswith(b"UnityWebData1.0\x00"): inspect_webdata(decoded,path+" [brotli]")
            except Exception: pass
        return
    if len(data) < 20:
        report["errors"].append({"file":path,"stage":"UnityWebData","error":"header too short"})
        return
    header_size = struct.unpack_from("<I", data, 16)[0]
    if header_size < 20 or header_size > len(data):
        report["errors"].append({"file":path,"stage":"UnityWebData","error":f"invalid header size {header_size}"})
        return
    pos, entries = 20, []
    while pos + 12 <= header_size:
        offset, size, name_len = struct.unpack_from("<III", data, pos)
        pos += 12
        if name_len == 0 or name_len > 4096 or pos + name_len > header_size: break
        name = data[pos:pos+name_len].decode("utf-8","replace")
        pos += name_len
        if offset > len(data) or size > len(data)-offset:
            report["errors"].append({"file":path,"stage":"UnityWebData entry","error":f"out of range: {name}"})
            continue
        entries.append((name,data[offset:offset+size]))
    build = {"file":path,"container":"UnityWebData1.0","entries":[{"path":n,"size":len(b)} for n,b in entries]}
    report["file_inventory"].append(build)
    for name, payload in entries:
        hits = strings_from_bytes(payload)
        if hits:
            report["binary_hits"].append({"file":path+" :: "+name,"hits":[{"encoding":a,"match":b,"context":c} for a,b,c in hits[:80]]})
        if name.endswith(".dat") or name.endswith(".resource"):
            # Metadata/resource binaries are searched as both ASCII and UTF-16 above.
            pass
        if name.endswith("data.unity3d") or payload.startswith(b"UnityFS"):
            inspect_unity_bundle(payload, path+" :: "+name)

def main():
    global REPO, SHA
    primary_repo, primary_sha = REPO, SHA
    additional = [x.strip() for x in os.environ.get("AUDIT_ADDITIONAL_REPOS", "vtcaua2014-dev/surfvt").split(",") if x.strip()]
    targets = list(dict.fromkeys([primary_repo] + additional))
    seen_binary_blobs = set()
    seen_image_blobs = set()

    for target_repo in targets:
        REPO = target_repo
        if target_repo == primary_repo:
            SHA = primary_sha
        else:
            repo_info_url = f"https://api.github.com/repos/{REPO}"
            default_branch = json.loads(request_bytes(repo_info_url, True).decode("utf-8"))["default_branch"]
            commit_url = f"https://api.github.com/repos/{REPO}/commits/{default_branch}"
            SHA = json.loads(request_bytes(commit_url, True).decode("utf-8"))["sha"]

        api = f"https://api.github.com/repos/{REPO}/git/trees/{SHA}?recursive=1"
        tree = json.loads(request_bytes(api, True).decode("utf-8"))["tree"]
        blobs = [x for x in tree if x.get("type")=="blob"]
        report["repositories"].append({"repository": REPO, "commit": SHA, "files": len(blobs)})
        report["files_seen"] += len(blobs)
        print(f"SCANNING_REPOSITORY={REPO} COMMIT={SHA} FILES={len(blobs)}", flush=True)

        for f in blobs:
            path, size, blobsha = f["path"], f.get("size",0), f["sha"]
            label = f"{REPO}:{path}"
            ext = Path(path).suffix.lower()

            if ext in TEXT_EXT:
                try:
                    raw = download(path, blobsha).read_bytes()
                    source_text = raw.decode("utf-8","replace")
                    for line_no, line in enumerate(source_text.splitlines(),1):
                        match = HIT.search(line)
                        if match:
                            report["source_hits"].append({
                                "file":label,"line":line_no,"match":match.group(0),
                                "text":line[:1200]
                            })
                except Exception as e:
                    report["errors"].append({"file":label,"stage":"source download/scan","error":str(e)[:500]})

            if ext == ".unityweb" or ext in BINARY_EXT:
                if blobsha in seen_binary_blobs:
                    report["duplicate_assets"].append({"file":label,"sha":blobsha,"kind":"binary"})
                else:
                    seen_binary_blobs.add(blobsha)
                    try:
                        raw = download(path, blobsha).read_bytes()
                        inspect_webdata(raw,label)
                    except Exception as e:
                        report["errors"].append({"file":label,"stage":"binary download/decode","error":str(e)[:600]})

            if ext in IMG_EXT:
                if blobsha in seen_image_blobs:
                    report["duplicate_assets"].append({"file":label,"sha":blobsha,"kind":"image"})
                else:
                    seen_image_blobs.add(blobsha)
                    try:
                        image_path = download(path, blobsha)
                        ocr_image(image_path,label)
                    except Exception as e:
                        report["errors"].append({"file":label,"stage":"image download/ocr","error":str(e)[:500]})

    report["summary"] = {
        "repositories_scanned":len(report["repositories"]),
        "files_seen":report["files_seen"],
        "source_hits":len(report["source_hits"]),
        "binary_files_with_hits":len(report["binary_hits"]),
        "unity_serialized_hits":len(report["unity_asset_hits"]),
        "ocr_hits":len(report["ocr_hits"]),
        "unity_containers":len(report["file_inventory"]),
        "unityfs_builds_parsed":len(report["builds"]),
        "duplicate_assets_skipped":len(report["duplicate_assets"]),
        "errors":len(report["errors"])
    }
    out = OUT / "branding-audit.json"
    out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    summary = OUT / "summary.txt"
    summary.write_text(
        json.dumps(report["summary"],ensure_ascii=False,indent=2)+"\n\n"+
        "REPOSITORIES\n"+json.dumps(report["repositories"],ensure_ascii=False,indent=2)+"\n\n"+
        "SOURCE HITS\n"+json.dumps(report["source_hits"],ensure_ascii=False,indent=2)+"\n\n"+
        "UNITY ASSET HITS\n"+json.dumps(report["unity_asset_hits"],ensure_ascii=False,indent=2)+"\n\n"+
        "OCR HITS\n"+json.dumps(report["ocr_hits"],ensure_ascii=False,indent=2)+"\n\n"+
        "ERRORS\n"+json.dumps(report["errors"],ensure_ascii=False,indent=2),
        encoding="utf-8")
    print("BRANDING_AUDIT_SUMMARY="+json.dumps(report["summary"],ensure_ascii=False), flush=True)
    print("SOURCE_HITS="+json.dumps(report["source_hits"],ensure_ascii=False), flush=True)
    print("UNITY_ASSET_HITS="+json.dumps(report["unity_asset_hits"],ensure_ascii=False), flush=True)
    print("OCR_HITS="+json.dumps(report["ocr_hits"],ensure_ascii=False), flush=True)
    print("ERRORS="+json.dumps(report["errors"],ensure_ascii=False), flush=True)
    print("REPORT="+str(out), flush=True)

if __name__ == "__main__":
    main()
