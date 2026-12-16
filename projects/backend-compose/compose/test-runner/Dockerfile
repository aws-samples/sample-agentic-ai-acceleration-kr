# Test runner: the Gradle image the stack uses, with this project's dependencies already in the Gradle user home.
# Build context: the repository root. The compose volume mounted at /home/gradle/.gradle starts from this content.
FROM public.ecr.aws/docker/library/gradle:8.14.3-jdk17
USER gradle
COPY --chown=gradle:gradle app/build.gradle.kts app/settings.gradle.kts /tmp/warm/
COPY --chown=gradle:gradle app/src /tmp/warm/src
RUN cd /tmp/warm && gradle --no-daemon --console=plain warmCache && rm -rf /tmp/warm
