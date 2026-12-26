FROM linuxserver/ffmpeg:version-9.1-cli@sha256:03edd818f750c2b144872eac9de11396efec9502fecebe4ad3491c84382dd07d

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["python3", "-u", "/app/media_worker.py"]
CMD []
