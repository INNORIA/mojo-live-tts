# Mojo AI (Mojo TTS · ASR · LLM)

Nền tảng hội thoại robot độ trễ thấp, tự vận hành trên một GPU: **TTS OmniVoice** (có streaming
audio theo từng câu), **ASR Cohere Transcribe 2.0** và **LLM Qwen3 AWQ** (hoặc LLM ngoài
OpenAI-compatible), dùng chung một API key, một bảng usage và ba hạn mức tháng riêng biệt.
Có web admin quản trị key/model & giám sát, và web studio cho người dùng cuối chỉ cần nhập API
key được cấp. Các endpoint v1 giữ tương thích ngược với bản Mojo TTS trước đây.

- Engine: fork [`INNORIA/Mj-OmniVoice`](https://github.com/INNORIA/Mj-OmniVoice) (từ
  [`k2-fsa/OmniVoice`](https://github.com/k2-fsa/OmniVoice)), tích hợp qua submodule `engine/`.
- Catalog giọng: đồng bộ từ `https://s3.iz.io.vn/voice-data/voices.json` (2.689 giọng nguồn),
  trong đó **200 giọng được công bố** qua `MOJO_VOICE_PUBLISH_FILE` (5 featured đứng đầu, đổi
  không cần sửa code/restart); nghe thử, tìm kiếm/lọc, dùng giọng catalog làm reference để **clone**.
  Khi bật `MOJO_VOICE_ALLOW_UNPUBLISHED_ID=1`, client biết `voice_id` từ voice DB vẫn có thể gọi
  TTS với ID đó (đủ auth/quota/audit), còn `/v1/voices*` giữ nguyên 200 giọng công bố.
- API chuẩn OpenAI: `GET /v1/models` (3 model TTS/ASR/LLM), `POST /v1/audio/speech`,
  `POST /v1/audio/transcriptions`, `POST /v1/chat/completions` (JSON/SSE); dùng chung
  `base_url` + một API key cho OpenAI SDK, alias phổ biến (`tts-1`, `whisper-1`, `gpt-4o-mini`, …)
  được ánh xạ sang model GPU thực tế, lỗi theo envelope `{"error":{...}}`.
- 3 chế độ tạo giọng: `auto` (giọng tự động), `design` (mô tả giọng bằng `instruct`),
  `clone` (theo `voice_id` trong catalog).
- Định dạng đầu ra: `mp3` (mặc định), `wav`, `flac`, `opus`, `aac`, `pcm` 24 kHz mono.
- Ba đơn vị dịch vụ tính quota riêng: **TTS** = ký tự văn bản, **ASR** = giây audio, **LLM** =
  input + output token. Một API key `mjk_...` dùng cho cả ba, có rate limit chung, idempotency
  và audit log.
- Bảo mật: admin đăng nhập user/password (cookie ký HMAC + CSRF); API key `mjk_...` chỉ hiển thị
  một lần, DB lưu SHA-256; user web đăng nhập bằng API key.
- Admin đổi model ASR/LLM, GPU utilization, số bước TTS mặc định và chế độ LLM ngoài ngay trên
  giao diện **Hệ thống & Engine**; model local được áp dụng qua GitHub Actions `workflow_dispatch`.
- Tài liệu cho Agent: [`AGENTS.md`](AGENTS.md), [`llms.txt`](llms.txt),
  [`docs/AGENT_GUIDE.md`](docs/AGENT_GUIDE.md), OpenAPI `/openapi.json`, Swagger UI `/docs`,
  và các route tiện dụng `/agent-guide.md`, `/AGENTS.md`, `/llms.txt` trên server.

> Hợp đồng kỹ thuật chi tiết: [`docs/SPEC.md`](docs/SPEC.md). Hướng dẫn triển khai:
> [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md). Quy trình đồng bộ upstream: [`docs/UPSTREAM.md`](docs/UPSTREAM.md).

## 1. Tính năng chính

| Khu vực | Nội dung |
|---|---|
| API `/v1` | models (`GET /v1/models`, `/v1/models/{id}` cho 3 dịch vụ), voices (search/facets/detail/sample), `POST /v1/tts`, `POST /v1/tts/stream` (NDJSON/SSE), `POST /v1/audio/speech`, `POST /v1/audio/transcriptions` (ASR), `POST /v1/chat/completions` (LLM, JSON/SSE), `GET /v1/me`, usage summary/requests/audio |
| Admin web `/admin` | Dashboard KPI theo cả 3 dịch vụ (request, ký tự, giây ASR, token LLM, tỉ lệ thành công, latency), biểu đồ theo ngày, top giọng/key, lỗi gần đây, quản lý API key & hạn mức riêng từng dịch vụ, cấu hình ASR/LLM/số bước TTS + triển khai model, request & tải audio, catalog giọng + sync, audit log, playground TTS |
| User web `/` | Đăng nhập bằng API key, studio tạo giọng (auto/design/clone), nghe/tải audio, xem quota, rate limit, lịch sử request của chính key |
| Vận hành | `/healthz`, `/readyz`, `/metrics` (Prometheus, token bảo vệ), log JSON tùy chọn, dọn audio quá hạn, đồng bộ catalog định kỳ, Dockerfile + unified compose (TTS + ASR + LLM trên cùng GPU) |
| Kiểm thử | pytest với engine `fake` (không cần GPU): 86 test cho auth, key lifecycle, TTS, streaming, ASR/LLM metering & model aliases, runtime config, quota, rate limit, idempotency, voices, admin, user, vận hành |
| CI/CD | GitHub Actions: `CI` chạy pytest mỗi push/PR; `Deploy to production` build image CUDA + OmniVoice, push GHCR, SSH deploy và chờ `/readyz`; `workflow_dispatch` với `deploy_units=true` tạo lại riêng `mojo-asr`/`mojo-llm` khi đổi model |

## 2. Cài đặt nhanh

Yêu cầu: Python 3.11+, `ffmpeg` (cho `mp3`/`opus`/`aac`; `wav`/`flac`/`pcm` không cần).

```bash
# 1) Lấy code kèm submodule engine
git clone --recurse-submodules https://github.com/INNORIA/mojo-live-tts.git mojo-live-tts
cd mojo-live-tts
# Nếu đã clone không kèm submodule:
git submodule update --init --recursive

# 2) Tạo venv và cài package + dev deps
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 3) Chạy thử ngay với engine fake + .env tự sinh (hot reload)
./scripts/dev.sh
# Hoặc với engine thật (cần cài thêm engine: pip install -e ./engine; sẽ tải model)
MOJO_ENGINE=omnivoice ./scripts/dev.sh
```

Mở:
- Studio người dùng: <http://127.0.0.1:8000/>
- Admin: <http://127.0.0.1:8000/admin> (mật khẩu admin in ra khi `scripts/dev.sh` sinh `.env`)
- Swagger UI: <http://127.0.0.1:8000/docs>

### Engine thật (OmniVoice)

Engine nằm trong submodule `engine/` và kéo theo `torch`, `transformers`… (vài GB). Trên máy
có GPU NVIDIA, cài torch bản CUDA trước (xem `engine/README.md`), trên Apple Silicon dùng MPS:

```bash
pip install -e ./engine
# Lần đầu sẽ tải model k2-fsa/OmniVoice (và Whisper ASR nếu MOJO_OMNIVOICE_ENABLE_ASR=1)
MOJO_ENGINE=omnivoice MOJO_OMNIVOICE_DEVICE=mps MOJO_OMNIVOICE_ENABLE_ASR=false ./scripts/dev.sh
```

ASR Whisper bên trong engine mặc định tắt (`MOJO_OMNIVOICE_ENABLE_ASR=0`) để tiết kiệm VRAM;
khi cần transcript cho giọng catalog thiếu `sample.text`, dịch vụ dùng internal Cohere ASR
(`MOJO_ASR_BASE_URL`). Có thể bật lại Whisper bằng `MOJO_OMNIVOICE_ENABLE_ASR=1` (tốn thêm
VRAM). Trong production, khởi động tự prewarm `VoiceClonePrompt` cho các giọng liệt kê ở
`MOJO_PREWARM_VOICE_IDS` để xoá độ trễ lạnh (~0,5–1 s) của lần dùng đầu tiên.

Kiểm tra nhanh:

```bash
curl -s http://127.0.0.1:8000/readyz
# {"status":"ready",...,"checks":{"database":"ok","engine":"ready","catalog":"ok (2689)"}}
```

### Quy trình dùng cơ bản

1. Vào `/admin`, đăng nhập bằng `MOJO_ADMIN_USERNAME` / `MOJO_ADMIN_PASSWORD`.
2. Mục **API keys** → tạo key (đặt tên, hạn dùng, rate limit RPM, hạn mức tháng riêng cho
   TTS ký tự / ASR giây / LLM token) → copy `api_key` (`mjk_...`) ngay vì chỉ hiển thị một lần.
3. Gọi API:

```bash
export MOJO_KEY="mjk_..."
curl -s -X POST http://127.0.0.1:8000/v1/tts \
  -H "Authorization: Bearer $MOJO_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-0001" \
  -d '{"text":"Xin chào, đây là Mojo TTS.","voice_id":"000ed103-4f38-56bf-a455-76e33ca09484","language":"vi","response_format":"mp3"}' \
  -o hello.mp3 -D -
```

4. Hoặc vào `/` (studio), dán API key để tạo giọng bằng giao diện.

Chi tiết API, chọn giọng, xử lý lỗi và best practices cho Agent: [`docs/AGENT_GUIDE.md`](docs/AGENT_GUIDE.md).

## 3. Cấu hình

Toàn bộ qua biến môi trường (hoặc file `.env` ở thư mục gốc; biến đã export được ưu tiên).
Danh sách đầy đủ có chú thích trong [`.env.example`](.env.example).

| Nhóm | Biến chính |
|---|---|
| Cơ bản | `MOJO_ENV` (`development`/`production`), `MOJO_LOG_LEVEL`, `MOJO_LOG_JSON` |
| Bảo mật | `MOJO_ADMIN_USERNAME`, `MOJO_ADMIN_PASSWORD` (bắt buộc, ≥ 8 ký tự), `MOJO_SECRET_KEY` (bắt buộc ở production, ≥ 32 ký tự), `MOJO_SESSION_TTL_HOURS`, `MOJO_COOKIE_SECURE`, `MOJO_TRUST_PROXY` |
| Lưu trữ | `MOJO_DATA_DIR` (mặc định `./data`; SQLite `mojo.db`, audio, cache catalog, prompt cache), `MOJO_DATABASE_URL`, `MOJO_AUDIO_RETENTION_DAYS` (mặc định 14, `0` = giữ mãi), `MOJO_CLEANUP_INTERVAL_SECONDS` |
| Engine | `MOJO_ENGINE` (`omnivoice`/`fake`), `MOJO_OMNIVOICE_MODEL`, `MOJO_OMNIVOICE_DEVICE` (`auto`/`cuda`/`mps`/`cpu`), `MOJO_OMNIVOICE_DTYPE`, `MOJO_OMNIVOICE_ENABLE_ASR` (mặc định `0`), `MOJO_OMNIVOICE_ASR_MODEL`, `MOJO_DEFAULT_NUM_STEP`, `MOJO_DEFAULT_SPEED`, `MOJO_PREWARM_VOICE_IDS`, `MOJO_FAKE_ENGINE_DELAY_MS`, `MOJO_TTS_QUEUE_TIMEOUT_SECONDS`, `MOJO_FFMPEG_BIN` |
| ASR / LLM | `MOJO_ASR_BASE_URL` (`http://mojo-asr:8002/v1`), `MOJO_ASR_MODEL` (`cohere`, served alias), `MOJO_ASR_HF_MODEL` (HF id cho compose), `MOJO_ASR_MAX_FILE_BYTES`, `MOJO_LLM_BASE_URL` (`http://mojo-llm:8000/v1`), `MOJO_LLM_MODEL`, `MOJO_INTERNAL_AI_KEY`, `MOJO_AI_TIMEOUT_SECONDS`, `MOJO_DEPLOY_GITHUB_TOKEN`, `MOJO_DEPLOY_GITHUB_REPO`, `MOJO_DEPLOY_GITHUB_WORKFLOW` |
| Catalog | `MOJO_VOICE_DATA_URL`, `MOJO_VOICE_SYNC_INTERVAL_SECONDS` (≥ 30, mặc định 21600), `MOJO_VOICE_SYNC_ON_STARTUP`, `MOJO_VOICE_FETCH_TIMEOUT_SECONDS`, `MOJO_VOICE_PUBLISH_FILE` (manifest giọng publish + 5 giọng featured đầu bảng, hot-reload), `MOJO_DEFAULT_VOICE_ID` (ghi đè giọng mặc định), `MOJO_VOICE_ALLOW_UNPUBLISHED_ID` (opt-in cho phép TTS theo `voice_id` ngoài manifest, mặc định `0`) |
| Giới hạn API | `MOJO_MAX_TEXT_CHARS` (100..50000, mặc định 5000), `MOJO_DEFAULT_FORMAT`, `MOJO_DEFAULT_RATE_LIMIT_RPM`, `MOJO_DEFAULT_MONTHLY_CHAR_LIMIT`, `MOJO_DEFAULT_MONTHLY_ASR_SECONDS_LIMIT`, `MOJO_DEFAULT_MONTHLY_LLM_TOKENS_LIMIT`, `MOJO_MAX_BODY_BYTES`, `MOJO_CORS_ORIGINS` |
| Vận hành | `MOJO_METRICS_TOKEN`, `MOJO_ENABLE_DOCS`, `MOJO_PUBLIC_BASE_URL`, `HOST`, `PORT`, `WEB_CONCURRENCY` |

Lưu ý production (`MOJO_ENV=production`): bắt buộc đặt `MOJO_ADMIN_PASSWORD` (≥ 8 ký tự) và
`MOJO_SECRET_KEY` (≥ 32 ký tự), nên đặt `MOJO_COOKIE_SECURE=1` khi chạy sau HTTPS.

## 4. Chạy & kiểm thử

```bash
make test          # toàn bộ pytest (engine fake, không cần GPU/model)
make test-fast     # dừng ở lỗi đầu tiên
make dev           # dev server (hot reload, tự sinh .env)
make run           # production server (uvicorn không reload)
make clean         # dọn cache Python/test
```

Chạy production thủ công:

```bash
MOJO_ENV=production \
MOJO_ADMIN_PASSWORD='...' MOJO_SECRET_KEY='...' \
MOJO_ENGINE=omnivoice HOST=0.0.0.0 PORT=8000 \
./scripts/run.sh
```

> Mojo TTS giữ một engine trong tiến trình (worker tuần tự để bảo vệ VRAM). Không nên đặt
> `WEB_CONCURRENCY > 1` trừ khi có đủ VRAM/RAM cho nhiều bản sao model. Muốn scale ngang, chạy
> nhiều instance sau load balancer với chung volume `MOJO_DATA_DIR` (hoặc ít nhất là DB chung).

Docker: xem [`Dockerfile`](Dockerfile), [`docker-compose.yml`](docker-compose.yml) và
[`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md).

## 4b. CI/CD (GitHub Actions → GHCR → server GPU)

- Workflow `.github/workflows/ci.yml`: chạy `python -m pytest tests/ -q` (engine fake, không
  cần GPU) trên mọi push `main` và pull request.
- Workflow `.github/workflows/deploy.yml`: mỗi push `main` (hoặc `workflow_dispatch`) build
  image CUDA + engine OmniVoice, push `ghcr.io/innoria/mojo-live-tts:{latest,sha-<12>}`, rồi
  SSH vào server, copy `deploy/docker-compose.prod.yml`, pull và restart, chờ `/readyz` tối đa
  10 phút, dọn image cũ.
- Secrets cần đặt trong repo (`Settings → Secrets and variables → Actions`):
  `DEPLOY_SSH_KEY` (private key ed25519), `DEPLOY_HOST`, `DEPLOY_USER`. Để admin đổi model
  local từ web, đặt thêm `MOJO_DEPLOY_GITHUB_TOKEN` trong `.env` trên server (PAT với quyền
  `Actions: write` trên repo này).
- Server cần thư mục `/opt/mojo-live-tts` (user deploy sở hữu) với `.env`
  (xem [`deploy/`](deploy/) và `docs/DEPLOYMENT.md` mục 4b).

## 5. Cấu trúc dự án

```
app/
  main.py            # app factory, middleware, lifespan, /healthz /readyz /metrics /docs /llms.txt
  config.py          # Settings từ biến môi trường MOJO_*
  db.py              # SQLAlchemy async models: api_keys, tts_requests, idempotency_keys, voices, runtime_config, ...
  schemas.py         # Pydantic request/response (TTSRequestIn, OpenAISpeechIn, KeyCreateIn, ...)
  errors.py          # error envelope thống nhất + exception handlers
  security.py        # API key, HMAC session cookie, CSRF, rate limiter, login throttle
  deps.py            # require_admin / require_user / require_bearer, audit helper
  voices.py          # catalog sync, search, sample cache, serialize_voice
  engine.py          # EngineManager (OmniVoice thật hoặc FakeEngine) + single-worker queue
  tts.py             # orchestration TTS: idempotency, quota, rate limit, synthesize, stream_frames
  units.py           # ASR / LLM proxy + rate limit, quota riêng, metering
  audio.py           # encode wav/flac/mp3/opus/aac/pcm + probe duration audio upload
  usage.py           # usage aggregation, quota snapshot, request serialization
  prewarm.py         # prebuild VoiceClonePrompt lúc khởi động
  runtimeconfig.py   # cấu hình ASR/LLM/step lưu DB + GitHub workflow_dispatch
  services.py        # Services container (db, catalog, engine, limiter, tts, units)
  routers/
    public.py        # /v1/models, /v1/voices, /v1/tts, /v1/tts/stream, /v1/audio/*, /v1/chat/completions, /v1/me, /v1/usage/*
    admin.py         # /api/admin/*
    user.py          # /api/user/*
    _shared.py       # query/serve request audio dùng chung
  timeutil.py        # UTC helpers
engine/              # git submodule: fork INNORIA/Mj-OmniVoice (omnivoice/serving)
templates/           # user.html, admin.html (Jinja2, render phía server)
static/              # app.css, common.js, user.js, admin.js, favicon.svg
tests/               # pytest (fake engine, httpx ASGI client)
docs/                # SPEC.md, AGENT_GUIDE.md, DEPLOYMENT.md, UPSTREAM.md
scripts/             # dev.sh, run.sh
```

## 6. Fork OmniVoice & đồng bộ upstream

- Fork: <https://github.com/INNORIA/Mj-OmniVoice> — nhánh `master` là bản sao upstream chỉ
  fast-forward; nhánh `mojo/main` chứa lớp tích hợp nhỏ `omnivoice/serving/` (load model,
  prompt cache, ASR tùy chọn, wrapper `synthesize`) và workflow đồng bộ upstream hằng ngày.
- Service dùng fork qua submodule `engine/` (branch `mojo/main`), pin commit cụ thể. Mọi logic
  nghiệp vụ (API key, quota, catalog, web) nằm ngoài fork để giảm xung đột merge.
- Cập nhật engine: xem [`docs/UPSTREAM.md`](docs/UPSTREAM.md) (tóm tắt: merge upstream vào
  fork → `git -C engine fetch && git -C engine checkout <commit>` → chạy test → commit).

Xem thêm `engine/MOJO_FORK.md` và `engine/docs/serving.md`.

## 7. Bảo mật

- Không commit `.env` hay thư mục `data/` (đã có trong `.gitignore`).
- API key lưu dạng hash SHA-256 + prefix/last4; không thể khôi phục key cũ — chỉ rotate để lấy key mới.
- Admin: cookie `HttpOnly`, `SameSite=Lax`, có CSRF token cho mọi request ghi; giới hạn thử
  đăng nhập sai theo IP.
- User: cookie phiên chỉ tham chiếu key id + `session_version`; mỗi request kiểm tra lại key
  trong DB nên thu hồi/rotate có hiệu lực ngay; đổi mật khẩu/session_version vô hiệu hoá cookie cũ.
- Rate limit cửa sổ trượt theo key; quota theo tháng dương lịch UTC tính riêng cho từng dịch vụ
  (TTS ký tự, ASR giây audio, LLM token; tính cả request đang xử lý để tránh vượt quota đồng thời).
- Dùng HTTPS + reverse proxy ở production, đặt `MOJO_COOKIE_SECURE=1`, `MOJO_TRUST_PROXY=1` khi
  proxy tin cậy truyền `X-Forwarded-*`.
- `MOJO_ENABLE_DOCS=0` để tắt `/docs` + `/openapi.json`; `/metrics` chỉ bật khi có `MOJO_METRICS_TOKEN`.

## 8. Giấy phép

- Service: MIT (`LICENSE`).
- `engine/` (submodule fork của OmniVoice): Apache-2.0 (`engine/LICENSE`).
