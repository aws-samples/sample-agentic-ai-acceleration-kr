"""Validate an uploaded static-site bundle and rewrite it for hosting.

A bundle is code nobody here reviewed, served to colleagues' browsers. Three
things keep that from mattering more than it must, and this module owns the
part that happens at upload:

1. Only static files go out. Anything that is not on the extension allow-list,
   or is a document type a script can hide in without passing through an HTML
   page (SVG with script, XHTML, XML), is refused.
2. Every HTML page gets a Content-Security-Policy `<meta>` as the first child
   of `<head>`. CloudFront sends the same policy as a response header; the copy
   inside the document holds if the file is ever served some other way. A
   `<meta>` policy only governs what comes after it, hence "first".
3. Credentials are looked for and refused: whatever is in the bundle is readable
   by every person the app is opened to.

The CSP is a second line, not the boundary. It stops `fetch`, images, frames and
workers from reaching other hosts; it cannot stop a page from navigating away
with data in the URL. The boundaries are the separate site, the signed cookies and
one origin per app (see docs/app-hosting.md).

Pure: no AWS, no I/O beyond the bytes handed in.
"""
import hashlib
import html
import io
import posixpath
import re
import stat
import zipfile
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple

from models.hosted_app import BundleReport

MAX_BUNDLE_BYTES = 50 * 1024 * 1024
MAX_BUNDLE_ENTRIES = 2000
MAX_FILE_BYTES = 25 * 1024 * 1024

# `worker-src 'none'`: a service worker is governed by the CSP of its own script
# response, and there is no way to set one here — a worker would be a hole in
# `connect-src`. `frame-src` falls back to default-src ('self'), so one hosted
# app cannot frame another.
CSP = (
    "default-src 'self' 'unsafe-inline' data: blob:; "
    "connect-src 'self'; "
    "worker-src 'none'; "
    "form-action 'self'; "
    "base-uri 'self'; "
    "object-src 'none'"
)
CSP_META = f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'

ALLOWED_EXTENSIONS = {
    ".html", ".htm", ".js", ".mjs", ".css", ".json", ".map", ".txt", ".md",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".ico", ".bmp", ".svg",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".mp3", ".wav", ".ogg", ".mp4", ".webm",
    ".csv", ".tsv", ".wasm", ".webmanifest", ".pdf", ".glb", ".gltf",
}
_HTML_EXT = (".html", ".htm")

_NOISE_PREFIXES = ("__MACOSX/",)
_NOISE_NAMES = {".DS_Store", "Thumbs.db"}

# High-confidence credential shapes only: a refusal has to be explainable, and a
# loose pattern would refuse every minified bundle that contains a long hex run.
_SECRET_PATTERNS: Tuple[Tuple[str, "re.Pattern[bytes]"], ...] = (
    ("AWS 액세스 키", re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("개인 키", re.compile(rb"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY")),
    ("Anthropic API 키", re.compile(rb"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("OpenAI API 키", re.compile(rb"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}")),
    ("Google API 키", re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("GitHub 토큰", re.compile(rb"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{60,}")),
    ("Slack 토큰", re.compile(rb"\bxox[baprs]-[A-Za-z0-9-]{10,}")),
    ("Stripe 비밀 키", re.compile(rb"\b(?:sk|rk)_live_[A-Za-z0-9]{20,}")),
)
_TEXT_EXT = (".html", ".htm", ".js", ".mjs", ".css", ".json", ".map", ".txt", ".md", ".svg", ".csv", ".tsv", ".webmanifest", ".gltf")

# Script-capable SVG: a <script> element, an event-handler attribute, or a
# javascript: URL. Opened directly (not through <img>) an SVG is a document, and
# the CSP <meta> in the HTML pages does not reach it.
_SVG_ACTIVE = re.compile(
    rb"<\s*script\b|\son[a-z]+\s*=|javascript\s*:|<\s*foreignObject\b"
    rb"|<\s*(?:set|animate)\b[^>]*attributeName\s*=\s*[\"']?\s*(?:xlink:)?href",
    re.I,
)


def _svg_active(data: bytes) -> bool:
    """Script in an SVG, also when spelled with character references or with
    whitespace inside the scheme (browsers drop tabs and newlines in URLs)."""
    if _SVG_ACTIVE.search(data):
        return True
    text = html.unescape(data.decode("utf-8", "replace"))
    squeezed = re.sub(r"[\x00-\x20]+", "", text)
    return bool(_SVG_ACTIVE.search(text.encode("utf-8", "replace"))) or "javascript:" in squeezed.lower()

_EXTERNAL_REF = re.compile(
    rb"""(?:src|href)\s*=\s*["']\s*((?:https?:)?//[^"'\s>]+)""", re.I
)
# The only place the policy goes: after a doctype that opens the document, or at
# the very start. Looking for `<head>` would be fooled by one inside a comment.
_LEADING_DOCTYPE = re.compile(rb"\A(?:\xef\xbb\xbf)?\s*<!doctype[^>]*>", re.I)
_UTF8_BOM = b"\xef\xbb\xbf"


def _entry_name(info: zipfile.ZipInfo) -> str:
    """The entry's path as it was written; see skill_bundle_service._entry_name."""
    name = info.filename
    if info.flag_bits & 0x800:
        return name
    try:
        return name.encode("cp437").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def _unsafe(path: str) -> bool:
    normalised = path.replace("\\", "/")
    if normalised.startswith("/") or re.match(r"^[A-Za-z]:", normalised):
        return True
    return any(part == ".." for part in normalised.split("/"))


def _is_noise(path: str) -> bool:
    return path.startswith(_NOISE_PREFIXES) or posixpath.basename(path) in _NOISE_NAMES


def _ext(path: str) -> str:
    return posixpath.splitext(path)[1].lower()


def _csp_position(html: bytes) -> int:
    match = _LEADING_DOCTYPE.match(html)
    if match:
        return match.end()
    return len(_UTF8_BOM) if html.startswith(_UTF8_BOM) else 0


def inject_csp(html: bytes) -> bytes:
    """`html` with the platform CSP as the first thing a parser acts on.

    The `<meta>` goes right after the doctype when the document opens with one,
    otherwise at the very start. A `<meta>` that arrives before `<html>` or
    `<head>` makes the parser open both and put it in the head, so it is ahead
    of every script whatever the page does next — and nothing the page contains
    (a `<head>` inside a comment, a script before the real head) can move it.

    Any policy the page already carries stays: policies intersect, so the page's
    own can only narrow further.
    """
    at = _csp_position(html)
    return html[:at] + CSP_META.encode() + html[at:]


def not_utf8_compatible(html: bytes) -> bool:
    """UTF-16/32 pages: the ASCII policy inserted into them would not be read."""
    return html.startswith((b"\xff\xfe", b"\xfe\xff")) or b"\x00" in html[:2048]


def _strip_wrapper(raw: Dict[str, bytes]) -> Tuple[Dict[str, bytes], Optional[str]]:
    """Drop the single top-level folder that zipping a build directory adds."""
    if "index.html" in raw:
        return raw, None
    tops = {path.split("/", 1)[0] for path in raw}
    if len(tops) != 1 or not all("/" in path for path in raw):
        return raw, None
    wrapper = next(iter(tops))
    return {path.split("/", 1)[1]: body for path, body in raw.items()}, wrapper


class ValidatedBundle:
    """A bundle that passed: the files to deploy and the zip that holds them."""

    def __init__(self, files: Dict[str, bytes], report: BundleReport, upload_sha256: str):
        self.files = files
        self.report = report
        self.upload_sha256 = upload_sha256
        self.zip_bytes = _zip(files)
        self.sha256 = hashlib.sha256(self.zip_bytes).hexdigest()


def _zip(files: Dict[str, bytes]) -> bytes:
    """A deterministic zip: same files in, same bytes (and digest) out."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[path])
    return buffer.getvalue()


class _PageMeta(HTMLParser):
    """The first <title> and <meta name="description"> of a page, nothing else."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.description = "", ""
        self._in_title = self._title_done = False

    def handle_starttag(self, tag, attrs):
        if tag == "title" and not self._title_done:
            self._in_title = True
        elif tag == "meta" and not self.description:
            values = {k.lower(): (v or "") for k, v in attrs}
            if values.get("name", "").lower() in ("description", "og:description") or \
                    values.get("property", "").lower() == "og:description":
                self.description = values.get("content", "")

    def handle_endtag(self, tag):
        if tag == "title" and self._in_title:
            self._in_title, self._title_done = False, True

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def page_meta(page: bytes) -> Tuple[str, str]:
    """(title, description) the page gives itself, trimmed to what the form takes.
    Only the head is read; a malformed page answers with what was found so far."""
    parser = _PageMeta()
    try:
        parser.feed(page[:64 * 1024].decode("utf-8", errors="replace"))
    except Exception:
        pass
    squash = lambda text: " ".join(text.split())  # noqa: E731
    return squash(parser.title)[:80], squash(parser.description)[:500]


def validate(body: bytes, filename: str = "") -> Tuple[BundleReport, Optional[ValidatedBundle]]:
    """Check an upload. Returns the report and, when it passed, the bundle."""
    errors: List[str] = []
    warnings: List[str] = []

    def refuse(*messages: str) -> Tuple[BundleReport, None]:
        return BundleReport(ok=False, errors=list(messages), warnings=warnings), None

    if len(body) > MAX_BUNDLE_BYTES:
        return refuse(f"파일이 너무 큽니다. 한도는 {MAX_BUNDLE_BYTES // (1024 * 1024)} MB입니다.")

    lowered = (filename or "").lower()
    raw: Dict[str, bytes] = {}
    if lowered.endswith(_HTML_EXT):
        raw["index.html"] = body
    else:
        try:
            archive = zipfile.ZipFile(io.BytesIO(body))
        except zipfile.BadZipFile:
            return refuse("zip 파일을 열 수 없습니다. 빌드 폴더를 zip으로 묶거나 .html 파일 하나를 올려주세요.")
        entries = archive.infolist()
        if len(entries) > MAX_BUNDLE_ENTRIES:
            return refuse(f"zip에 항목이 너무 많습니다 ({len(entries)}개). 한도는 {MAX_BUNDLE_ENTRIES}개입니다.")
        # Declared sizes first, so a small archive cannot expand unbounded.
        declared = sum(entry.file_size for entry in entries)
        if declared > MAX_BUNDLE_BYTES:
            return refuse(f"압축을 풀면 너무 커집니다 ({declared // (1024 * 1024)} MB). 한도는 {MAX_BUNDLE_BYTES // (1024 * 1024)} MB입니다.")
        for entry in entries:
            name = _entry_name(entry).replace("\\", "/")
            if entry.is_dir() or _is_noise(name):
                continue
            if _unsafe(name):
                errors.append(f"안전하지 않은 경로: '{name}'. 절대 경로와 '..' 는 허용되지 않습니다.")
                continue
            if stat.S_ISLNK(entry.external_attr >> 16):
                errors.append(f"심볼릭 링크는 올릴 수 없습니다: '{name}'.")
                continue
            if entry.file_size > MAX_FILE_BYTES:
                errors.append(f"'{name}' 이 너무 큽니다. 파일 하나의 한도는 {MAX_FILE_BYTES // (1024 * 1024)} MB입니다.")
                continue
            if name in raw:
                errors.append(f"같은 경로가 두 번 들어 있습니다: '{name}'.")
                continue
            # The declared size is the archive's own claim. Read at most that
            # many bytes plus one, so an entry that inflates past its claim is
            # caught here instead of filling memory.
            try:
                with archive.open(entry) as handle:
                    data = handle.read(entry.file_size + 1)
            except Exception:  # BadZipFile, zlib.error, NotImplementedError (encryption)
                errors.append(f"'{name}' 을 풀 수 없습니다. zip이 손상되었거나 암호화되어 있습니다.")
                continue
            if len(data) != entry.file_size:
                errors.append(f"'{name}' 의 실제 크기가 zip에 적힌 크기와 다릅니다.")
                continue
            raw[name] = data
        if errors:
            return refuse(*errors)
        if not raw:
            return refuse("zip이 비어 있습니다.")

    files, wrapper = _strip_wrapper(raw)
    if "index.html" not in files:
        found = ", ".join(sorted(files)[:5]) or "(없음)"
        return refuse(
            "최상위에 index.html 이 없습니다. 빌드 결과 폴더(dist, build 등)를 올려주세요. "
            f"발견된 파일: {found}"
        )

    external: List[str] = []
    html_count = 0
    out: Dict[str, bytes] = {}
    for path in sorted(files):
        data = files[path]
        ext = _ext(path)
        if any(part.startswith(".") for part in path.split("/")):
            errors.append(f"숨김 파일은 올릴 수 없습니다: '{path}'.")
            continue
        if ext not in ALLOWED_EXTENSIONS:
            errors.append(f"허용되지 않는 파일 형식: '{path}'. 정적 웹 파일만 올릴 수 있습니다.")
            continue
        if ext == ".svg" and _svg_active(data):
            errors.append(f"스크립트가 들어 있는 SVG는 올릴 수 없습니다: '{path}'.")
            continue
        if ext in _TEXT_EXT:
            for label, pattern in _SECRET_PATTERNS:
                if pattern.search(data):
                    errors.append(
                        f"'{path}' 에 {label}로 보이는 값이 있습니다. 번들은 볼 수 있는 모든 "
                        "사람에게 그대로 노출되므로 자격 증명을 넣을 수 없습니다."
                    )
        if ext == ".map":
            warnings.append(f"소스맵이 포함되어 있습니다: '{path}'. 원본 소스가 함께 공개됩니다.")
        if ext in _HTML_EXT:
            html_count += 1
            for match in _EXTERNAL_REF.finditer(data):
                ref = match.group(1).decode("utf-8", "replace")
                if ref not in external:
                    external.append(ref)
            if not_utf8_compatible(data):
                errors.append(f"'{path}' 는 UTF-8이 아닙니다. HTML은 UTF-8로 저장해 주세요.")
                continue
            data = inject_csp(data)
        out[path] = data

    if errors:
        return BundleReport(ok=False, errors=errors, warnings=warnings, files=len(files)), None

    if external:
        warnings.append(
            f"외부 주소를 참조하는 리소스 {len(external)}개는 로드되지 않습니다. "
            "라이브러리를 번들에 포함해 다시 빌드하세요."
        )
    report = BundleReport(
        ok=True,
        warnings=warnings,
        files=len(out),
        size=sum(len(data) for data in out.values()),
        html_files=html_count,
        external_refs=external[:50],
        wrapper_stripped=wrapper,
    )
    report.page_title, report.page_description = page_meta(out["index.html"])
    return report, ValidatedBundle(out, report, hashlib.sha256(body).hexdigest())


def csp_intact(zip_bytes: bytes) -> bool:
    """Whether every HTML page in a stored bundle still carries the policy.

    Checked again right before deploying: the bundle sat in S3 since upload, and
    what is unpacked for serving must be what validation produced.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except zipfile.BadZipFile:
        return False
    names = archive.namelist()
    if "index.html" not in names:
        return False
    meta = CSP_META.encode()
    if len(names) != len(set(names)):
        return False
    for name in names:
        if _ext(name) in _HTML_EXT:
            page = archive.read(name)
            # Exactly where inject_csp puts it; anywhere else could be inside a
            # comment or after a script.
            if not page.startswith(meta, _csp_position(page)):
                return False
        elif _ext(name) not in ALLOWED_EXTENSIONS:
            return False
    return True
