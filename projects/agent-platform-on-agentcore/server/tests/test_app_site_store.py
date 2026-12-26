"""The site store: host names, signed passes, tickets, content and the pointer."""
import base64
import io
import json
import pathlib
import shutil
import subprocess
import time
import zipfile

import pytest
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from app_hosting_fakes import NONCE, key_pem, make_store
from services import app_site_store
from services.app_site_store import PREVIEW, PRODUCTION, AppSiteStore, DeployError, content_type

HOST = "demo.apps.example.com"


def zipped(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, body in files.items():
            archive.writestr(path, body)
    return buffer.getvalue()


def unb64(text):
    return base64.b64decode(text.replace("-", "+").replace("_", "=").replace("~", "/"))


# ── names ────────────────────────────────────────────────────────────────────
def test_each_app_has_a_published_host_and_a_preview_host():
    store = make_store()
    assert store.host("demo", PRODUCTION) == "demo.apps.example.com"
    assert store.host("demo", PREVIEW) == "demo--preview.apps.example.com"
    assert store.parse_host("demo.apps.example.com") == ("demo", PRODUCTION)
    assert store.parse_host("Demo--preview.Apps.Example.com.") == ("demo", PREVIEW)


@pytest.mark.parametrize("host", [
    "", "apps.example.com", "demo.example.com", "a.b.apps.example.com", "demo.apps.example.com.evil.net",
    "evilapps.example.com", "demo.apps.example.com:443/x", "demo.apps.example.com@evil.net",
])
def test_anything_else_is_not_an_app_host(host):
    assert make_store().parse_host(host) is None


def test_nothing_is_configured_until_every_part_of_the_gate_is_present():
    assert make_store().configured
    for missing in ("bucket", "domain", "kvs_arn", "key_pair_id", "signing_secret_arn"):
        assert not make_store(**{missing: ""}).configured, missing


# ── passes ───────────────────────────────────────────────────────────────────
def test_cookies_open_exactly_one_host_until_they_run_out():
    store = make_store()
    cookies = store.cookies(HOST)
    policy = json.loads(unb64(cookies["CloudFront-Policy"]))
    statement = policy["Statement"][0]
    assert statement["Resource"] == f"https://{HOST}/*"
    assert 890 <= statement["Condition"]["DateLessThan"]["AWS:EpochTime"] - time.time() <= 900
    assert cookies["CloudFront-Key-Pair-Id"] == "K123"
    public = serialization.load_pem_private_key(key_pem().encode(), password=None).public_key()
    public.verify(unb64(cookies["CloudFront-Signature"]), unb64(cookies["CloudFront-Policy"]),
                  padding.PKCS1v15(), hashes.SHA1())  # raises if the signature is wrong


@pytest.mark.parametrize("host", ["*.apps.example.com", "apps.example.com", "platform.example.com", "a.b.apps.example.com"])
def test_cookies_are_never_signed_for_anything_but_one_app_host(host):
    with pytest.raises(ValueError):
        make_store().cookies(host)


def test_the_session_length_is_kept_within_bounds():
    assert make_store(session_seconds=5).session_seconds == 60
    assert make_store(session_seconds=999999).session_seconds == 3600


def test_a_ticket_names_its_host_and_person_and_runs_out(monkeypatch):
    store = make_store()
    ticket = store.ticket(HOST, "sub1", NONCE)
    checked = store.check_ticket(ticket, NONCE)
    assert (checked["host"], checked["sub"]) == (HOST, "sub1") and checked["id"]
    assert abs(checked["issued"] - time.time()) < 5
    assert store.check_ticket(ticket, "some-other-browser-0000") is None
    assert store.check_ticket(ticket, "") is None
    real = time.time
    monkeypatch.setattr(app_site_store.time, "time", lambda: real() + app_site_store.TICKET_SECONDS + 1)
    assert store.check_ticket(ticket, NONCE) is None


def test_a_changed_or_foreign_ticket_is_refused():
    store = make_store()
    body, mac = store.ticket(HOST, "sub1", NONCE).split(".")
    forged = app_site_store._url64(json.dumps({"h": "other.apps.example.com", "s": "sub1", "e": int(time.time()) + 30}).encode())
    for bad in ("", "x", "a.b.c", f"{forged}.{mac}", f"{body}.{mac[:-2]}xx", body):
        assert store.check_ticket(bad, NONCE) is None, bad


def test_a_ticket_from_another_deployment_is_refused():
    other = make_store(secrets_client=type("S", (), {"get_secret_value": lambda self, SecretId: {"SecretString": "another key"}})())
    assert make_store().check_ticket(other.ticket(HOST, "sub1", NONCE), NONCE) is None


def test_a_pass_says_when_it_was_issued():
    store = make_store()
    raw = store.cookies(HOST)["CloudFront-Policy"].replace("-", "+").replace("_", "=").replace("~", "/")
    condition = json.loads(base64.b64decode(raw))["Statement"][0]["Condition"]
    issued = condition["DateGreaterThan"]["AWS:EpochTime"] + app_site_store.ISSUED_SLACK
    assert abs(issued - time.time()) < 5
    assert condition["DateLessThan"]["AWS:EpochTime"] - issued == store.session_seconds


def test_a_pass_can_be_dated_from_an_earlier_decision_but_never_from_the_future():
    store = make_store()
    def issued(**kwargs):
        raw = store.cookies(HOST, **kwargs)["CloudFront-Policy"].replace("-", "+").replace("_", "=").replace("~", "/")
        return json.loads(base64.b64decode(raw))["Statement"][0]["Condition"]["DateGreaterThan"]["AWS:EpochTime"] + app_site_store.ISSUED_SLACK
    then = int(time.time()) - 25
    assert issued(issued_at=then) == then
    assert abs(issued(issued_at=int(time.time()) + 999) - time.time()) < 5


def test_the_edge_function_uses_the_same_slack_as_the_server():
    import pathlib
    js = (pathlib.Path(__file__).parents[2] / "infra/modules/app_hosting/functions/site.js").read_text()
    assert f"const ISSUED_SLACK = {app_site_store.ISSUED_SLACK};" in js


def run_edge(tmp_path, uris, script="site.js", *, stamp_unavailable=False):
    """What a viewer-request function answers for each uri: a status when it
    refuses, otherwise the uri it would fetch. Runs the real file under node,
    with the KeyValueStore and the `cloudfront` module stubbed."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is needed to run the edge functions")
    source = (pathlib.Path(__file__).parents[2] / "infra/modules/app_hosting/functions" / script).read_text()
    existence = "throw new Error('unavailable')" if stamp_unavailable else "return false"
    stub = """const cf = { kvs: () => ({
      exists: async () => { %s; },
      get: async (key) => { if (key === 'demo') return 'demo/production/v1-x'; throw new Error('absent'); }
    }) };""" % existence
    source = source.replace("import cf from 'cloudfront';", stub)
    driver = source + f"""
(async () => {{
  const out = [];
  for (const uri of {json.dumps(uris)}) {{
    const request = {{ method: 'GET', uri: uri, headers: {{ host: {{ value: 'demo.apps.example.com' }} }}, cookies: {{}} }};
    const result = await handler({{ request: request }});
    out.push(result.statusCode ? result.statusCode : result.uri);
  }}
  console.log(JSON.stringify(out));
}})();
"""
    path = tmp_path / "edge.mjs"
    path.write_text(driver)
    done = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_edge_refuses_encoded_path_tricks_before_it_builds_a_key(tmp_path):
    tricks = ["/%2e%2e/x", "/%2E%2E/x", "/..%2fx", "/a%2fb", "/a%5cb", "/a%5Cb", "/a%00b",
              "/%252e%252e/x", "/a%25", "/%2e/x", "/a/..%2F..%2Fsites/x", "/a//b", "/a\\b", "/a/../b"]
    fine = ["/", "/app.js", "/assets/a-1.css", "/deep/route", "/a%20b.html"]
    answers = run_edge(tmp_path, tricks + fine)
    assert answers[: len(tricks)] == [400] * len(tricks)
    for uri, answer in zip(fine, answers[len(tricks):]):
        assert answer.startswith("/sites/demo/production/v1-x/"), uri


def test_the_unsigned_pages_path_answers_its_two_pages_and_nothing_else(tmp_path):
    ok = ["/__site/denied.html", "/__site/404.html"]
    other = ["/__site/", "/__site/x.html", "/__site/../sites/demo/production/v1-x/index.html",
             "/__site/%2e%2e/sites/x", "/sites/demo/production/v1-x/index.html", "/__site/denied.html/"]
    answers = run_edge(tmp_path, ok + other, script="pages.js")
    assert answers[:2] == ok
    assert answers[2:] == [404] * len(other)


def test_edge_blocks_content_when_revocation_status_cannot_be_read(tmp_path):
    assert run_edge(tmp_path, ["/"], stamp_unavailable=True) == [503]


def test_revoking_stamps_the_app_or_everyone_and_is_not_listed_as_a_host():
    store = make_store()
    store.point("demo", "production", "demo/production/v1-abc")
    store.revoke("demo")
    store.revoke()
    keys = store.kvs.items
    assert int(keys["nb:demo"]) >= int(time.time()) and int(keys["nb:*"]) >= int(time.time())
    assert store.labels() == ["demo"]
    before = int(keys["nb:demo"])
    store.delete_app("demo")
    # Kept and renewed: the name may be reused before old passes run out.
    assert int(keys["nb:demo"]) >= before and "nb:*" in keys and store.labels() == []
    assert set(store.stamps()) == {"demo"}
    store.forget_stamp("demo")
    assert "nb:demo" not in keys


def test_a_pdf_is_saved_not_opened_in_the_apps_origin():
    store = make_store()
    store.deploy("demo", "preview", 1, "a" * 64, zipped({"index.html": b"<p>x</p>", "doc/Guide.PDF": b"%PDF-1.7"}))
    meta = store.s3.meta
    assert meta["sites/demo/preview/v1-aaaaaaaaaaaa/doc/Guide.PDF"].get("ContentDisposition") == "attachment"
    assert "ContentDisposition" not in meta["sites/demo/preview/v1-aaaaaaaaaaaa/index.html"]


def test_parent_domains_are_everything_above_the_host_down_to_two_labels():
    assert make_store().parent_domains("demo.apps.example.com") == ["apps.example.com", "example.com"]


# ── content ──────────────────────────────────────────────────────────────────
def test_a_version_is_unpacked_under_its_own_prefix_with_types():
    store = make_store()
    prefix = store.deploy("demo", PREVIEW, 2, "ab" * 32, zipped({"index.html": b"<p>", "assets/app.js": b"1", "a.wasm": b"0"}))
    assert prefix == "demo/preview/v2-abababababab"
    meta = store._s3.meta
    assert meta[f"sites/{prefix}/index.html"]["ContentType"].startswith("text/html")
    assert meta[f"sites/{prefix}/assets/app.js"]["ContentType"].startswith("text/javascript")
    assert meta[f"sites/{prefix}/a.wasm"]["ContentType"] == "application/wasm"
    assert all(m["CacheControl"] == "no-cache" for m in meta.values())
    assert store.content_present(prefix) and not store.content_present("demo/preview/v9-none")


def test_a_bundle_without_an_index_is_not_unpacked():
    store = make_store()
    with pytest.raises(DeployError):
        store.deploy("demo", PREVIEW, 1, "ab" * 32, zipped({"a.js": b"1"}))
    assert store._s3.objects == {}


def test_unknown_files_are_served_as_downloads_not_pages():
    assert content_type("x.unknownext") == "application/octet-stream"
    assert content_type("noext") == "application/octet-stream"


def test_pruning_keeps_what_it_is_told_and_only_touches_that_environment():
    store = make_store()
    old = store.deploy("demo", PRODUCTION, 1, "aa" * 32, zipped({"index.html": b"1"}))
    keep = store.deploy("demo", PRODUCTION, 2, "bb" * 32, zipped({"index.html": b"2"}))
    preview = store.deploy("demo", PREVIEW, 1, "aa" * 32, zipped({"index.html": b"1"}))
    other = store.deploy("demo2", PRODUCTION, 1, "aa" * 32, zipped({"index.html": b"1"}))
    store.prune("demo", PRODUCTION, [keep])
    assert not store.content_present(old)
    assert store.content_present(keep) and store.content_present(preview) and store.content_present(other)


# ── pointer ──────────────────────────────────────────────────────────────────
def test_the_pointer_is_what_a_host_serves():
    store = make_store()
    assert store.pointer("demo", PRODUCTION) is None
    store.point("demo", PRODUCTION, "demo/production/v1-x")
    store.point("demo", PREVIEW, "demo/preview/v2-y")
    assert store.pointer("demo", PRODUCTION) == "demo/production/v1-x"
    assert sorted(store.labels()) == ["demo", "demo--preview"]
    store.unpoint("demo", PRODUCTION)
    store.unpoint("demo", PRODUCTION)      # already gone is fine
    assert store.pointer("demo", PRODUCTION) is None


def test_a_write_that_lost_the_race_is_tried_again():
    store = make_store()
    kvs, real = store._kvs, store._kvs.put_key
    attempts = []

    def racing(KvsARN, IfMatch, Key, Value):
        attempts.append(IfMatch)
        if len(attempts) == 1:
            kvs.etag += 1           # another task wrote in between
        return real(KvsARN, IfMatch, Key, Value)

    kvs.put_key = racing
    store.point("demo", PRODUCTION, "p")
    assert len(attempts) == 2 and store.pointer("demo", PRODUCTION) == "p"


def test_a_denied_write_is_not_retried():
    store = make_store()

    def denied(**_):
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "no"}}, "PutKey")

    store._kvs.put_key = denied
    with pytest.raises(ClientError):
        store.point("demo", PRODUCTION, "p")


def test_deleting_an_app_takes_both_hosts_down_and_removes_its_content_only():
    store = make_store()
    mine = store.deploy("demo", PRODUCTION, 1, "aa" * 32, zipped({"index.html": b"1"}))
    theirs = store.deploy("demo2", PRODUCTION, 1, "aa" * 32, zipped({"index.html": b"1"}))
    store.point("demo", PRODUCTION, mine)
    store.point("demo2", PRODUCTION, theirs)
    store.delete_app("demo")
    assert store.labels() == ["demo2"]
    assert not store.content_present(mine) and store.content_present(theirs)


# ── proof ────────────────────────────────────────────────────────────────────
def test_one_matching_answer_is_not_enough_while_edges_disagree():
    import hashlib
    answers = iter([(200, b"new"), (200, b"old"), (200, b"new"), (200, b"new"), (200, b"new")])
    store = make_store(fetch=lambda url, cookie="": next(answers), verify_seconds=60)
    assert store.serves(HOST, hashlib.sha256(b"new").hexdigest()) == (True, "")
    assert next(answers, None) is None     # all five were needed


def test_a_host_that_never_switches_is_reported():
    import hashlib
    store = make_store(fetch=lambda url, cookie="": (200, b"old"))
    ok, detail = store.serves(HOST, hashlib.sha256(b"new").hexdigest())
    assert not ok and "이전" in detail


def test_a_page_that_opens_without_cookies_is_a_failure():
    assert make_store(fetch=lambda url, cookie="": (403, b"")).closed_to_strangers(HOST)[0]
    assert not make_store(fetch=lambda url, cookie="": (200, b"x")).closed_to_strangers(HOST)[0]

    def broken(url, cookie=""):
        raise OSError("no route")
    assert not make_store(fetch=broken).closed_to_strangers(HOST)[0]     # unknown is not closed


def test_the_whole_page_is_read_however_large_a_bundle_may_make_it():
    """A page over 1 MB was cut short, so its hash never matched what was
    published and a good deployment was reported as the old content."""
    import http.server
    import threading

    from services.app_bundle_service import MAX_FILE_BYTES

    page = b"x" * MAX_FILE_BYTES

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, body = app_site_store._http_get(f"http://127.0.0.1:{server.server_port}/")
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200 and body == page
