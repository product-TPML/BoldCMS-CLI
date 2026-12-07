"""qt media upload / search (doc: "Media upload via pure HTTP", "bulk upload flow")."""
import html
import mimetypes
import struct
from pathlib import Path

import requests

from ..client import CmsError

CDN = "https://images.assettype.com/"
S3_FIELDS = ["key", "Content-Type", "success_action_status", "policy",
             "AWSAccessKeyId", "signature", "acl"]   # order matters; file goes last
MAX_NAME = 500


def image_info(data, name="<data>"):
    """Return (width, height, mime) from PNG/JPEG/GIF/WEBP header bytes."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return w, h, "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = struct.unpack("<HH", data[6:10])
        return w, h, "image/gif"
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker == 0xFF:
                i += 1
                continue
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h, "image/jpeg"
            i += 2 + length
        raise CmsError(f"{name}: JPEG has no size marker")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        kind = data[12:16]
        if kind == b"VP8 ":
            w, h = struct.unpack("<HH", data[26:30])
            return w & 0x3FFF, h & 0x3FFF, "image/webp"
        if kind == b"VP8L":
            b = data[21:25]
            bits = int.from_bytes(b, "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1, "image/webp"
        if kind == b"VP8X":
            w = int.from_bytes(data[24:27], "little") + 1
            h = int.from_bytes(data[27:30], "little") + 1
            return w, h, "image/webp"
    raise CmsError(f"{name}: unsupported image type (PNG, JPEG, GIF, WEBP only)")


def caption_html(caption):
    return f'<div class="paragraphs"><p>{html.escape(caption, quote=False)}</p></div>'


def prepare(path, caption):
    p = Path(path)
    if not caption or not caption.strip():
        raise CmsError("caption is required")
    if not p.is_file():
        raise CmsError(f"{path}: no such file")
    if len(p.name) > MAX_NAME:
        raise CmsError(f"{p.name[:40]}...: file name longer than {MAX_NAME} characters")
    data = p.read_bytes()
    w, h, mime = image_info(data, p.name)
    guessed = mimetypes.guess_type(p.name)[0]
    if guessed and guessed != mime:
        raise CmsError(f"{p.name}: extension says {guessed} but content is {mime}")
    return {"path": p, "data": data, "width": w, "height": h, "mime": mime}


def media_entry(info, temp_key, caption):
    p = info["path"]
    return {
        "temp-image-key": temp_key,
        "type": "image",
        "title": caption_html(caption),
        "image-metadata": {"width": info["width"], "height": info["height"],
                           "mime-type": info["mime"], "file-size": len(info["data"]),
                           "file-name": p.name},
    }


def s3_upload(sig, info):
    missing = [k for k in S3_FIELDS + ["action"] if k not in sig]
    if missing:
        raise CmsError(f"/sign response missing {missing}")
    fields = [(k, (None, sig[k])) for k in S3_FIELDS]
    fields.append(("file", (info["path"].name, info["data"], info["mime"])))
    try:
        r = requests.post(sig["action"], files=fields, timeout=120)
    except requests.RequestException as e:
        raise CmsError(f"S3 upload of {info['path'].name} failed: {e}") from e
    if r.status_code != 201:
        raise CmsError(f"S3 upload of {info['path'].name} -> HTTP {r.status_code}: {r.text[:200]}",
                       r.status_code, r.text)


def upload(cms, args):
    # refuse on a live host BEFORE signing or sending any file to S3
    cms.check_write("POST", "/api/media-library-elements")
    infos = [prepare(f, args.caption) for f in args.files]   # validate everything first
    media = []
    for info in infos:
        sig = cms.get("/sign", params={"file-name": info["path"].name, "mime-type": info["mime"]})
        if not isinstance(sig, dict) or "key" not in sig:
            raise CmsError(f"/sign returned no key for {info['path'].name}")
        s3_upload(sig, info)
        media.append(media_entry(info, sig["key"], args.caption))
    res = cms.post("/api/media-library-elements", json={"media": media})
    if not isinstance(res, list) or len(res) != len(media):
        raise CmsError(f"/api/media-library-elements returned unexpected body: {str(res)[:200]}")
    return [{"file": i["path"].name, "media-id": r.get("media-id"), "id": r.get("id"),
             "url": CDN + r["image-s3-key"]} for i, r in zip(infos, res)]


def search(cms, args):
    d = cms.get("/api/search/media/image",
                params={"q": args.q, "operator": "or", "provider": "all"})
    out = []
    for prov in (d.get("providers") or {}).values():
        for m in prov.get("media") or []:
            img = m.get("image") or {}
            md = img.get("metadata") or {}
            out.append({"url": img.get("url"), "file-name": md.get("file-name"),
                        "width": md.get("width"), "height": md.get("height"),
                        "mime-type": md.get("mime-type"), "used-in": m.get("count")})
    return out[:args.limit]


def register(sub):
    m = sub.add_parser("media", help="media library").add_subparsers(dest="media_cmd", required=True)
    p = m.add_parser("upload", help="upload images (one registration call for all)")
    p.add_argument("files", nargs="+")
    p.add_argument("--caption", required=True, help="caption applied to every file")
    p.set_defaults(func=upload)
    p = m.add_parser("search", help="search the media library")
    p.add_argument("q")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=search)
