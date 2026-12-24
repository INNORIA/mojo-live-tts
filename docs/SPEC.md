# Mojo TTS — Đặc tả triển khai (bản viết lại)

> Tài liệu này diễn giải lại yêu cầu ban đầu thành hợp đồng kỹ thuật trước khi triển khai.
> Ngôn ngữ: tiếng Việt. Thuật ngữ API, mã lỗi và tên trường giữ tiếng Anh.

## 1. Mục tiêu

Xây dựng **Mojo TTS**: một dịch vụ text-to-speech đa ngôn ngữ dùng engine **OmniVoice**,
có fork riêng để có thể tùy biến và vẫn đồng bộ được với upstream, kèm:

- REST API chuẩn hóa (JSON, versioned `/v1`, mã lỗi thống nhất, OpenAPI, idempotency, rate limit, quota).
- Endpoint tương thích OpenAI `POST /v1/audio/speech`.
- Web admin đăng nhập bằng user/password, tạo/thu hồi/xoay vòng API key, theo dõi usage,
  request, lỗi, audit log, trạng thái engine, catalog giọng và hệ thống.
- Web người dùng: nhập API key được cấp để vào studio tạo giọng nói, nghe/tải kết quả,
  xem hạn mức và lịch sử sử dụng của chính key đó.
- Catalog giọng nói đồng bộ từ `https://s3.iz.io.vn/voice-data/voices.json` (2.689 giọng),
  có tìm kiếm/lọc, nghe thử, và dùng mẫu giọng làm reference để clone bằng OmniVoice.
- Tài liệu đầy đủ cho Agent: `AGENTS.md`, `docs/AGENT_GUIDE.md`, OpenAPI `/openapi.json`,
  `/llms.txt`, `/agent-guide.md`.

## 2. Kiến trúc

- **Engine fork**: `INNORIA/Mj-OmniVoice` (fork từ `k2-fsa/OmniVoice`), nhánh:
  - `master`: bản sao sạch của upstream, chỉ fast-forward.
  - `mojo/main`: nhánh tích hợp, chứa package tùy biến nhỏ `omnivoice.serving`
    (load model, prompt cache cho catalog voice, ASR tùy chọn, wrapper generate).
  - Service dùng fork qua git submodule `engine/` (pinned commit) và import
    `omnivoice.serving.ServingEngine`. Mọi logic nghiệp vụ (API key, quota, catalog, web)
    nằm ngoài fork để giảm xung đột khi merge upstream.
- **Service**: Python 3.11, FastAPI, SQLAlchemy async + SQLite (WAL), httpx, soundfile,
  ffmpeg cho MP3/Opus/AAC (WAV/FLAC/PCM không bắt buộc ffmpeg).
- **Hàng đợi suy luận**: một worker tuần tự (semaphore = 1) để bảo vệ GPU/MPS; có đo
  `queue_ms`, `processing_ms`, timeout, và trạng thái `loading/ready/error`.
- **Lưu trữ**: thư mục `data/` gồm SQLite, cache `voices.json`, cache mẫu audio,
  prompt đã mã hóa, file audio đầu ra. Có thể mount volume khi chạy Docker.
- **Web**: HTML/CSS/JS thuần, không build frontend, cùng origin với API:
  `/` (user studio), `/admin` (admin), `/docs` (Swagger UI).

## 3. Xác thực & phân quyền

- **Admin**: một tài khoản cấu hình bằng biến môi trường `MOJO_ADMIN_USERNAME` /
  `MOJO_ADMIN_PASSWORD` (bắt buộc đặt mật khẩu khi chạy thật). Đăng nhập bằng cookie
  session ký HMAC (`HttpOnly`, `SameSite=Lax`), có CSRF token cho request ghi.
  Có giới hạn thử đăng nhập sai theo IP.
- **API key**: định dạng `mjk_<random>`, chỉ hiển thị nguyên văn một lần khi tạo/rotate;
  DB chỉ lưu SHA-256, prefix và 4 ký tự cuối. Gửi qua `Authorization: Bearer <key>`.
  Key có thể hết hạn, bị thu hồi, có `rate_limit_rpm`, `monthly_char_limit` (ký tự/tháng, null = không giới hạn).
- **User web**: đăng nhập bằng chính API key. Server kiểm tra key còn hiệu lực, đặt cookie
  session ký HMAC tham chiếu tới key (không chứa raw key); mọi request kiểm tra lại key
  trong DB để thu hồi có hiệu lực ngay. Web gọi API nội bộ `/api/user/*` bằng cookie + CSRF;
  API công khai dùng Bearer.

## 4. API công khai (`/v1`)

Tất cả response lỗi có dạng thống nhất:

```json
{"error":{"code":"...","message":"...","type":"...","param":null,"request_id":"req_..."}}
```

Mọi response có header `X-Request-Id`. Request TTS thành công có thêm các header
`X-Mojo-Request-Id`, `X-Mojo-Mode`, `X-Mojo-Audio-Duration-Seconds`, `X-Mojo-Processing-Ms`,
`X-Mojo-Queue-Ms`, `X-Mojo-Quota-*`, `X-RateLimit-*`.

### 4.1. Endpoint

| Method | Path | Auth | Mô tả |
|---|---|---|---|
| GET | `/healthz` | public | Liveness |
| GET | `/readyz` | public | Readiness: DB + engine + catalog |
| GET | `/v1/models` | public | Danh sách model (`mojo-tts-1`) |
| GET | `/v1/voices` | public | Tìm/lọc/phân trang catalog giọng |
| GET | `/v1/voices/facets` | public | Thống kê bộ lọc (ngôn ngữ, giới tính, provider, accent) |
| GET | `/v1/voices/{voice_id}` | public | Chi tiết giọng |
| GET | `/v1/voices/{voice_id}/sample` | public | Audio mẫu (proxy + cache) |
| POST | `/v1/tts` | Bearer | Tổng hợp giọng nói (native), trả audio binary |
| POST | `/v1/audio/speech` | Bearer | Tương thích OpenAI, trả audio binary |
| GET | `/v1/me` | Bearer | Thông tin key + hạn mức kỳ hiện tại |
| GET | `/v1/usage/summary` | Bearer | Tổng hợp usage của key |
| GET | `/v1/usage/requests` | Bearer | Lịch sử request của key |
| GET | `/v1/usage/requests/{id}` | Bearer | Chi tiết request |
| GET | `/v1/usage/requests/{id}/audio` | Bearer | Tải audio đã lưu (nếu còn) |

### 4.2. Tổng hợp giọng nói

Native `POST /v1/tts`:

```json
{
  "model": "mojo-tts-1",
  "text": "Xin chào, đây là Mojo TTS.",
  "voice_id": "000ed103-4f38-56bf-a455-76e33ca09484",
  "instruct": null,
  "language": "vi",
  "response_format": "mp3",
  "speed": 1.0,
  "duration": null,
  "options": {"num_step": 32, "guidance_scale": 2.0, "denoise": true, "normalize_text": false}
}
```

- Ba chế độ: `clone` (có `voice_id` trong catalog), `design` (có `instruct`), `auto` (không có cả hai).
  `voice_id` và `instruct` loại trừ nhau.
- `text`: 1..`MOJO_MAX_TEXT_CHARS` (mặc định 5000) ký tự; giữ nguyên ký hiệu điều khiển của
  OmniVoice như `[laughter]`, pinyin, phiên âm CMU.
- `response_format`: `mp3` (mặc định), `wav`, `flac`, `opus`, `aac`, `pcm` (PCM 24 kHz mono s16le).
- `speed`: 0.5..1.5; `duration`: 0.5..300 giây (ưu tiên hơn `speed`).
- OpenAI `POST /v1/audio/speech`: `input`, `voice`, `model`, `response_format`, `speed`,
  `instructions`; `voice` là `voice_id`, `auto`, `design` (dùng `instructions` làm instruct),
  hoặc `design:<instruct>`.
- Hỗ trợ `Idempotency-Key` trên cả hai endpoint TTS (khóa theo API key): replay trả lại audio
  đã lưu kèm `Idempotent-Replayed: true`; cùng key khác payload → 409; đang xử lý → 409.
- Rate limit theo key (cửa sổ 60 giây); quota ký tự theo tháng dương lịch UTC, tính các request
  thành công; vượt → 429 kèm `Retry-After`.
- Audio thành công được lưu tại `data/audio/...`, phục vụ tải lại cho admin/chủ key đến khi hết
  hạn retention (`MOJO_AUDIO_RETENTION_DAYS`, mặc định 14 ngày; 0 = giữ vô hạn).

### 4.3. Catalog giọng

- Đồng bộ từ `MOJO_VOICE_DATA_URL` lúc khởi động và định kỳ (`MOJO_VOICE_SYNC_INTERVAL_SECONDS`,
  mặc định 6 giờ), có ETag; lỗi mạng giữ catalog cũ. Lưu raw cache để khởi động lại khi S3 lỗi.
- Giọng có `cloneable=true` nếu có sample URL và (có sẵn transcript trong dữ liệu **hoặc**
  ASR được bật và tải thành công). Với giọng thiếu transcript, lần dùng đầu tiên sẽ
  transcribe bằng Whisper rồi lưu prompt cache; các lần sau nhanh.
- `GET /v1/voices`: query `q`, `language`, `gender`, `provider`, `accent`, `tag`,
  `cloneable`, `sort=recommended|name|popular`, `limit` (1..100, mặc định 24), `offset`.
- Sample audio được proxy qua `/v1/voices/{id}/sample`, cache đĩa, kiểm tra sha256 nếu có.

## 5. Admin API (`/api/admin`)

- `POST /login`, `POST /logout`, `GET /me`.
- `GET /overview?days=14`: KPI, chuỗi theo ngày, top voice, top key, lỗi gần đây, trạng thái engine/catalog.
- `GET/POST /keys`, `GET/PATCH /keys/{id}`, `POST /keys/{id}/revoke`, `POST /keys/{id}/rotate`.
- `GET /requests`, `GET /requests/{id}`, `GET /requests/{id}/audio`.
- `GET /voices/status`, `POST /voices/sync`.
- `GET /audit`.
- `GET /system`, `POST /engine/reload` (chỉ khi engine lỗi/dừng).
- `POST /playground/tts`: test TTS bằng session admin (không trừ quota key).

Mọi thao tác ghi đều ghi `audit_logs` (actor, action, target, detail, IP, request id).

## 6. User API (`/api/user`)

- `POST /login` (body `{api_key}`), `POST /logout`, `GET /me`.
- `POST /tts`: cùng schema native TTS, dùng key trong session, áp dụng quota/rate limit,
  trả audio binary.
- `GET /usage/summary?days=14`, `GET /requests`, `GET /requests/{id}/audio`.

## 7. Cơ sở dữ liệu (SQLite)

Các bảng: `api_keys`, `tts_requests`, `idempotency_keys`, `voices`, `voice_sync_runs`,
`audit_logs`. Tất cả thời gian lưu UTC. Index cho truy vấn usage theo key/thời gian/trạng thái.
SQLite bật WAL, foreign keys, busy timeout.

## 8. Quan sát & vận hành

- Log JSON tùy chọn (`MOJO_LOG_JSON`), access log của uvicorn.
- `/metrics` Prometheus text (bật khi đặt `MOJO_METRICS_TOKEN`, yêu cầu Bearer).
- `/healthz`, `/readyz`, dashboard admin, `GET /api/admin/system`.
- Background task: đồng bộ catalog định kỳ, dọn audio hết hạn, ghi audit lỗi sync.
- Dockerfile + docker-compose (GPU tùy chọn), `.env.example`, Makefile, script dev tự sinh `.env`.

## 9. Tài liệu & kiểm thử

- `README.md` (tiếng Việt): tổng quan, quick start, cấu hình, vận hành, fork/upstream.
- `docs/AGENT_GUIDE.md`: hướng dẫn đầy đủ cho Agent dùng API (auth, endpoint, tham số,
  lỗi, retry, idempotency, chọn giọng, ví dụ curl/Python/JS, luồng web, best practices).
- `AGENTS.md` + `llms.txt` + `/agent-guide.md` + OpenAPI `/openapi.json`.
- `docs/UPSTREAM.md`: quy trình đồng bộ upstream cho fork.
- `docs/DEPLOYMENT.md`: triển khai production, reverse proxy, bảo mật, backup.
- Test pytest với engine `fake` (không cần GPU): auth, key lifecycle, quota, rate limit,
  idempotency, TTS native/OpenAI, voice sync/search/sample, admin/user sessions,
  audit, usage, audio retention. Có smoke test engine thật (tuỳ chọn) trên máy có model.

## 10. Ngoài phạm vi (phiên bản này)

Thanh toán, nhiều tài khoản admin, đăng ký user tự phục vụ, upload giọng tùy chỉnh qua API,
streaming chunk audio theo thời gian thực, webhook. Có thể bổ sung sau mà không phá vỡ `/v1`.
