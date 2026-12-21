# AWS Emulator image. The user guide's Dockerfile installs the RPM in place, which leaves the 220 MB RPM in its own
# layer; this multi-stage version copies only the installed emulator onto the minimal base. The emulator binary links
# against libc only. EMU_RPM_ARCH: x86_64 or aarch64 (TARGETARCH picks it in a multi-platform build).
FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal AS rpm
ARG TARGETARCH
ARG EMU_RPM_ARCH
ARG EMU_CHANNEL=LTS/latest
RUN arch="${EMU_RPM_ARCH:-$([ "$TARGETARCH" = arm64 ] && echo aarch64 || echo x86_64)}" \
    && curl -fsSLo /tmp/aws-emulator.rpm "https://downloads.aws.com/aws-emulator/packages/aws-emulator/${EMU_CHANNEL}/aws-emulator-${arch}.rpm" \
    && rpm -i /tmp/aws-emulator.rpm && rm /tmp/aws-emulator.rpm

FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal
COPY --from=rpm /opt/aws-emulator /opt/aws-emulator
RUN ln -s /opt/aws-emulator/bin/aws-emulator /usr/bin/aws-emulator && mkdir -p /emu && chown 1000 /emu
USER 1000
ENV HOME=/emu
ENTRYPOINT ["aws-emulator"]
