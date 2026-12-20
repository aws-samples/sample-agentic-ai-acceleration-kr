"""Exclusive org writes that also mutate a service without fencing tokens.

A deadline alone cannot fence a paused thread from issuing a later Cognito or
Cedar call. An ECS writer can be replaced only after its task has stopped.
"""
import os
import time
from threading import Lock
from contextlib import contextmanager
from functools import lru_cache
from uuid import uuid4

import boto3
import httpx

from core.config import AWS_REGION

STATE_PK = "GOVERNANCE"
_PROCESS = uuid4().hex
_active = set()
_active_lock = Lock()


class GovernanceBusy(RuntimeError):
    pass


@lru_cache(maxsize=1)
def _task():
    uri = os.getenv("ECS_CONTAINER_METADATA_URI_V4")
    if not uri:
        return {}
    response = httpx.get(f"{uri}/task", timeout=3)
    response.raise_for_status()
    data = response.json()
    return {"cluster": data["Cluster"], "task": data["TaskARN"]}


def _stopped(holder):
    if not holder.get("task"):
        return False
    response = boto3.client("ecs", region_name=AWS_REGION).describe_tasks(
        cluster=holder["cluster"], tasks=[holder["task"]])
    return any(t["taskArn"] == holder["task"] and t["lastStatus"] == "STOPPED"
               for t in response.get("tasks", [])) or any(
        f.get("arn") == holder["task"] and f.get("reason") == "MISSING"
        for f in response.get("failures", []))


def _claim(repo, key, owner):
    if repo.compare_item(STATE_PK, key, None, owner):
        return
    holder = repo.get_item(STATE_PK, key, consistent=True)
    if holder:
        if holder["owner"] == owner["owner"]:
            return  # Our first conditional write committed and its reply was lost.
        with _active_lock:
            abandoned = holder.get("process") == owner["process"] and holder["owner"] not in _active
        if not abandoned and (time.time() - int(holder["started"]) < 120 or not _stopped(holder)):
            raise GovernanceBusy("다른 조직 변경이 진행 중입니다. 잠시 후 다시 시도하세요.")
    expected = {"owner": holder["owner"]} if holder else None
    if not repo.compare_item(STATE_PK, key, expected, owner):
        raise GovernanceBusy("다른 조직 변경이 진행 중입니다. 잠시 후 다시 시도하세요.")


@contextmanager
def exclusive(repo, name):
    key = f"lock#{name}"
    owner = {"owner": uuid4().hex, "process": f"{_PROCESS}:{os.getpid()}", **_task(), "started": int(time.time())}
    with _active_lock:
        _active.add(owner["owner"])
    try:
        _claim(repo, key, owner)
        try:
            yield
        finally:
            repo.compare_item(STATE_PK, key, {"owner": owner["owner"]}, None)
    finally:
        with _active_lock:
            _active.remove(owner["owner"])
