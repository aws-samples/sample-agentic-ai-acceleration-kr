# Container for Amazon Bedrock AgentCore Runtime (requires linux/arm64).
#
#   docker buildx build --platform linux/arm64 \
#     --build-arg SPEC=datasets/anycompany-ops/graph.yaml -t kg-agent:latest .
#
# Only the graph SPEC is baked in — the data lives in the graph. Connection
# settings (NEPTUNE_ENDPOINT, AWS_REGION, LLM_MODEL_ID, ...) are runtime
# environment variables; AWS credentials come from the runtime's execution role.
FROM --platform=linux/arm64 public.ecr.aws/docker/library/python:3.12-slim

WORKDIR /app
# DOCKER_CONTAINER=1 makes BedrockAgentCoreApp bind 0.0.0.0. Its auto-detection
# looks for /.dockerenv, which Docker creates but containerd-based runtimes
# (Finch, nerdctl) do not — without this the server listens on 127.0.0.1 only.
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DOCKER_CONTAINER=1

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY kgagent/ kgagent/
COPY agentcore_app.py .

ARG SPEC=datasets/anycompany-ops/graph.yaml
COPY ${SPEC} /app/graph.yaml
ENV GRAPH_SPEC=/app/graph.yaml

RUN useradd --create-home --uid 10001 agent
USER agent

EXPOSE 8080
CMD ["python", "agentcore_app.py"]
