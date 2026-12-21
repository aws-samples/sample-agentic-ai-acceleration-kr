# Compose probe agent: docker:dind (dockerd, docker CLI, compose and buildx plugins) + python3 + the stack under test.
# Build context: the repository root (so app/ and compose/ are inside it).
FROM public.ecr.aws/docker/library/docker:29.1.1-dind
# tini as PID 1: reaps the processes dockerd's shims leave behind (docker run --init does the same).
RUN apk add --no-cache python3 tini
COPY app/build.gradle.kts app/settings.gradle.kts /opt/lab/app/
COPY app/src /opt/lab/app/src
COPY compose /opt/lab/compose
COPY agent/agent.py /opt/agent/agent.py
EXPOSE 8080
ENTRYPOINT ["/sbin/tini", "--", "python3", "/opt/agent/agent.py"]
