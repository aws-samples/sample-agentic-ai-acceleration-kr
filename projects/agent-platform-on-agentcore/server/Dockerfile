# syntax=docker/dockerfile:1.14
# The API and AgentCore build from separate Docker contexts. Both use Ubuntu's
# signed LTS packages and keep a dpkg inventory alongside Chisel's file manifest.
FROM --platform=$BUILDPLATFORM golang:1.26-bookworm AS rootfs
ARG TARGETARCH
RUN go install github.com/canonical/chisel/cmd/chisel@v1.5.1
RUN apt-get update && apt-get install -y --no-install-recommends file && rm -rf /var/lib/apt/lists/*
ADD --chmod=755 --checksum=sha256:6186db1e6a9cfb157e3a256a1eff26ba144096b02d4249eba9ac5d6681a646b9 https://raw.githubusercontent.com/canonical/rocks-toolbox/756bea37166f5ae224e5b3f6bfbfb00ad367c865/chisel-wrapper /usr/local/bin/chisel-wrapper
RUN mkdir -p /rootfs/var/lib/dpkg && chisel-wrapper --generate-dpkg-status /rootfs/var/lib/dpkg/status -- \
        --release ubuntu-24.04 --arch "$TARGETARCH" --root /rootfs \
        python3_standard ca-certificates_data tzdata_zoneinfo base-files_release-info \
        base-files_chisel base-files_tmp netbase_config libstdc++6_libs libatomic1_libs

# The wrapper emits Debian control records. Record installation status and
# require the vendor security updates for Python's HTTP parser and Expat.
RUN sed -i '/^Package: /a Status: install ok installed' /rootfs/var/lib/dpkg/status \
    && dpkg --compare-versions "$(dpkg-query --admindir=/rootfs/var/lib/dpkg -W -f='${Version}' libpython3.12-stdlib)" ge '3.12.3-1ubuntu0.19' \
    && dpkg --compare-versions "$(dpkg-query --admindir=/rootfs/var/lib/dpkg -W -f='${Version}' libexpat1)" ge '2.6.1-2ubuntu0.9' \
    && install -d -o 65532 -g 65532 /rootfs/home/nonroot \
    && printf 'root:x:0:0::/root:/usr/sbin/nologin\nnonroot:x:65532:65532::/home/nonroot:/usr/sbin/nologin\n' > /rootfs/etc/passwd \
    && printf 'root:x:0:\nnonroot:x:65532:\n' > /rootfs/etc/group

FROM ubuntu:24.04 AS dependencies
WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends python3-pip python3-venv && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN python3 -m venv --without-pip /opt/venv \
    && python3 -m pip --python /opt/venv install --no-compile --no-cache-dir -r requirements.txt \
    && python3 -m pip --python /opt/venv check

# Normalize nested directories with coreutils before copying into the shell-free image.
FROM dependencies AS source
COPY . /app
RUN chmod -R u=rwX,go=rX /app

FROM scratch
COPY --from=rootfs /rootfs /
ENV HOME=/home/nonroot LANG=C.UTF-8 PATH=/opt/venv/bin:/usr/bin:/bin PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=dependencies /opt/venv /opt/venv
COPY --from=source /app /app
USER 65532:65532
ENTRYPOINT []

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
