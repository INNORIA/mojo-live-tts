# Mojo TTS

Dịch vụ **text-to-speech đa ngôn ngữ** tự vận hành trên engine **OmniVoice**, có API chuẩn
(`/v1`), endpoint tương thích OpenAI, web admin quản trị API key & theo dõi usage, và web
studio cho người dùng cuối chỉ cần nhập API key được cấp.

- Engine: fork [`INNORIA/Mj-OmniVoice`](https://github.com/INNORIA/Mj-OmniVoice) (từ
  [`k2-fsa/OmniVoice`](https://github.com/k2-fsa/OmniVoice)), tích hợp qua submodule `engine/`.
- Catalog giọng: đồng bộ từ `https://s3.iz.io.vn/voice-data/voices.json` (2.689 giọng), nghe thử,
  tìm kiếm/lọc, dùng giọng catalog làm reference để **clone**.
- 3 chế độ tạo giọng: `auto` (giọng tự động), `design` (mô tả giọng bằng `instruct`),
  `clone` (theo `voice_id` trong catalog).
- Định dạng đầu ra: `mp3` (mặc định), `wav`, `flac`, `opus`, `aac`, `pcm` 24 kHz mono.
- Bảo mật: admin đăng nhập user/password (cookie ký HMAC + CSRF); API key `mjk_...` chỉ hiển thị
  một lần, DB lưu SHA-256; user web đăng nhập bằng API key; có rate limit, quota ký tự theo
  tháng, idempotency, audit log.
- Tài liệu cho Agent: [`AGENTS.md`](AGENTS.md), [`llms.txt`](llms.txt),
  [`docs/AGENT_GUIDE.md`](docs/AGENT_GUIDE.md), OpenAPI `/openapi.json`, Swagger UI `/docs`,
  và các route tiện dụng `/agent-guide.md`, `/AGENTS.md`, `/llms.txt` trên server.

> Hợp đồng kỹ thuật chi tiết: [`docs/SPEC.md`](docs/SPEC.md). Hướng dẫn triển khai:
> [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md). Quy trình đồng bộ upstream: [`docs/UPSTREAM.md`](docs/UPSTREAM.md).

## 1. Tính năng chính

| Khu vực | Nội dung |
|---|---|
| API `/v1` | models, voices (search/facets/detail/sample), `POST /v1/tts`, `POST /v1/audio/speech` (OpenAI compatible), `GET /v1/me`, usage summary/requests/audio |
| Admin web `/admin` | Dashboard KPI (request, ký tự, thời lượng audio, tỉ lệ thành công, latency), biểu đồ theo ngày, top giọng/key, lỗi gần đây, quản lý API key (tạo/sửa/thu hồi/rotate), request & tải audio, catalog giọng + sync, audit log, trạng thái hệ thống/engine, playground TTS |
| User web `/` | Đăng nhập bằng API key, studio tạo giọng (auto/design/clone), nghe/tải audio, xem quota, rate limit, lịch sử request của chính key |
| Vận hành | `/healthz`, `/readyz`, `/metrics` (Prometheus, token bảo vệ), log JSON tùy chọn, dọn audio quá hạn, đồng bộ catalog định kỳ, Dockerfile + compose |
| Kiểm thử | pytest với engine `fake` (không cần GPU): 67 test cho auth, key lifecycle, TTS, OpenAI compat, quota, rate limit, idempotency, voices, admin, user, vận hành |
| CI/CD | GitHub Actions: `CI` chạy pytest mỗi push/PR; `Deploy to production` build image CUDA + OmniVoice, push GHCR, SSH deploy và chờ `/readyz` |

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

ASR (Whisper) dùng để tự transcribe các giọng catalog thiếu `sample.text`; khi tắt ASR, chỉ
clone được giọng có sẵn transcript (1.229 giọng `vieneu`). Bật lại bằng
`MOJO_OMNIVOICE_ENABLE_ASR=1` (mặc định) để dùng toàn bộ 2.689 giọng.

Kiểm tra nhanh:

```bash
curl -s http://127.0.0.1:8000/readyz
# {"status":"ready",...,"checks":{"database":"ok","engine":"ready","catalog":"ok (2689)"}}
```

### Quy trình dùng cơ bản

1. Vào `/admin`, đăng nhập bằng `MOJO_ADMIN_USERNAME` / `MOJO_ADMIN_PASSWORD`.
2. Mục **API keys** → tạo key (đặt tên, hạn dùng, rate limit RPM, quota ký tự/tháng) → copy
   `api_key` (`mjk_...`) ngay vì chỉ hiển thị một lần.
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
| Engine | `MOJO_ENGINE` (`omnivoice`/`fake`), `MOJO_OMNIVOICE_MODEL`, `MOJO_OMNIVOICE_DEVICE` (`auto`/`cuda`/`mps`/`cpu`), `MOJO_OMNIVOICE_DTYPE`, `MOJO_OMNIVOICE_ENABLE_ASR`, `MOJO_OMNIVOICE_ASR_MODEL`, `MOJO_FAKE_ENGINE_DELAY_MS`, `MOJO_TTS_QUEUE_TIMEOUT_SECONDS`, `MOJO_FFMPEG_BIN` |
| Catalog | `MOJO_VOICE_DATA_URL`, `MOJO_VOICE_SYNC_INTERVAL_SECONDS` (≥ 30, mặc định 21600), `MOJO_VOICE_SYNC_ON_STARTUP`, `MOJO_VOICE_FETCH_TIMEOUT_SECONDS` |
| Giới hạn API | `MOJO_MAX_TEXT_CHARS` (100..50000, mặc định 5000), `MOJO_DEFAULT_FORMAT`, `MOJO_DEFAULT_RATE_LIMIT_RPM`, `MOJO_DEFAULT_MONTHLY_CHAR_LIMIT`, `MOJO_MAX_BODY_BYTES`, `MOJO_CORS_ORIGINS` |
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
  `DEPLOY_SSH_KEY` (private key ed25519), `DEPLOY_HOST`, `DEPLOY_USER`.
- Server cần thư mục `/opt/mojo-live-tts` (user deploy sở hữu) với `.env`
  (xem [`deploy/`](deploy/) và `docs/DEPLOYMENT.md` mục 4b).

## 5. Cấu trúc dự án

```
app/
  main.py            # app factory, middleware, lifespan, /healthz /readyz /metrics /docs /llms.txt
  config.py          # Settings từ biến môi trường MOJO_*
  db.py              # SQLAlchemy async models: api_keys, tts_requests, idempotency_keys, voices, ...
  schemas.py         # Pydantic request/response (TTSRequestIn, OpenAISpeechIn, KeyCreateIn, ...)
  errors.py          # error envelope thống nhất + exception handlers
  security.py        # API key, HMAC session cookie, CSRF, rate limiter, login throttle
  deps.py            # require_admin / require_user / require_bearer, audit helper
  voices.py          # catalog sync, search, sample cache, serialize_voice
  engine.py          # EngineManager (OmniVoice thật hoặc FakeEngine) + single-worker queue
  tts.py             # orchestration: idempotency, quota, rate limit, synthesize, storage
  audio.py           # encode wav/flac/mp3/opus/aac/pcm (ffmpeg fallback imageio-ffmpeg)
  usage.py           # usage aggregation, quota snapshot, request serialization
  services.py        # Services container (db, catalog, engine, limiter, tts)
  routers/
    public.py        # /v1/models, /v1/voices, /v1/tts, /v1/audio/speech, /v1/me, /v1/usage/*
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
- Rate limit cửa sổ trượt theo key; quota ký tự theo tháng dương lịch UTC (tính cả request đang
  xử lý để tránh vượt quota đồng thời).
- Dùng HTTPS + reverse proxy ở production, đặt `MOJO_COOKIE_SECURE=1`, `MOJO_TRUST_PROXY=1` khi
  proxy tin cậy truyền `X-Forwarded-*`.
- `MOJO_ENABLE_DOCS=0` để tắt `/docs` + `/openapi.json`; `/metrics` chỉ bật khi có `MOJO_METRICS_TOKEN`.

## 8. Giấy phép

- Service: MIT (`LICENSE`).
- `engine/` (submodule fork của OmniVoice): Apache-2.0 (`engine/LICENSE`).
