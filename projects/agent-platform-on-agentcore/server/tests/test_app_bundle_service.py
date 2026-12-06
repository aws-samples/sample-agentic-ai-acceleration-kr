"""Upload validation for hosted apps: what is refused, and that every HTML page
leaves with the CSP ahead of its first script."""
import io
import stat
import zipfile

from services import app_bundle_service as bundles
from services.app_bundle_service import CSP_META, csp_intact, inject_csp, validate

PAGE = b"<!doctype html><html><head><title>t</title></head><body><script src='./a.js'></script></body></html>"


def zipped(files, symlink=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, body in files.items():
            archive.writestr(path, body)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "/etc/passwd")
    return buffer.getvalue()


def test_a_build_folder_passes_and_its_wrapper_is_stripped():
    report, bundle = validate(zipped({"dist/index.html": PAGE, "dist/assets/a.js": b"1"}), "dist.zip")
    assert report.ok and report.wrapper_stripped == "dist"
    assert sorted(bundle.files) == ["assets/a.js", "index.html"]
    assert report.files == 2 and report.html_files == 1


def test_the_policy_goes_right_after_the_doctype_ahead_of_everything():
    _, bundle = validate(zipped({"index.html": b"<!DOCTYPE html>\n<html><head><script>1</script></head></html>"}), "a.zip")
    page = bundle.files["index.html"]
    assert page.startswith(b"<!DOCTYPE html>" + CSP_META.encode())


def test_a_page_without_a_doctype_gets_the_policy_at_the_very_start():
    assert inject_csp(b"<h1>x</h1><script>1</script>").startswith(CSP_META.encode())
    assert inject_csp(b"\xef\xbb\xbf<html>").startswith(b"\xef\xbb\xbf" + CSP_META.encode())


def test_markup_inside_a_comment_or_a_script_cannot_move_the_policy():
    for page in (
        b"<!-- <head> --><script>alert(1)</script>",
        b"<!-- <!doctype html> --><script>alert(1)</script>",
        b"<script>document.write('<head>')</script><head></head>",
        b"<!-- <html> --><html><head><script>1</script>",
    ):
        out = inject_csp(page)
        assert out.startswith(CSP_META.encode()), page
        assert csp_intact(zipped({"index.html": out}))


def test_a_policy_anywhere_but_the_start_does_not_count_as_intact():
    hidden = b"<!-- " + CSP_META.encode() + b" --><script>alert(1)</script>"
    late = b"<script>alert(1)</script>" + CSP_META.encode()
    assert not csp_intact(zipped({"index.html": hidden}))
    assert not csp_intact(zipped({"index.html": late}))


def test_utf16_pages_are_refused_because_the_policy_would_not_be_read():
    page = "<html><script>alert(1)</script></html>".encode("utf-16")
    report, bundle = validate(zipped({"index.html": page}), "a.zip")
    assert bundle is None and "UTF-8" in report.errors[0]


def test_an_entry_that_inflates_past_its_declared_size_is_refused_without_reading_it_all():
    """The declared size comes from the archive, so a forged one must not be
    what bounds memory."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("index.html", PAGE)
        archive.writestr("big.js", b"A" * 5_000_000)
    body = bytearray(buffer.getvalue())
    real = (5_000_000).to_bytes(4, "little")
    fake = (100).to_bytes(4, "little")
    assert body.count(real) >= 2
    body = bytes(body.replace(real, fake))      # local header and central directory
    report, bundle = validate(body, "a.zip")
    assert bundle is None and any("big.js" in e for e in report.errors)


def test_the_same_path_twice_is_refused():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("index.html", PAGE)
        archive.writestr("index.html", b"<script>other</script>")
    report, bundle = validate(buffer.getvalue(), "a.zip")
    assert bundle is None and "두 번" in report.errors[0]


def test_every_html_page_is_rewritten_not_only_index():
    _, bundle = validate(zipped({"index.html": PAGE, "sub/about.htm": PAGE}), "a.zip")
    assert all(CSP_META.encode() in bundle.files[p] for p in ("index.html", "sub/about.htm"))


def test_the_policy_blocks_other_hosts_and_workers():
    assert "connect-src 'self'" in bundles.CSP
    assert "worker-src 'none'" in bundles.CSP
    assert "object-src 'none'" in bundles.CSP
    assert "http" not in bundles.CSP.replace("http-equiv", "")


def test_a_single_html_file_is_accepted_as_index():
    report, bundle = validate(b"<h1>hi</h1>", "tool.html")
    assert report.ok and list(bundle.files) == ["index.html"]


def test_no_index_is_refused():
    report, bundle = validate(zipped({"main.js": b"1"}), "a.zip")
    assert not report.ok and bundle is None and "index.html" in report.errors[0]


def test_paths_that_escape_are_refused():
    for path in ("../evil.html", "/abs/index.html", "a/../../b.js", "C:/x.js"):
        report, bundle = validate(zipped({"index.html": PAGE, path: b"x"}), "a.zip")
        assert not report.ok and bundle is None, path


def test_symlinks_are_refused():
    report, _ = validate(zipped({"index.html": PAGE}, symlink="link.js"), "a.zip")
    assert not report.ok and "심볼릭" in report.errors[0]


def test_only_static_file_types_go_out():
    for path in ("server.py", "run.sh", "page.xhtml", "data.xml", "a.php", "x.exe", ".env", "cfg/.htaccess"):
        report, _ = validate(zipped({"index.html": PAGE, path: b"x"}), "a.zip")
        assert not report.ok, path


def test_an_svg_that_can_run_script_is_refused_and_a_plain_one_is_not():
    for body in (b"<svg><script>1</script></svg>", b"<svg onload='x()'/>", b"<svg><a href='javascript:x()'/></svg>"):
        report, _ = validate(zipped({"index.html": PAGE, "i.svg": body}), "a.zip")
        assert not report.ok, body
    report, _ = validate(zipped({"index.html": PAGE, "i.svg": b"<svg><path d='M0 0'/></svg>"}), "a.zip")
    assert report.ok


def test_credentials_in_the_bundle_are_refused():
    samples = {
        "AWS": b"const k='AKIAIOSFODNN7EXAMPLE'",
        "key": b"-----BEGIN RSA PRIVATE KEY-----\nabc",
        "anthropic": b"x='sk-ant-api03-" + b"a" * 40 + b"'",
        "github": b"t='ghp_" + b"a" * 36 + b"'",
    }
    for name, body in samples.items():
        report, bundle = validate(zipped({"index.html": PAGE, "assets/a.js": body}), "a.zip")
        assert not report.ok and bundle is None, name
        assert "자격 증명" in report.errors[0]


def test_ordinary_minified_code_is_not_mistaken_for_a_credential():
    body = b"var a='" + b"0123456789abcdef" * 8 + b"';function sk(){return 1}"
    report, _ = validate(zipped({"index.html": PAGE, "a.js": body}), "a.zip")
    assert report.ok


def test_size_and_entry_limits(monkeypatch):
    monkeypatch.setattr(bundles, "MAX_BUNDLE_ENTRIES", 2)
    report, _ = validate(zipped({"index.html": PAGE, "a.js": b"1", "b.js": b"1"}), "a.zip")
    assert not report.ok and "너무 많" in report.errors[0]
    monkeypatch.setattr(bundles, "MAX_BUNDLE_ENTRIES", 2000)
    monkeypatch.setattr(bundles, "MAX_BUNDLE_BYTES", 100)
    report, _ = validate(zipped({"index.html": PAGE, "a.js": b"0" * 5000}), "a.zip")
    assert not report.ok


def test_declared_size_is_checked_before_anything_is_read(monkeypatch):
    """A small archive that expands past the limit never gets decompressed."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("index.html", PAGE)
        archive.writestr("big.js", b"0" * 200_000)
    body = buffer.getvalue()
    monkeypatch.setattr(bundles, "MAX_BUNDLE_BYTES", len(body) + 10)
    read = []
    original = zipfile.ZipFile.read
    monkeypatch.setattr(zipfile.ZipFile, "read", lambda self, name: read.append(name) or original(self, name))
    report, _ = validate(body, "a.zip")
    assert not report.ok and read == []


def test_not_a_zip():
    report, _ = validate(b"hello", "a.zip")
    assert not report.ok


def test_external_references_and_sourcemaps_are_reported_not_refused():
    page = b"<html><head><script src='https://cdn.example/react.js'></script></head></html>"
    report, _ = validate(zipped({"index.html": page, "a.js.map": b"{}"}), "a.zip")
    assert report.ok
    assert report.external_refs == ["https://cdn.example/react.js"]
    assert any("외부 주소" in w for w in report.warnings) and any("소스맵" in w for w in report.warnings)


def test_the_stored_zip_is_deterministic():
    one = validate(zipped({"index.html": PAGE, "a.js": b"1"}), "a.zip")[1]
    two = validate(zipped({"a.js": b"1", "index.html": PAGE}), "b.zip")[1]
    assert one.sha256 == two.sha256 and one.zip_bytes == two.zip_bytes


def test_a_stored_bundle_is_rechecked_before_deploy():
    _, bundle = validate(zipped({"index.html": PAGE}), "a.zip")
    assert csp_intact(bundle.zip_bytes)
    assert not csp_intact(zipped({"index.html": PAGE}))                       # policy stripped
    assert not csp_intact(zipped({"index.html": bundle.files["index.html"], "x.php": b""}))
    late = b"<script>1</script>" + CSP_META.encode()
    assert not csp_intact(zipped({"index.html": late}))                        # policy after a script
    assert not csp_intact(b"junk")


def test_script_in_an_svg_is_found_through_character_references_and_whitespace():
    for body in (
        b'<svg><a href="&#106;avascript:alert(1)"><text>x</text></a></svg>',
        b'<svg><a href="java&#x09;script:alert(1)">x</a></svg>',
        b'<svg><a href="#"><set attributeName="href" to="data:x"/></a></svg>',
    ):
        report, bundle = validate(zipped({"index.html": PAGE, "a.svg": body}), "a.zip")
        assert bundle is None, body


def test_a_gltf_is_text_and_is_searched_for_credentials():
    report, bundle = validate(zipped({"index.html": PAGE, "m.gltf": b'{"k":"AKIAIOSFODNN7EXAMPLE"}'}), "a.zip")
    assert bundle is None


def test_the_edge_sends_the_same_policy_the_pages_carry():
    """The policy is written into every page here and sent as a response header
    by CloudFront (infra/modules/app_hosting). They must not drift apart."""
    import re
    from pathlib import Path

    from services.app_bundle_service import CSP

    variables = (Path(__file__).resolve().parents[2] / "infra" / "modules" / "app_hosting" / "variables.tf").read_text()
    block = variables[variables.index('variable "content_security_policy"'):]
    assert re.search(r'default\s*=\s*"([^"]*)"', block).group(1) == CSP
