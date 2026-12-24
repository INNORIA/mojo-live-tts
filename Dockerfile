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
# Chỉ dùng khi INSTALL_ENGINE=1: wheel torch CUDA cho Linux x86_64.
ARG TORCH_VERSION=2.8.0
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cu128

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# ffmpeg: cần cho mp3/opus/aac (wav/flac/pcm không cần).
# libsndfile1: soundfile. libgomp1: torch/CUDA. curl: healthcheck.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libsndfile1 libgomp1 curl ca-certificates \
      gcc g++ libc6-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Engine (submodule fork INNORIA/Mj-OmniVoice). Chỉ cài khi INSTALL_ENGINE=1.
# Đặt trước service để đổi mã app không phải cài lại torch (layer cache).
# Cài torch CUDA trước để pip không kéo bản torch khác; engine pin torch 2.8.0/cu128.
COPY engine ./engine
RUN if [ "${INSTALL_ENGINE}" = "1" ]; then \
      pip install "torch==${TORCH_VERSION}" "torchaudio==${TORCH_VERSION}" \
        --index-url "${TORCH_INDEX_URL}"; \
    fi
RUN if [ "${INSTALL_ENGINE}" = "1" ]; then pip install ./engine; fi

# Service. ROOT_DIR của app = /app, nên templates/, static/, docs/, llms.txt,
# AGENTS.md phải nằm cạnh app/.
COPY pyproject.toml README.md ./
COPY app ./app
COPY templates ./templates
COPY static ./static
COPY docs ./docs
COPY llms.txt AGENTS.md ./
RUN pip install --upgrade pip && pip install .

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
