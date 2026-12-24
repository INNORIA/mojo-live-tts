# syntax=docker/dockerfile:1
# Mojo TTS image.
#
# Build nhẹ (mặc định, không cài engine/torch — dùng MOJO_ENGINE=fake):
#   docker build -t mojo-tts:1.0.0 .
# Build kèm engine OmniVoice thật (kéo torch/transformers, build lâu, image lớn):
#   docker build --build-arg INSTALL_ENGINE=1 -t mojo-tts:1.0.0-engine .
#
# Với GPU NVIDIA, dùng base image CUDA và cài torch CUDA trước khi build engine
# (xem docs/DEPLOYMENT.md):
#   FROM nvidia/cuda:12.4.1-runtime-ubuntu22.04
# hoặc cài torch theo engine/README.md trong bước INSTALL_ENGINE.

FROM python:3.11-slim AS runtime

ARG INSTALL_ENGINE=0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# ffmpeg: cần cho mp3/opus/aac (wav/flac/pcm không cần).
# libsndfile1: soundfile. curl: healthcheck.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libsndfile1 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Cài service trước để tận dụng cache layer. ROOT_DIR của app = /app, nên
# templates/, static/, docs/, llms.txt, AGENTS.md phải nằm cạnh app/.
COPY pyproject.toml README.md ./
COPY app ./app
COPY templates ./templates
COPY static ./static
COPY docs ./docs
COPY llms.txt AGENTS.md ./
RUN pip install --upgrade pip && pip install .

# Engine (submodule fork INNORIA/Mj-OmniVoice). Chỉ cài khi INSTALL_ENGINE=1.
# Luôn copy để image giữ đúng mã nguồn engine đã pin; nếu không cài thì
# MOJO_ENGINE=omnivoice sẽ báo engine_unavailable.
COPY engine ./engine
RUN if [ "${INSTALL_ENGINE}" = "1" ]; then pip install ./engine; fi

RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin mojo \
    && mkdir -p /data \
    && chown -R mojo:mojo /data /app

USER mojo

ENV MOJO_DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8000

VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/healthz" || exit 1

CMD ["sh", "-c", "exec python -m uvicorn app.main:app --host \"${HOST}\" --port \"${PORT}\" --proxy-headers --forwarded-allow-ips=\"${FORWARDED_ALLOW_IPS:-127.0.0.1}\""]
