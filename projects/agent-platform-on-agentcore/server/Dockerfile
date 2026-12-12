FROM python:3.13-slim
WORKDIR /app

ENV PYTHONUNBUFFERED=1

# libatomic1: the Node driver Playwright ships (app thumbnails) links against it,
# and the slim image does not have it; without it the driver dies on start with
# "Connection closed while reading from the driver".
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Not root: a bug in the server (or a dependency) then cannot rewrite the code
# it runs or the system around it. The app writes nothing to its own tree.
RUN useradd --system --uid 10001 --create-home app
USER app

EXPOSE 8000
# --timeout-graceful-shutdown: uvicorn sends the lifespan shutdown (which cancels
# in-flight chat runs so their threads end `interrupted`, see run_broker.py) only
# after open connections close. An SSE subscriber never closes on its own, and
# ECS SIGKILLs after 30s — so without a bound a watched run would leave every
# run stuck on `busy`.
#
# --timeout-keep-alive: the web proxy (Node's fetch, undici) keeps connections to
# this server open and reuses them. uvicorn's 5 s default closed them from this
# side while the proxy was about to send on them, and under load the proxy's
# fetch failed with "other side closed" — a 500 to the browser for a request
# that never reached here (bst load test, 2026-10-18). The server must outlive
# the client's idle timeout, so the client is always the one that closes.
CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "10", "--timeout-keep-alive", "65"]
