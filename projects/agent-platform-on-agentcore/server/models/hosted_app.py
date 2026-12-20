"""Hosted apps — static web bundles people built elsewhere and publish here.

The platform record is the authority. What each app host serves is derived
from this record and re-checked against it (AppHostingService.reconcile), and
who may open a host is decided from it each time a browser asks for a pass.
"""
import re
from typing import Any, Dict, List, Optional

from pydantic import BaseModel

# ── Lifecycle ────────────────────────────────────────────────────────────────
# provisioning: an operation holds the app; nothing else may start on it.
# live:         the last operation finished and the hosts were verified.
# error:        the last operation stopped; `error` says where. Retry resumes.
# suspended:    an admin took it down. Nobody can open it until resumed.
# deleting:     the hosts and content are being removed.
STATUS_PROVISIONING = "provisioning"
STATUS_LIVE = "live"
STATUS_ERROR = "error"
STATUS_SUSPENDED = "suspended"
STATUS_DELETING = "deleting"
SETTLED = (STATUS_LIVE, STATUS_ERROR, STATUS_SUSPENDED)

# ── Who the published (production) copy is open to ───────────────────────────
VIS_PRIVATE = "private"  # nobody but the owner and admins
VIS_TEAM = "team"        # members of `team`
VIS_ORG = "org"          # every signed-in person; needs an admin's approval
VISIBILITIES = (VIS_PRIVATE, VIS_TEAM, VIS_ORG)

# The id is the first label of the app's hostname (`<id>.<apps domain>`, and
# `<id>--preview.<apps domain>` for the preview), so it must be a DNS label
# with room for that suffix and must not contain `--` itself.
APP_ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,26}[a-z0-9]$")

# A hostname people are sent as a link: words that make a page look like the
# organisation's own sign-in or admin surface are not available as names.
RESERVED_WORDS = (
    "login", "signin", "logon", "sso", "auth", "oauth", "password",
    "passwd", "account", "verify", "secure", "security", "admin", "support",
    "helpdesk", "billing", "payment", "aws", "amazon", "cognito", "microsoft",
    "entra", "okta", "google", "validate",
)

MAX_VERSIONS_KEPT = 20

THUMB_OK = "ok"
THUMB_FAILED = "failed"
MAX_THUMB_TRIES = 3


def app_id_problem(app_id: str) -> Optional[str]:
    """Why `app_id` cannot be used, or None."""
    if not APP_ID_RE.match(app_id or ""):
        return "이름은 영문 소문자로 시작하고 소문자·숫자·하이픈 3~28자여야 합니다."
    if "--" in app_id:
        return "이름에 하이픈을 연속으로 쓸 수 없습니다."
    tokens = app_id.split("-")
    for word in RESERVED_WORDS:
        if word in tokens or word == app_id.replace("-", ""):
            return f"'{word}' 는 로그인·관리 화면으로 오인될 수 있어 이름에 쓸 수 없습니다."
    return None


class VersionSource(BaseModel):
    """The conversation artifact a version was published from. Filled in from
    the artifact's own record once the uploader was seen to own its thread."""
    artifact_id: str
    artifact_version: int
    thread_id: str
    title: str = ""


def upload_name(filename: str) -> str:
    """The name of the uploaded file as people will read it: no path, no
    control characters, no longer than a line."""
    name = re.split(r"[\\/]", filename or "")[-1]
    return "".join(ch for ch in name if ch.isprintable()).strip()[:200]


class AppVersion(BaseModel):
    n: int
    sha256: str            # of the bundle as stored and deployed (after CSP injection)
    upload_sha256: str     # of the file the person uploaded
    size: int
    files: int
    uploaded_by: str       # sub
    uploaded_by_email: str = ""
    uploaded_at: str
    # What it was made from, for the people who manage the app. Empty on
    # versions older than these fields.
    filename: str = ""
    source: Optional[VersionSource] = None
    warnings: List[str] = []
    external_refs: List[str] = []
    # The picture of its first screen (AppThumbnailer): "" not taken yet,
    # THUMB_OK stored at `thumbs/<app>/v<n>.jpg`, THUMB_FAILED the last try failed.
    thumbnail: str = ""
    # Failed tries so far. Retried on later reconcile passes up to
    # MAX_THUMB_TRIES: a failure is as often the browser service as the page.
    thumbnail_tries: int = 0

    @property
    def wants_thumbnail(self) -> bool:
        return self.thumbnail != THUMB_OK and self.thumbnail_tries < MAX_THUMB_TRIES


class PublishRequest(BaseModel):
    """An owner's request an admin has not decided yet."""
    visibility: str
    team: Optional[str] = None
    version: int
    requested_by: str
    requested_by_email: str = ""
    requested_at: str
    note: str = ""


class HostedApp(BaseModel):
    app_id: str
    title: str = ""
    description: str = ""
    owner_sub: str
    owner_email: str = ""

    status: str = STATUS_PROVISIONING
    # The step the running or failed operation is at, for the UI.
    step: str = ""
    error: Optional[Dict[str, Any]] = None  # {"step", "message", "at"}

    visibility: str = VIS_PRIVATE
    team: Optional[str] = None
    pending: Optional[PublishRequest] = None

    versions: List[AppVersion] = []
    # Intent: what each environment should serve.
    preview_version: Optional[int] = None
    published_version: Optional[int] = None
    # Fact: the version each host was last verified to answer with, and the
    # content prefix it points at.
    served: Dict[str, int] = {}
    deployments: Dict[str, str] = {}

    suspended_by: str = ""
    suspended_at: str = ""
    suspended_reason: str = ""

    # What the last reconcile found different from this record, and when.
    drift: List[Dict[str, Any]] = []
    reconciled_at: str = ""
    revocation_pending: bool = False
    deletion_id: str = ""

    # Optimistic lock: every write names the revision it read.
    rev: int = 0
    created_at: str = ""
    updated_at: str = ""

    @property
    def is_suspended(self) -> bool:
        return bool(self.suspended_at)

    def version(self, n: Optional[int]) -> Optional[AppVersion]:
        for v in self.versions:
            if v.n == n:
                return v
        return None

    @property
    def latest_version(self) -> int:
        return max((v.n for v in self.versions), default=0)


class BundleReport(BaseModel):
    """What validating an upload found. `errors` non-empty = refused."""
    ok: bool
    errors: List[str] = []
    warnings: List[str] = []
    files: int = 0
    size: int = 0
    html_files: int = 0
    external_refs: List[str] = []
    wrapper_stripped: Optional[str] = None
    # From index.html's <title> and <meta name="description">, so the form can
    # fill in what the page already says about itself.
    page_title: str = ""
    page_description: str = ""


class PublishBody(BaseModel):
    visibility: str
    team: Optional[str] = None
    version: Optional[int] = None
    note: str = ""


class ReasonBody(BaseModel):
    reason: str = ""
