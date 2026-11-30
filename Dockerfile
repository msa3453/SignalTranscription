FROM eclipse-temurin:25-jre-noble

ARG SIGNAL_CLI_VERSION=0.14.9
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    SIGNAL_TRANSCRIBER_DATA_DIR=/data/signal-data \
    SIGNAL_CLI_DIR=/opt/signal-cli \
    HF_HOME=/data/hf-cache

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-pip python3-venv ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml LICENSE README.md ./
COPY signal_transcriber ./signal_transcriber

RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir . \
    && /opt/venv/bin/signal-transcriber setup --version "${SIGNAL_CLI_VERSION}" --dest /opt/signal-cli

ENV PATH="/opt/venv/bin:${PATH}"

VOLUME ["/data"]

ENTRYPOINT ["signal-transcriber"]
CMD ["bot"]
