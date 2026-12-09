# Probe image for Runtime Instances: the Gradle builder image (JDK 17 + Android SDK) plus the sample app and agent.py.
# Runs as root so it can write the capacity-provider volume mounted at /mnt/work.
ARG BASE
FROM ${BASE}
COPY android-sample /opt/cwe/android-sample
COPY agent.py /opt/cwe/agent.py
USER 0:0
EXPOSE 8080
CMD ["python3", "/opt/cwe/agent.py"]
