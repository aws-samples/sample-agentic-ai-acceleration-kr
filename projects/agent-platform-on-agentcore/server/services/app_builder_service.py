"""The app builder: a harness that writes web apps in a workspace of its own.

One harness per deployment, made by an administrator (`ensure`) from an image
and a role Terraform provides (infra/modules/app_builder). After that it is an
ordinary agent: its record is in the registry and people chat with it. What this
service adds is the workspace around each turn.

- Before a turn, `prepare` makes sure the project is there. AgentCore keeps the
  workspace between sessions but resets it after 14 idle days and whenever the
  harness gets a new version, so an empty one is restored from the backup.
- After a turn, `save` commits the changes and copies the history to S3.
- What the agent built is one HTML file. HarnessOutputService collects it as an
  `html` artifact, which the chat already previews, versions and publishes.

The programs run are the image's own (app-builder/bin); the server passes only
a presigned URL and a message, as base64 (services/harness_sandbox_scripts.py).
"""
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

from agents.agentcore_client import AgentCoreClient
from models.harness import ComposeHarnessRequest, HarnessSummary
from services.harness_sandbox_scripts import decode_output, encode_args

logger = logging.getLogger(__name__)

WORKSPACE = "/mnt/workspace"
BUILD_ROOTS = [f"{WORKSPACE}/app/dist"]
BUILD_EXTENSIONS = ["html"]
BACKUP_PREFIX = "app-workspaces"
PROMPT_PATH = Path(__file__).resolve().parents[1] / "data" / "app_builder_prompt.md"

# The workspace tools and nothing that reaches outside it: no gateway, no
# browser, no web_fetch. The role it runs as could not use them either.
ALLOWED_TOOLS = ["shell", "read", "write", "edit", "todo_write", "retrieve_context"]
MAX_ITERATIONS = 150
# None. A harness's Memory holds everyone's conversations with it, and its role
# has to be able to read them; here anyone chatting can have the shell use that
# role. The server sends each turn the person's own conversation instead.
MEMORY = {"disabled": {}}
TURN_SECONDS = 3600

# A restore that has to reinstall added packages is the slow case.
PREPARE_SECONDS = 300
SAVE_SECONDS = 60
ROLE_CACHE_SECONDS = 300


class AppBuilderError(Exception):
    """The administrator's request to make or update the builder cannot be done."""


class WorkspaceUnavailable(Exception):
    """The project could not be made ready, so the turn must not start: an
    agent let loose on an empty folder would have its work saved over the
    backup of the real one."""


class AppBuilderService:
    def __init__(self, *, harness: Any, commands: Any, artifacts: Any, image_uri: str, role_arn: str,
                 name: str = "app_builder",
                 subnets: Optional[List[str]] = None, security_groups: Optional[List[str]] = None,
                 clock=time.monotonic):
        self.harness = harness
        self.commands = commands
        self.artifacts = artifacts
        self.image_uri = image_uri
        self.role_arn = role_arn
        # Terraform decides it: the role names the workload identity after it.
        self.name = name
        self.subnets = subnets or []
        self.security_groups = security_groups or []
        self._clock = clock
        self._roles: Dict[str, Tuple[float, bool]] = {}
        self._ensure_lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.image_uri and self.role_arn and self.artifacts.enabled)

    # ── the harness ──────────────────────────────────────────────────────────
    def find(self) -> Optional[HarnessSummary]:
        for summary in self.harness.list_harnesses():
            if summary.harness_name == self.name and self.is_builder(summary.harness_arn):
                return summary
        return None

    def status(self) -> Dict[str, Any]:
        """What the Apps page shows. `outdated`: the deployment names another
        image than the one the builder runs."""
        if not self.configured:
            return {"configured": False, "harness_arn": None, "status": None, "outdated": False}
        found = self.find()
        return {
            "configured": True,
            "harness_arn": found.harness_arn if found else None,
            "status": found.status if found else None,
            "outdated": bool(found) and self._image_of(found.harness_id) != self.image_uri,
        }

    def ensure(self, admin: Any, before_update: Optional[Callable[[str], None]] = None) -> bool:
        """Create the builder (True), or move the one there is to the
        deployment's current image and prompt (False).

        `before_update` gets the harness id just before an existing builder is
        changed, so the caller can record the edit first; if it raises, nothing
        is changed."""
        if not self.configured:
            raise AppBuilderError("이 배포에는 앱 빌더 이미지가 설정되어 있지 않습니다.")
        with self._ensure_lock:
            found = self.find()
            if found is None:
                self.harness.compose_and_register(self._request(), caller=admin, overrides={
                    "executionRoleArn": self.role_arn,
                    "environmentArtifact": self._artifact(),
                    "environment": self._environment(),
                    "memory": MEMORY,
                })
                return True
            if found.status not in ("READY", "UPDATE_FAILED"):
                raise AppBuilderError("앱 빌더를 준비하는 중입니다. 잠시 후 다시 시도하세요.")
            if before_update is not None:
                before_update(found.harness_id)
            self.harness.control.update_harness(
                harnessId=found.harness_id,
                environmentArtifact={"optionalValue": self._artifact()},
                environment=self._environment(),
                memory={"optionalValue": MEMORY},
                systemPrompt=[{"text": self._prompt()}],
                allowedTools=ALLOWED_TOOLS,
            )
            return False

    def is_builder(self, harness_arn: Optional[str]) -> bool:
        """Whether this harness runs as the builder's role.

        The name only saves the lookup for every other harness: anyone may
        compose one with that name, but the server alone picks the role.
        Raises when the harness cannot be read; "no" would skip the workspace.
        """
        harness_id = (harness_arn or "").rsplit("/", 1)[-1]
        if not self.configured or not harness_id.startswith(f"{self.name}-"):
            return False
        known = self._roles.get(harness_id)
        if known and self._clock() - known[0] < ROLE_CACHE_SECONDS:
            return known[1]
        found = self.harness.control.get_harness(harnessId=harness_id).get("harness") or {}
        answer = found.get("executionRoleArn") == self.role_arn
        self._roles[harness_id] = (self._clock(), answer)
        return answer

    @staticmethod
    def _prompt() -> str:
        return PROMPT_PATH.read_text(encoding="utf-8")

    def _request(self) -> ComposeHarnessRequest:
        return ComposeHarnessRequest(
            name=self.name,
            description="말로 설명하면 업무용 웹 앱을 만들고, 미리보기로 확인하며 고쳐 줍니다.",
            system_prompt=self._prompt(),
            allowed_tools=ALLOWED_TOOLS,
            max_iterations=MAX_ITERATIONS,
            timeout_seconds=TURN_SECONDS,
        )

    def _artifact(self) -> Dict[str, Any]:
        return {"containerConfiguration": {"containerUri": self.image_uri}}

    def _environment(self) -> Dict[str, Any]:
        runtime: Dict[str, Any] = {
            "filesystemConfigurations": [{"sessionStorage": {"mountPath": WORKSPACE}}],
        }
        if self.subnets and self.security_groups:
            runtime["networkConfiguration"] = {
                "networkMode": "VPC",
                "networkModeConfig": {"subnets": self.subnets, "securityGroups": self.security_groups},
            }
        return {"agentCoreRuntimeEnvironment": runtime}

    def _image_of(self, harness_id: str) -> str:
        found = self.harness.control.get_harness(harnessId=harness_id).get("harness") or {}
        return ((found.get("environmentArtifact") or {}).get("containerConfiguration") or {}).get("containerUri", "")

    # ── the workspace around a turn ──────────────────────────────────────────
    @staticmethod
    def _backup_key(thread_id: str) -> str:
        return f"{BACKUP_PREFIX}/{thread_id}/app.bundle"

    def _run(self, harness_arn: str, thread_id: str, program: str, args: Dict[str, Any], seconds: int) -> Dict[str, Any]:
        result = self.commands.run_sync(
            harness_arn, AgentCoreClient._session_id(thread_id),
            f"/bin/bash -c '{program} {encode_args(args)}'", timeout=seconds,
        )
        if not result.ok:
            raise RuntimeError(f"{program} exit={result.exit_code} status={result.status}: "
                               f"{(result.stderr or result.stdout or '')[-300:]}")
        return decode_output(result.stdout)

    def prepare(self, thread_id: str, harness_arn: str) -> str:
        """Make the project ready. "ready", "restored" or "new"."""
        key = self._backup_key(thread_id)
        try:
            args: Dict[str, Any] = {}
            try:
                self.artifacts.s3.head_object(Bucket=self.artifacts.bucket, Key=key)
                args["url"] = self.artifacts.s3.generate_presigned_url(
                    "get_object", Params={"Bucket": self.artifacts.bucket, "Key": key}, ExpiresIn=PREPARE_SECONDS)
            except ClientError as exc:
                # Only "there is none" means a new project. Anything else could
                # be hiding a backup, and starting over would replace it.
                if exc.response.get("Error", {}).get("Code") not in ("404", "NoSuchKey", "NotFound"):
                    raise
            state = self._run(harness_arn, thread_id, "app-setup", args, PREPARE_SECONDS)["state"]
        except Exception as exc:
            logger.error("Workspace of thread %s could not be prepared: %s", thread_id, exc)
            raise WorkspaceUnavailable(
                "앱 작업 공간을 준비하지 못했습니다. 잠시 후 다시 시도해 주세요.") from exc
        if state != "ready":
            logger.info("Workspace of thread %s: %s", thread_id, state)
        return state

    def save(self, thread_id: str, harness_arn: str, message: str) -> bool:
        """Back the project up. Never raises: the workspace itself still holds
        the work, and the next turn saves both."""
        try:
            url = self.artifacts.presign_put(self._backup_key(thread_id))
            return bool(self._run(harness_arn, thread_id, "app-save",
                                  {"url": url, "message": message[:200]}, SAVE_SECONDS)["saved"])
        except Exception as exc:
            logger.warning("Workspace of thread %s was not backed up: %s", thread_id, exc)
            return False
