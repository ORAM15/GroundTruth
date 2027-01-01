"""PDF loves me slice 8c server tools (issue #112): protect, unlock,
compress, repair, PDF/A-style, web-to-PDF.

Architecture decision (recorded in the PR): the 8a/8b tools run in
the browser and never upload. These six cannot honestly do so on
this stack today — pdf-lib cannot encrypt/decrypt, image
recompression and structural repair need a real PDF engine, and
web-to-PDF must fetch a URL server-side (browser CORS forbids it).
A client qpdf-WASM build was evaluated and rejected for this slice:
it needs a CSP ``wasm-unsafe-eval`` loosening for the whole site,
vendors a ~1.3 MB binary from a single-maintainer wrapper, and
still cannot downsample images. So these tools run here, in memory
only: the uploaded file and any password exist only for the
duration of the request, are never stored, and are never logged
(observability is counts/timings only). The UI and /privacy label
these tools as uploading, tool by tool; the no-upload property of
the 8a/8b tools is unchanged and test-pinned.

Engine: pikepdf (MPL-2.0, qpdf bindings) + Pillow for image
recompression. Clean-room: generic tool behaviour only.
"""

from __future__ import annotations

import hashlib
import http.client
import io
import ipaddress
import re
import secrets
import socket
import ssl
import time
import zlib
from dataclasses import dataclass, field
from typing import ClassVar
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import pikepdf
from PIL import Image

MAX_TOOL_BYTES = 25 * 1024 * 1024
MAX_TOOL_PAGES = 1000
MAX_IMAGE_PIXELS = 25_000_000
MAX_TOTAL_IMAGE_PIXELS = 60_000_000
MAX_DECODED_STREAM_BYTES = 100 * 1024 * 1024
MAX_OBJECTS = 200_000
MAX_PASSWORD_CHARS = 128

WEB_MAX_BYTES = 2 * 1024 * 1024
WEB_MAX_REDIRECTS = 3
WEB_DEADLINE_SECONDS = 15.0
WEB_SOCKET_TIMEOUT = 5.0
WEB_MAX_CHARS = 200_000
WEB_MAX_PAGES = 50


class ToolError(Exception):
    """Plain-words failure safe to show the user."""

    def __init__(self, message: str, status: int = 422):
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class ToolResult:
    data: bytes
    pages: int
    note: str
    extra: dict[str, str] = field(default_factory=dict)


def _check_password(password: str | None, *, required: bool, label: str = "password") -> str:
    pw = password or ""
    if required and not pw:
        raise ToolError(f"Type the {label} first.", 400)
    if len(pw) > MAX_PASSWORD_CHARS or len(pw.encode("utf-8")) > 127:
        raise ToolError(
            f"That {label} is too long (PDF passwords are capped at 127 bytes).", 400
        )
    return pw


def _open_pdf(data: bytes, password: str = "", *, repair: bool = False) -> pikepdf.Pdf:
    if len(data) > MAX_TOOL_BYTES:
        raise ToolError("This file is larger than the 25 MB server-tool limit.", 413)
    if b"%PDF-" not in data[:1024]:
        raise ToolError("This file does not look like a PDF (no PDF header found).", 400)
    try:
        pdf = pikepdf.open(
            io.BytesIO(data),
            password=password or "",
            suppress_warnings=True,
        )
    except pikepdf.PasswordError:
        if password:
            raise ToolError(
                "That password did not open this PDF. Check it and try again — "
                "this tool only tries the password you type; it does not guess "
                "or crack passwords.",
                400,
            ) from None
        raise ToolError(
            "This PDF is password-protected. Type its password so the tool can open it.",
            400,
        ) from None
    except Exception:
        if repair:
            raise ToolError(
                "This PDF is too damaged to recover any pages from. "
                "Try the original source file if you have it.",
                422,
            ) from None
        raise ToolError(
            "This PDF could not be read. It may be damaged — try the Repair PDF tool.",
            422,
        ) from None
    if len(pdf.pages) == 0:
        pdf.close()
        raise ToolError("This PDF has no pages, so there is nothing to work on.", 422)
    if len(pdf.pages) > MAX_TOOL_PAGES:
        pdf.close()
        raise ToolError(
            f"This PDF has over {MAX_TOOL_PAGES} pages — over the server-tool limit. "
            "Split it into smaller PDFs first.",
            413,
        )
    # Resource-bomb guard: bound DECODED stream size. Raw (filtered)
    # bytes are a subset of the upload and prove nothing; a small
    # FlateDecode stream can expand ~1000:1 when qpdf rewrites it.
    # Flate streams are inflated incrementally with an early abort
    # so the bomb is never fully allocated. Object count is capped
    # too (object-stream expansion happens inside pikepdf.open).
    if len(pdf.objects) > MAX_OBJECTS:
        pdf.close()
        raise ToolError(
            "This PDF contains an unusually large number of internal objects, "
            "so the tool refused it for safety.",
            413,
        )
    total_decoded = 0
    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Stream):
            continue
        try:
            total_decoded += _decoded_size_capped(
                obj, MAX_DECODED_STREAM_BYTES - total_decoded
            )
        except ToolError:
            pdf.close()
            raise
        except Exception:
            continue
        if total_decoded > MAX_DECODED_STREAM_BYTES:
            pdf.close()
            raise ToolError(
                "This PDF expands to an unusually large amount of data inside, "
                "so the tool refused it for safety.",
                413,
            )
    return pdf


def _decoded_size_capped(obj: pikepdf.Stream, cap: int) -> int:
    """Decoded size of one stream, aborting past ``cap`` bytes.
    FlateDecode is inflated with a hard output limit; other filters
    (DCT/JPX/CCITT images) are bounded by the image pixel caps and
    their raw size here."""
    raw = obj.read_raw_bytes()
    filters = obj.get("/Filter")
    names = []
    if filters is not None:
        try:
            names = [str(f) for f in filters]
        except TypeError:
            names = [str(filters)]
    if "/FlateDecode" not in names:
        return len(raw)
    decompressor = zlib.decompressobj()
    total = 0
    view = memoryview(raw)
    for start in range(0, len(raw), 65536):
        chunk = decompressor.decompress(
            bytes(view[start : start + 65536]), cap - total + 1
        )
        total += len(chunk)
        if total > cap:
            raise ToolError(
                "This PDF expands to an unusually large amount of data inside, "
                "so the tool refused it for safety.",
                413,
            )
        while decompressor.unconsumed_tail:
            chunk = decompressor.decompress(
                decompressor.unconsumed_tail, cap - total + 1
            )
            total += len(chunk)
            if total > cap:
                raise ToolError(
                    "This PDF expands to an unusually large amount of data "
                    "inside, so the tool refused it for safety.",
                    413,
                )
    return total


def _signature_warning(pdf: pikepdf.Pdf) -> str:
    """Rewriting a signed PDF invalidates its signature; say so."""
    try:
        root = pdf.Root
        if "/Perms" in root:
            return (
                " Warning: this PDF carried a digital signature; rewriting "
                "it invalidates that signature."
            )
        acro = root.get("/AcroForm")
        if acro is not None:
            for field_obj in acro.get("/Fields", []):
                if field_obj.get("/FT") == pikepdf.Name.Sig:
                    return (
                        " Warning: this PDF carried a digital signature; "
                        "rewriting it invalidates that signature."
                    )
    except Exception:
        pass
    return ""


def _save(pdf: pikepdf.Pdf, **kwargs) -> bytes:
    out = io.BytesIO()
    pdf.save(out, **kwargs)
    return out.getvalue()


def protect_pdf(
    data: bytes,
    *,
    password: str,
    current_password: str = "",
    allow_print: bool = True,
    allow_copy: bool = True,
) -> ToolResult:
    pw = _check_password(password, required=True, label="new password")
    if len(pw) < 4:
        raise ToolError("Use a password of at least 4 characters — longer is much safer.", 400)
    _check_password(current_password, required=False, label="current password")
    pdf = _open_pdf(data, current_password)
    try:
        pages = len(pdf.pages)
        warning = _signature_warning(pdf)
        # Random owner password, discarded: permission flags stay
        # meaningful for readers that honour them, and nobody —
        # including us — keeps a master password for the file.
        owner = secrets.token_urlsafe(32)
        encryption = pikepdf.Encryption(
            owner=owner,
            user=pw,
            R=6,  # AES-256, revision 6 (ISO 32000-2)
            allow=pikepdf.Permissions(
                accessibility=True,
                extract=allow_copy,
                modify_annotation=False,
                modify_assembly=False,
                modify_form=False,
                modify_other=False,
                print_lowres=allow_print,
                print_highres=allow_print,
            ),
        )
        out = _save(pdf, encryption=encryption)
    finally:
        pdf.close()
    # Verify our own output really requires the password.
    try:
        pikepdf.open(io.BytesIO(out))
        raise ToolError("Protection could not be verified, so nothing was returned.", 500)
    except pikepdf.PasswordError:
        pass
    verify = pikepdf.open(io.BytesIO(out), password=pw)
    verify.close()
    return ToolResult(
        out,
        pages,
        "Protected with AES-256 encryption. Anyone opening it needs your password. "
        "Keep the password safe — it cannot be recovered for you." + warning,
        {"algorithm": "AES-256"},
    )


def unlock_pdf(data: bytes, *, password: str) -> ToolResult:
    pw = _check_password(password, required=False)
    # Peek without password to give the right plain-words error.
    if b"%PDF-" not in data[:1024]:
        raise ToolError("This file does not look like a PDF (no PDF header found).", 400)
    try:
        probe = pikepdf.open(io.BytesIO(data), suppress_warnings=True)
        was_encrypted = probe.is_encrypted
        probe.close()
    except pikepdf.PasswordError:
        was_encrypted = True
    except Exception:
        raise ToolError(
            "This PDF could not be read. It may be damaged — try the Repair PDF tool.",
            422,
        ) from None
    if not was_encrypted:
        raise ToolError(
            "This PDF is not password-protected, so there is nothing to unlock. "
            "The file you picked is already an unprotected copy.",
            400,
        )
    try:
        pdf = _open_pdf(data, pw)
        restrictions_only = not pw  # opened with the empty password
    except ToolError as first_error:
        if pw:
            # Restrictions-only PDFs have an empty user password;
            # every reader opens them without asking. Trying the
            # empty password is standard reader behaviour, not
            # guessing: it is the one password such files declare.
            try:
                pdf = _open_pdf(data, "")
            except ToolError:
                raise first_error from None
            restrictions_only = True
        else:
            raise
    try:
        pages = len(pdf.pages)
        warning = _signature_warning(pdf)
        out = _save(pdf)  # saved without encryption
    finally:
        pdf.close()
    check = pikepdf.open(io.BytesIO(out))
    still = check.is_encrypted
    check.close()
    if still:
        raise ToolError("Unlocking could not be verified, so nothing was returned.", 500)
    return ToolResult(
        out,
        pages,
        (
            "Restrictions removed (this PDF had no open password, only "
            "usage restrictions). This copy opens without a password."
            if restrictions_only
            else "Password removed. This copy opens without a password — "
            "store it somewhere safe."
        )
        + warning,
    )


_COMPRESS_LEVELS = {
    # level: (max image dimension or None, jpeg quality)
    "light": (None, None),
    "balanced": (1600, 72),
    "strong": (1024, 52),
}


def compress_pdf(data: bytes, *, level: str = "balanced", password: str = "") -> ToolResult:
    if level not in _COMPRESS_LEVELS:
        raise ToolError("Choose a compression level: light, balanced, or strong.", 400)
    _check_password(password, required=False)
    max_dim, quality = _COMPRESS_LEVELS[level]
    pdf = _open_pdf(data, password)
    warning = _signature_warning(pdf)
    images_changed = 0
    images_skipped = 0
    try:
        pages = len(pdf.pages)
        if max_dim is not None:
            total_pixels = 0
            for obj in list(pdf.objects):
                try:
                    if not isinstance(obj, pikepdf.Stream):
                        continue
                    if obj.get("/Subtype") != pikepdf.Name.Image:
                        continue
                    if obj.get("/ImageMask"):
                        continue
                    # Never rewrite transparency masks or inverted
                    # (Decode) images as plain RGB: that breaks
                    # appearance silently.
                    if obj.get("/SMask") is not None or "/Decode" in obj:
                        images_skipped += 1
                        continue
                    width, height = int(obj.Width), int(obj.Height)
                    if width * height > MAX_IMAGE_PIXELS:
                        images_skipped += 1
                        continue
                    total_pixels += width * height
                    if total_pixels > MAX_TOTAL_IMAGE_PIXELS:
                        raise ToolError(
                            "This PDF contains an unusually large amount of image data, "
                            "so the tool refused it for safety.",
                            413,
                        )
                    raw_len = len(obj.read_raw_bytes())
                    pil = pikepdf.PdfImage(obj).as_pil_image()
                    # Validate the DECODED size, not just the dict:
                    # a lying /Width must not smuggle a huge image.
                    if pil.width * pil.height > MAX_IMAGE_PIXELS:
                        images_skipped += 1
                        continue
                    if pil.mode in ("RGBA", "LA") or (
                        pil.mode == "P" and "transparency" in pil.info
                    ):
                        rgba = pil.convert("RGBA")
                        background = Image.new("RGB", rgba.size, (255, 255, 255))
                        background.paste(rgba, mask=rgba.split()[3])
                        pil = background
                    elif pil.mode != "RGB":
                        pil = pil.convert("RGB")
                    if max(pil.width, pil.height) > max_dim:
                        pil.thumbnail((max_dim, max_dim), Image.LANCZOS)
                    buf = io.BytesIO()
                    pil.save(buf, "JPEG", quality=quality, optimize=True)
                    jpeg = buf.getvalue()
                    # Only replace when it genuinely helps this image.
                    if len(jpeg) >= raw_len * 0.95:
                        images_skipped += 1
                        continue
                    obj.write(jpeg, filter=pikepdf.Name.DCTDecode)
                    obj.Width, obj.Height = pil.width, pil.height
                    obj.ColorSpace = pikepdf.Name.DeviceRGB
                    obj.BitsPerComponent = 8
                    for key in ("/DecodeParms", "/SMask", "/Decode", "/Intent"):
                        if key in obj:
                            del obj[key]
                    images_changed += 1
                except ToolError:
                    raise
                except Exception:
                    images_skipped += 1
                    continue
        if level in ("balanced", "strong"):
            # Metadata/thumbnails are not content; dropping them is
            # part of the stated trade-off for these levels.
            with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
                for key in list(meta.keys()):
                    del meta[key]
            for key in list(pdf.docinfo.keys()):
                del pdf.docinfo[key]
            for page in pdf.pages:
                if "/Thumb" in page:
                    del page.Thumb
        if level == "strong":
            # Embedded files can be most of a PDF's weight.
            try:
                names = pdf.Root.get("/Names")
                if names is not None and "/EmbeddedFiles" in names:
                    del names.EmbeddedFiles
            except Exception:
                pass
        pdf.remove_unreferenced_resources()
        out = _save(
            pdf,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            compress_streams=True,
            recompress_flate=True,
        )
    finally:
        pdf.close()
    before, after = len(data), len(out)
    if after >= before:
        note = (
            "Compression could not make this PDF smaller — it is probably already "
            "optimized. The download is the rebuilt copy; keeping your original "
            "is just as good."
        )
    else:
        pct = round(100 * (1 - after / before))
        note = f"Compressed at the {level} level — about {pct}% smaller, all {pages} pages kept."
        if images_changed:
            note += f" {images_changed} image(s) were recompressed."
    note += warning
    return ToolResult(
        out,
        pages,
        note,
        {
            "before_bytes": str(before),
            "after_bytes": str(after),
            "larger": "1" if after >= before else "0",
            "images_changed": str(images_changed),
        },
    )


def repair_pdf(data: bytes, *, password: str = "") -> ToolResult:
    _check_password(password, required=False)
    pdf = _open_pdf(data, password, repair=True)
    try:
        warning = _signature_warning(pdf)
        warnings = pdf.get_warnings()
        recovered = pikepdf.Pdf.new()
        kept = 0
        skipped = 0
        for page in pdf.pages:
            try:
                recovered.pages.append(page)
                kept += 1
            except Exception:
                skipped += 1
        if kept == 0:
            raise ToolError(
                "This PDF is too damaged to recover any pages from. "
                "Try the original source file if you have it.",
                422,
            )
        out = _save(
            recovered,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            compress_streams=True,
        )
        recovered.close()
    finally:
        pdf.close()
    if warnings or skipped:
        note = (
            f"Recovered {kept} page(s) into a rebuilt PDF. "
            + (f"{skipped} page(s) were too damaged to keep. " if skipped else "")
            + "Check the result — repaired files can lose annotations, form "
            "fields, or embedded files even when pages survive."
        )
    else:
        note = (
            f"No structural damage was found; all {kept} page(s) were rebuilt "
            "into a clean copy anyway."
        )
    note += warning
    return ToolResult(
        out,
        kept,
        note,
        {"warnings": str(len(warnings)), "skipped_pages": str(skipped)},
    )


def pdfa_style_pdf(data: bytes, *, password: str = "", title: str = "") -> ToolResult:
    _check_password(password, required=False)
    pdf = _open_pdf(data, password)
    warning = _signature_warning(pdf)
    removed = []
    try:
        pages = len(pdf.pages)
        root = pdf.Root
        if "/AF" in root:
            del root.AF
            removed.append("associated files")
        for key, label in (("/OpenAction", "open-actions"), ("/AA", "automatic actions")):
            if key in root:
                del root[key]
                removed.append(label)
        names = root.get("/Names")
        if names is not None:
            for key, label in (
                ("/JavaScript", "JavaScript"),
                ("/EmbeddedFiles", "embedded files"),
            ):
                if key in names:
                    del names[key]
                    removed.append(label)
        acro = root.get("/AcroForm")
        if acro is not None and "/XFA" in acro:
            del acro.XFA
            removed.append("XFA forms")
        for page in pdf.pages:
            if "/AF" in page:
                del page.AF
                if "associated files" not in removed:
                    removed.append("associated files")
            if "/AA" in page:
                del page.AA
                if "page actions" not in removed:
                    removed.append("page actions")
            annots = page.get("/Annots")
            if annots is not None:
                for annot in annots:
                    # URI hyperlinks are archival-safe and kept;
                    # other annotation actions are removed.
                    action = annot.get("/A")
                    if action is not None and action.get("/S") != pikepdf.Name.URI:
                        del annot.A
                        if "annotation actions" not in removed:
                            removed.append("annotation actions")
                    if "/AA" in annot:
                        del annot.AA
                        if "annotation actions" not in removed:
                            removed.append("annotation actions")
        clean_title = (title or "").strip()[:200]
        if clean_title:
            pdf.docinfo["/Title"] = clean_title
        pdf.docinfo["/Producer"] = "GroundTruth PDF/A-style"
        with pdf.open_metadata(set_pikepdf_as_editor=False) as meta:
            if clean_title:
                meta["dc:title"] = clean_title
            meta["pdf:Producer"] = "GroundTruth PDF/A-style"
            # Deliberately no pdfaid:* claim: we cannot validate
            # PDF/A conformance (fonts, colour profiles) here.
        out = _save(
            pdf,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
            compress_streams=True,
        )
    finally:
        pdf.close()
    note = (
        "Archival-style copy made: encryption and active content removed, "
        "metadata tidied. This is PDF/A-style, not certified PDF/A — font "
        "embedding and colour profiles were not validated, so do not submit "
        "it where certified PDF/A is required."
    )
    if removed:
        note += " Removed: " + ", ".join(removed) + "."
    note += warning
    return ToolResult(out, pages, note, {"removed": ",".join(removed)})


# ------------------------------------------------------------------
# Web to PDF (SSRF-guarded fetch + basic text rendering)
# ------------------------------------------------------------------


def _validate_web_url(url: str) -> tuple[str, str, int, str]:
    """Return (scheme, hostname, port, path?query) or raise ToolError."""
    if not url or len(url) > 2048:
        raise ToolError("Paste a web address (URL) first.", 400)
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise ToolError("Only http:// and https:// addresses can be converted.", 400)
    if parts.username or parts.password:
        raise ToolError("Addresses with a username or password in them are not accepted.", 400)
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise ToolError("That address has no website name in it.", 400)
    if host == "localhost" or host.endswith((".local", ".internal", ".lan", ".home")):
        raise ToolError("That address points inside a private network, so it is blocked.", 400)
    try:
        host_ascii = host.encode("idna").decode("ascii")
    except Exception:
        raise ToolError("That website name could not be understood.", 400) from None
    default_port = 443 if parts.scheme == "https" else 80
    try:
        port = parts.port or default_port
    except ValueError:
        raise ToolError("That address has an invalid port number.", 400) from None
    if port != default_port:
        raise ToolError(
            "Only standard web ports (80 for http, 443 for https) are accepted.",
            400,
        )
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return parts.scheme, host_ascii, port, path


def _resolve_public_ips(host: str, port: int, resolver=None) -> list[str]:
    resolve = resolver or (
        lambda h, p: socket.getaddrinfo(h, p, proto=socket.IPPROTO_TCP)
    )
    try:
        infos = resolve(host, port)
    except Exception:
        raise ToolError(
            "That website could not be found. Check the address and try again.",
            502,
        ) from None
    ips: list[str] = []
    for info in infos:
        ip = info[4][0]
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        # Every resolved address must be a public internet address.
        # One private answer poisons the whole name (rebinding guard).
        if not addr.is_global:
            raise ToolError(
                "That address points inside a private network, so it is blocked.",
                400,
            )
        if ip not in ips:
            ips.append(ip)
    if not ips:
        raise ToolError("That website could not be found. Check the address.", 502)
    return ips


def _fetch_once(
    scheme: str, host: str, port: int, path: str, ips: list[str], deadline: float
):
    """Fetch one hop, connecting to a validated IP directly so DNS
    cannot change its answer between check and connect (rebinding).
    TLS still verifies the certificate against the hostname."""
    last_error: Exception | None = None
    for ip in ips[:4]:  # cap serial connection attempts
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ToolError("That website took too long to answer.", 502)
        timeout = min(WEB_SOCKET_TIMEOUT, remaining)
        sock = None
        try:
            sock = socket.create_connection((ip, port), timeout=timeout)
            if scheme == "https":
                context = ssl.create_default_context()
                sock = context.wrap_socket(sock, server_hostname=host)
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.sock = sock
            conn.request(
                "GET",
                path,
                headers={
                    "Host": host,
                    "User-Agent": "GroundTruth-WebToPDF/1.0",
                    "Accept": "text/html, text/plain;q=0.8",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            response = conn.getresponse()
            # Read in chunks against the deadline: a slow-drip
            # server must not hold this thread past it (the socket
            # timeout alone is per-recv, not total).
            chunks = []
            received = 0
            while True:
                if time.monotonic() > deadline:
                    conn.close()
                    raise ToolError("That website took too long to answer.", 502)
                if sock is not None:
                    try:
                        sock.settimeout(
                            max(
                                0.1,
                                min(WEB_SOCKET_TIMEOUT, deadline - time.monotonic()),
                            )
                        )
                    except OSError:
                        break  # peer closed; body is complete
                chunk = response.read(65536)
                if not chunk:
                    break
                chunks.append(chunk)
                received += len(chunk)
                if received > WEB_MAX_BYTES:
                    break
            body = b"".join(chunks)
            headers = {k.lower(): v for k, v in response.getheaders()}
            status = response.status
            conn.close()
            return status, headers, body
        except ToolError:
            raise
        except Exception as exc:  # try next validated IP
            last_error = exc
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            continue
    raise ToolError(
        "That website could not be reached. It may be down or blocking automated visits.",
        502,
    ) from last_error


def fetch_public_page(
    url: str,
    *,
    _resolver=None,
    _allow_private: bool = False,
    _deadline_seconds: float = WEB_DEADLINE_SECONDS,
) -> tuple[str, str]:
    """Fetch a public page; return (final_url, html_text).

    ``_allow_private`` exists only so tests can use a local page; the
    HTTP endpoint never sets it.
    """
    deadline = time.monotonic() + _deadline_seconds
    current = url
    for _hop in range(WEB_MAX_REDIRECTS + 1):
        if time.monotonic() > deadline:
            raise ToolError("That website took too long to answer.", 502)
        if _allow_private:
            # Test seam only: local page on a non-standard port.
            parts = urlsplit(current)
            scheme, host = parts.scheme, parts.hostname or "127.0.0.1"
            port = parts.port or (443 if scheme == "https" else 80)
            path = parts.path or "/"
            if parts.query:
                path += "?" + parts.query
            ips = ["127.0.0.1"]
        else:
            scheme, host, port, path = _validate_web_url(current)
            ips = _resolve_public_ips(host, port, _resolver)
        status, headers, body = _fetch_once(scheme, host, port, path, ips, deadline)
        if status in (301, 302, 303, 307, 308):
            location = headers.get("location")
            if not location:
                raise ToolError("That website redirected without saying where.", 502)
            current = urljoin(current, location)
            continue  # redirect target is re-validated from scratch
        if status != 200:
            raise ToolError(
                f"That website answered with an error (HTTP {status}), so no PDF was made.",
                502,
            )
        if len(body) > WEB_MAX_BYTES:
            raise ToolError("That page is larger than the 2 MB web-to-PDF limit.", 413)
        content_type = (headers.get("content-type") or "").lower()
        if content_type and not any(
            t in content_type for t in ("text/html", "application/xhtml", "text/plain")
        ):
            raise ToolError(
                "That address is not a web page (it is some other kind of file), "
                "so it cannot be converted this way.",
                400,
            )
        charset = "utf-8"
        match = re.search(r"charset=([\w.-]+)", content_type)
        if match:
            charset = match.group(1)
        else:
            meta = re.search(
                rb"<meta[^>]+charset=[\"']?([\w.-]+)", body[:4096], re.IGNORECASE
            )
            if meta:
                charset = meta.group(1).decode("ascii", "replace")
        try:
            text = body.decode(charset, errors="replace")
        except LookupError:
            text = body.decode("utf-8", errors="replace")
        return current, text
    raise ToolError("That website redirected too many times.", 502)


class _TextExtractor(HTMLParser):
    """Headings/paragraphs/lists as text blocks. Scripts, styles and
    page furniture are skipped; nothing is executed."""

    SKIP: ClassVar[set[str]] = {"script", "style", "noscript", "svg", "iframe", "form", "button", "select"}
    BLOCKS: ClassVar[set[str]] = {"p", "div", "section", "article", "main", "blockquote", "pre", "tr"}
    HEADINGS: ClassVar[dict[str, int]] = {"h1": 20, "h2": 16, "h3": 13, "h4": 12, "h5": 11, "h6": 11}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.blocks: list[tuple[int, str]] = []  # (font size, text)
        self._skip_depth = 0
        self._in_title = False
        self._current: list[str] = []
        self._current_size = 11

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._current)).strip()
        self._current = []
        if text:
            self.blocks.append((self._current_size, text[:4000]))
        self._current_size = 11

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip_depth += 1
        elif tag == "title":
            self._in_title = True
        elif tag in self.HEADINGS:
            self._flush()
            self._current_size = self.HEADINGS[tag]
        elif tag == "li":
            self._flush()
            self._current = ["• "]
        elif tag in self.BLOCKS or tag == "br":
            self._flush()

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip_depth:
            self._skip_depth -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in self.HEADINGS or tag in self.BLOCKS or tag == "li":
            self._flush()

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self.title += data
        else:
            self._current.append(data)


def _pdf_escape(text: str) -> bytes:
    raw = text.encode("cp1252", errors="replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def render_text_pdf(
    title: str, source_url: str, blocks: list[tuple[int, str]]
) -> tuple[bytes, int, bool]:
    """Minimal, honest text-layout PDF (Helvetica, wrapped lines).
    No attempt at the page's visual design — stated in the UI."""
    page_w, page_h, margin = 595, 842, 48
    usable = page_w - 2 * margin
    lines: list[tuple[int, bool, str]] = []  # size, bold, text
    if title.strip():
        lines.append((20, True, title.strip()[:200]))
    lines.append((9, False, f"Source: {source_url}"[:220]))
    lines.append((9, False, "Converted by GroundTruth Web to PDF — text layout only."))
    lines.append((11, False, ""))
    total_chars = 0
    for size, text in blocks:
        total_chars += len(text)
        if total_chars > WEB_MAX_CHARS:
            lines.append((11, False, "[Page truncated at the web-to-PDF size limit.]"))
            break
        # Rough Helvetica average char width ~0.5em.
        width = max(20, int(usable / (size * 0.5)))
        words, current = text.split(), ""
        expanded: list[str] = []
        for word in words:
            while len(word) > width:
                expanded.append(word[:width])
                word = word[width:]
            expanded.append(word)
        for word in expanded:
            if len(current) + len(word) + 1 > width and current:
                lines.append((size, size >= 13, current))
                current = word
            else:
                current = f"{current} {word}".strip()
        if current:
            lines.append((size, size >= 13, current))
        lines.append((11, False, ""))

    pages: list[list[tuple[int, bool, str]]] = []
    page: list[tuple[int, bool, str]] = []
    y = page_h - margin
    truncated = False
    for size, bold, text in lines:
        leading = size * 1.45
        if y - leading < margin and page:
            pages.append(page)
            page, y = [], page_h - margin
            if len(pages) >= WEB_MAX_PAGES:
                truncated = True
                break
        page.append((size, bold, text))
        y -= leading
    if page and len(pages) < WEB_MAX_PAGES:
        pages.append(page)
    if not pages:
        pages = [[(11, False, "(This page had no readable text.)")]]

    objects: list[bytes] = []

    def add(obj: bytes) -> int:
        objects.append(obj)
        return len(objects)

    font_regular = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
                       b"/Encoding /WinAnsiEncoding >>")
    font_bold = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold "
                    b"/Encoding /WinAnsiEncoding >>")
    page_ids = []
    for page_lines in pages:
        stream = io.BytesIO()
        y = page_h - margin
        for size, bold, text in page_lines:
            y -= size * 1.45
            if not text:
                continue
            stream.write(
                b"BT /F%d %d Tf %d %d Td (" % (1 if bold else 0, size, margin, int(y))
                + _pdf_escape(text)
                + b") Tj ET\n"
            )
        content = stream.getvalue()
        content_id = add(
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"
        )
        page_ids.append((content_id, font_regular, font_bold))
    pages_id_placeholder = len(objects) + len(page_ids) + 1
    page_obj_ids = []
    for content_id, fr, fb in page_ids:
        page_obj_ids.append(
            add(
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %d %d] "
                b"/Contents %d 0 R /Resources << /Font << /F0 %d 0 R /F1 %d 0 R >> >> >>"
                % (pages_id_placeholder, page_w, page_h, content_id, fr, fb)
            )
        )
    kids = b" ".join(b"%d 0 R" % pid for pid in page_obj_ids)
    pages_id = add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_obj_ids)))
    assert pages_id == pages_id_placeholder
    info_id = add(
        b"<< /Title (" + _pdf_escape(title.strip()[:200] or "Web page")
        + b") /Producer (GroundTruth Web to PDF) >>"
    )
    catalog_id = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)

    out = io.BytesIO()
    out.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % index + obj + b"\nendobj\n")
    xref_at = out.tell()
    out.write(b"xref\n0 %d\n" % (len(objects) + 1))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(
        b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, catalog_id, info_id, xref_at)
    )
    return out.getvalue(), len(pages), truncated


def web_to_pdf(url: str, *, _resolver=None, _allow_private: bool = False) -> ToolResult:
    final_url, html = fetch_public_page(
        url, _resolver=_resolver, _allow_private=_allow_private
    )
    extractor = _TextExtractor()
    try:
        extractor.feed(html)
        extractor._flush()
    except Exception:
        raise ToolError("That page could not be understood as a web page.", 502) from None
    if not extractor.blocks:
        raise ToolError(
            "That page had no readable text to convert (it may need JavaScript "
            "or a login, which this tool does not do).",
            422,
        )
    data, pages, truncated = render_text_pdf(
        extractor.title, final_url, extractor.blocks
    )
    note = (
        "Converted the page's text into a PDF. This is a basic text layout — "
        "the page's design, images, and interactive parts are not included."
    )
    if truncated:
        note += f" The page was long, so the PDF stops at {WEB_MAX_PAGES} pages."
    all_text = extractor.title + "".join(text for _, text in extractor.blocks)
    try:
        all_text.encode("cp1252")
    except UnicodeEncodeError:
        note += (
            " Some characters (non-Latin scripts or emoji) could not be "
            "shown in this basic layout and appear as ? marks."
        )
    return ToolResult(data, pages, note)


def caller_rate_key(forwarded_for: str | None, client_host: str | None) -> str:
    """Hashed caller key for rate limiting; the raw address is not
    stored or logged. Last forwarded hop wins (the hop the hosting
    proxy appended); falls back to the connection peer."""
    raw = ""
    if forwarded_for:
        # Last hop: the one our hosting proxy appended. The first
        # hop is client-controlled and rotating it must not mint a
        # fresh rate-limit bucket.
        raw = forwarded_for.split(",")[-1].strip()
    if not raw:
        raw = client_host or "unknown"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]
