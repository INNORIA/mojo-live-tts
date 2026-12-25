# Mojo TTS — Đặc tả triển khai (bản viết lại)

> Tài liệu này diễn giải lại yêu cầu ban đầu thành hợp đồng kỹ thuật trước khi triển khai.
> Ngôn ngữ: tiếng Việt. Thuật ngữ API, mã lỗi và tên trường giữ tiếng Anh.

## 1. Mục tiêu

Xây dựng **Mojo** — nền tảng hội thoại robot độ trễ thấp trên một GPU, gồm:

- **TTS** dùng engine **OmniVoice** (fork riêng để tùy biến và vẫn đồng bộ upstream),
  có `POST /v1/tts`, `POST /v1/audio/speech` và `POST /v1/tts/stream` (streaming audio
  theo từng câu, NDJSON hoặc SSE).
- **ASR** (`CohereLabs/cohere-transcribe-2.0-vllm`, mặc định 2B; tuỳ chọn Nano 450M) qua
  `POST /v1/audio/transcriptions`.
- **LLM** (`Qwen/Qwen3-14B-AWQ` mặc định, các preset Qwen nhẹ hơn, HF ID tuỳ chỉnh, hoặc
  dịch vụ OpenAI-compatible bên ngoài) qua `POST /v1/chat/completions` (JSON/SSE).
- REST API chuẩn hóa (JSON, versioned `/v1`, mã lỗi thống nhất, OpenAPI, idempotency,
  rate limit, quota **riêng theo từng đơn vị dịch vụ**).
- Web admin đăng nhập bằng user/password, tạo/thu hồi/xoay vòng API key, quản lý hạn mức
  TTS/ASR/LLM, đổi cấu hình model và theo dõi usage, request, lỗi, audit log, trạng thái
  engine, catalog giọng và hệ thống.
- Web người dùng: nhập API key được cấp để vào studio tạo giọng nói, nghe/tải kết quả,
  xem hạn mức và lịch sử sử dụng của chính key đó.
- Catalog giọng nói đồng bộ từ `https://s3.iz.io.vn/voice-data/voices.json` (2.689 giọng),
  có tìm kiếm/lọc, nghe thử, và dùng mẫu giọng làm reference để clone bằng OmniVoice.
- Tài liệu đầy đủ cho Agent: `AGENTS.md`, `docs/AGENT_GUIDE.md`, OpenAPI `/openapi.json`,
  `/llms.txt`, `/agent-guide.md`.

Chưa có endpoint orchestration `/v1/agent/converse`; ba dịch vụ được gọi độc lập để Robot
Agent tự ghép luồng ASR → LLM → TTS theo câu.

## 2. Kiến trúc

- **Engine fork**: `INNORIA/Mj-OmniVoice` (fork từ `k2-fsa/OmniVoice`), nhánh:
  - `master`: bản sao sạch của upstream, chỉ fast-forward.
  - `mojo/main`: nhánh tích hợp, chứa package tùy biến nhỏ `omnivoice.serving`
    (load model, prompt cache cho catalog voice, `synthesize`, `synthesize_stream`,
    `prewarm_prompt`, `normalize_text` fallback).
  - Service dùng fork qua git submodule `engine/` (pinned commit) và import
    `omnivoice.serving.ServingEngine`. Mọi logic nghiệp vụ (API key, quota, catalog, web)
    nằm ngoài fork để giảm xung đột khi merge upstream.
- **Service**: Python 3.11, FastAPI, SQLAlchemy async + SQLite (WAL), httpx, soundfile,
  ffmpeg cho MP3/Opus/AAC (WAV/FLAC/PCM không bắt buộc ffmpeg).
- **Hàng đợi suy luận**: một worker tuần tự (semaphore = 1) để bảo vệ GPU/MPS; có đo
  `queue_ms`, `processing_ms`, timeout, và trạng thái `loading/ready/error`.
- **Unified stack (1 GPU)**: compose production quản lý đồng thời `mojo-tts` (OmniVoice,
  `MOJO_OMNIVOICE_ENABLE_ASR=0`), `mojo-asr` (vLLM Cohere Transcribe 2.0, cổng nội bộ
  8002, util 0.16) và `mojo-llm` (vLLM Qwen3, cổng nội bộ 8000, util 0.55); dùng chung
  cache Hugging Face. App gọi ASR/LLM qua HTTP nội bộ với `MOJO_INTERNAL_AI_KEY`.
  Đổi model local thực hiện bằng GitHub Actions `workflow_dispatch` (app không có Docker
  socket); LLM ngoài áp dụng tức thì trong tiến trình.
- **Lưu trữ**: thư mục `data/` gồm SQLite, cache `voices.json`, cache mẫu audio,
  prompt đã mã hóa (`prompts/`, prewarm lúc khởi động), file audio đầu ra. Có thể mount
  volume khi chạy Docker.
- **Web**: HTML/CSS/JS thuần, không build frontend, cùng origin với API:
  `/` (user studio), `/admin` (admin), `/docs` (Swagger UI).

## 3. Xác thực & phân quyền

- **Admin**: một tài khoản cấu hình bằng biến môi trường `MOJO_ADMIN_USERNAME` /
  `MOJO_ADMIN_PASSWORD` (bắt buộc đặt mật khẩu khi chạy thật). Đăng nhập bằng cookie
  session ký HMAC (`HttpOnly`, `SameSite=Lax`), có CSRF token cho request ghi.
  Có giới hạn thử đăng nhập sai theo IP.
- **API key**: định dạng `mjk_<random>`, chỉ hiển thị nguyên văn một lần khi tạo/rotate;
  DB chỉ lưu SHA-256, prefix và 4 ký tự cuối. Gửi qua `Authorization: Bearer <key>`.
  Key có thể hết hạn, bị thu hồi, có `rate_limit_rpm` dùng chung và ba hạn mức tháng độc lập:
  `monthly_char_limit` (TTS, ký tự), `monthly_asr_seconds_limit` (ASR, giây audio),
  `monthly_llm_tokens_limit` (LLM, input + output token); `null` = không giới hạn.
- **User web**: đăng nhập bằng chính API key. Server kiểm tra key còn hiệu lực, đặt cookie
  session ký HMAC tham chiếu tới key (không chứa raw key); mọi request kiểm tra lại key
  trong DB để thu hồi có hiệu lực ngay. Web gọi API nội bộ `/api/user/*` bằng cookie + CSRF;
  API công khai dùng Bearer.

## 4. API công khai (`/v1`)

Tất cả response lỗi có dạng thống nhất:

```json
{"error":{"code":"...","message":"...","type":"...","param":null,"request_id":"req_..."}}
```

Mọi response có header `X-Request-Id`. Request thành công có thêm `X-Mojo-Request-Id`,
`X-Mojo-Processing-Ms`, `X-Mojo-Usage-Value` (giây ASR / token LLM), `X-Mojo-Quota-*`,
`X-RateLimit-*`; TTS có thêm `X-Mojo-Mode`, `X-Mojo-Audio-Duration-Seconds`, `X-Mojo-Queue-Ms`.

### 4.1. Endpoint

| Method | Path | Auth | Mô tả |
|---|---|---|---|
| GET | `/healthz` | public | Liveness |
| GET | `/readyz` | public | Readiness: DB + engine + catalog |
| GET | `/v1/models` | public | Danh sách 3 model đang chạy (`mojo-tts-1`, ASR `cohere`, LLM `Qwen/Qwen3-14B-AWQ`), định dạng OpenAI `{"object":"list","data":[...]}` |
| GET | `/v1/models/{model_id}` | public | Chi tiết 1 model (nhận id lẫn alias OpenAI; `{model_id:path}` nhận id chứa `/`) |
| GET | `/v1/voices` | public | Tìm/lọc/phân trang catalog giọng |
| GET | `/v1/voices/facets` | public | Thống kê bộ lọc (ngôn ngữ, giới tính, provider, accent) |
| GET | `/v1/voices/{voice_id}` | public | Chi tiết giọng |
| GET | `/v1/voices/{voice_id}/sample` | public | Audio mẫu (proxy + cache) |
| POST | `/v1/tts` | Bearer | Tổng hợp giọng nói (native), trả audio binary |
| POST | `/v1/tts/stream` | Bearer | Streaming audio theo từng câu (NDJSON hoặc SSE), trả base64 PCM16 24 kHz mono |
| POST | `/v1/audio/speech` | Bearer | Tương thích OpenAI, trả audio binary |
| POST | `/v1/audio/transcriptions` | Bearer | ASR (multipart, OpenAI-compatible), tính giây audio |
| POST | `/v1/chat/completions` | Bearer | LLM (JSON hoặc SSE, OpenAI-compatible), tính input + output token |
| GET | `/v1/me` | Bearer | Thông tin key + `quota` (TTS), `quotas` (tts/asr/llm), `model` (TTS) và `models` (cả 3 model) |
| GET | `/v1/usage/summary` | Bearer | Tổng hợp usage của key (có `by_service`) |
| GET | `/v1/usage/requests` | Bearer | Lịch sử request của key (lọc `service=tts|asr|llm`) |
| GET | `/v1/usage/requests/{id}` | Bearer | Chi tiết request |
| GET | `/v1/usage/requests/{id}/audio` | Bearer | Tải audio đã lưu (nếu còn) |

`GET /v1/models` trả danh sách 3 model TTS/ASR/LLM đang kích hoạt theo chuẩn OpenAI
(`object: "list"`, mỗi phần tử có `id`, `object: "model"`, `created`, `owned_by`, `service`,
`endpoint`, `aliases`, `capabilities` với `openai_compatible` và `billing_unit`);
model TTS còn có `modes`, `response_formats`, `default_format`, `max_text_chars`,
`speed_range`, `duration_range_seconds`. Một API key dùng được cho cả 3 dịch vụ với OpenAI SDK
cùng `base_url`; quota tháng tính riêng theo đơn vị của từng dịch vụ.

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
  "options": {"num_step": 32, "guidance_scale": 2.0, "denoise": true, "normalize_text": true}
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
- `options.num_step` mặc định lấy từ `MOJO_DEFAULT_NUM_STEP` / cấu hình runtime trên admin khi
  request không truyền; nếu để trống thì giữ nguyên mặc định engine (32), đảm bảo tương thích ngược.
- `speed` mặc định lấy từ `MOJO_DEFAULT_SPEED` / cấu hình runtime trên admin khi request không
  truyền; nếu để trống thì là `1.0`. `duration` luôn ưu tiên hơn `speed`.
- `options.normalize_text` mặc định `true` (chuyển số, ngày, giờ, tỷ lệ, đơn vị sang từ đọc
  được cho vi/en; giữ nguyên thẻ `[...]`); truyền `false` để đọc nguyên văn.

#### 4.2.1. Streaming `POST /v1/tts/stream`

- Cùng body với `/v1/tts`; chọn định dạng qua `Accept: application/x-ndjson` (mặc định) hoặc
  `Accept: text/event-stream`. Không hỗ trợ `Idempotency-Key` cho replay audio streaming
  (vẫn kiểm tra xung đột/idempotency khi có header).
- Chia văn bản thành câu, tái dùng một `VoiceClonePrompt` đã mã hoá cho toàn bộ request, phát
  từng chunk ngay khi sinh xong để giảm TTFA; sau khi xong nối các chunk và lưu file audio như
  `/v1/tts`. Frame NDJSON (mỗi dòng một JSON) / SSE (`data: <json>\n\n`):
  - `{"type":"chunk","index":0,"text":"...","audio":"<base64 PCM16 24kHz mono>","sample_rate":24000,"duration_seconds":...}`
  - `{"type":"done","request_id":"req_...","audio_duration_seconds":...,"chunks":N}` hoặc
    `{"type":"error","code":"...","message":"..."}`.
- Usage vẫn tính theo số ký tự văn bản vào (giống `/v1/tts`), quorum/rate limit dùng chung.

#### 4.2.2. ASR `POST /v1/audio/transcriptions`

- Multipart `file` + các form tuỳ chọn `model`, `language`, `response_format`
  (`json|text|srt|vtt|verbose_json`), `prompt`, `temperature`, `timestamp_granularities`.
- `model` mặc định `MOJO_ASR_MODEL` (`cohere`); chấp nhận alias OpenAI (`whisper-1`,
  `gpt-4o-transcribe`, `gpt-4o-mini-transcribe`), ánh xạ về model thực tế trước khi proxy;
  model không hợp lệ → `404 model_not_found` (`param: model`).
- Proxy tới `mojo-asr` (Cohere Transcribe 2.0 trên vLLM) với `MOJO_INTERNAL_AI_KEY`;
  giới hạn kích thước `MOJO_ASR_MAX_FILE_BYTES` (50 MiB).
- Quota riêng `monthly_asr_seconds_limit`, số giây lấy từ probe audio thực tế (fallback
  kích thước/16 kHz); recorded trong `tts_requests` với `service='asr'`, `usage_value` = giây.

#### 4.2.3. LLM `POST /v1/chat/completions`

- Body OpenAI-compatible (`messages`, `model`, `stream`, `temperature`, ...); `model` mặc định
  `MOJO_LLM_MODEL` (`Qwen/Qwen3-14B-AWQ`), chấp nhận alias OpenAI phổ biến (`gpt-4o`,
  `gpt-4o-mini`, `gpt-4.1`, `gpt-3.5-turbo`, `o1`, `o3`, `o4-mini`, ...), ánh xạ về model thực tế
  trước khi proxy; model không hợp lệ → `404 model_not_found` (`param: model`). Proxy tới
  `mojo-llm` (vLLM Qwen3) hoặc LLM ngoài do admin cấu hình.
- Khi `stream=true`, force `stream_options.include_usage=True` để đếm chính xác token;
  nếu upstream không trả usage thì ước lượng từ input/output text.
- Quota riêng `monthly_llm_tokens_limit`, recorded với `service='llm'`, `usage_value` =
  `prompt_tokens + completion_tokens`.

### 4.3. Catalog giọng

- Đồng bộ từ `MOJO_VOICE_DATA_URL` lúc khởi động và định kỳ (`MOJO_VOICE_SYNC_INTERVAL_SECONDS`,
  mặc định 6 giờ), có ETag; lỗi mạng giữ catalog cũ. Lưu raw cache để khởi động lại khi S3 lỗi.
- Giọng có `cloneable=true` nếu có sample URL và (có sẵn transcript trong dữ liệu **hoặc**
  ASR được bật và tải thành công). Khi Whisper nội bộ tắt (`MOJO_OMNIVOICE_ENABLE_ASR=0`),
  transcript cho giọng thiếu được lấy qua `mojo-asr` nội bộ lúc cần; ngoài ra startup có thể
  prewarm `VoiceClonePrompt` cho `MOJO_PREWARM_VOICE_IDS` để xoá độ trễ lần dùng đầu.
- `GET /v1/voices`: query `q`, `language`, `gender`, `provider`, `accent`, `tag`,
  `cloneable`, `sort=recommended|name|popular`, `limit` (1..100, mặc định 24), `offset`.
  Trả thêm `default_voice_id`. Khi `MOJO_VOICE_PUBLISH_FILE` được cấu hình, chỉ các ID trong
  `published_voice_ids` được công bố (`facets`, `GET /v1/voices/{id}` và `/sample` đều tuân theo);
  `featured_voice_ids` đứng đầu khi `sort=recommended`; manifest reload khi file đổi,
  `MOJO_DEFAULT_VOICE_ID` ghi đè `default_voice_id`. Khi `MOJO_VOICE_ALLOW_UNPUBLISHED_ID=1`,
  ba endpoint TTS (`/v1/tts`, `/v1/audio/speech`, `/v1/tts/stream`) chấp nhận thêm mọi `voice_id`
  có trong voice DB đã sync (vẫn kiểm tra auth, quota, cloneability, idempotency, usage/audit);
  catalog công bố vẫn giữ nguyên danh sách manifest. Mặc định flag = `0`, ID ngoài manifest trả
  `404 voice_not_found`.
- Sample audio được proxy qua `/v1/voices/{id}/sample`, cache đĩa, kiểm tra sha256 nếu có.

## 5. Admin API (`/api/admin`)

- `POST /login`, `POST /logout`, `GET /me`.
- `GET /overview?days=14`: KPI, chuỗi theo ngày, top voice, top key, lỗi gần đây, trạng thái engine/catalog.
- `GET/POST /keys`, `GET/PATCH /keys/{id}`, `POST /keys/{id}/revoke`, `POST /keys/{id}/rotate`.
- `GET /requests`, `GET /requests/{id}`, `GET /requests/{id}/audio`.
- `GET /voices/status`, `POST /voices/sync`.
- `GET /audit`.
- `GET /system` (kèm `runtime_config`), `POST /engine/reload` (chỉ khi engine lỗi/dừng).
- `GET/PUT /runtime-config`: xem/cập nhật cấu hình `service_units` (chế độ LLM local/external,
  preset/model ASR & LLM, GPU utilization, `default_num_step`, `default_speed`); PUT với `deploy=true` sẽ gọi
  GitHub Actions `workflow_dispatch` để tạo lại `mojo-asr`/`mojo-llm` (chuyển LLM sang external
  áp dụng tức thì, không cần deploy).
- `POST /playground/tts`: test TTS bằng session admin (không trừ quota key).

Mọi thao tác ghi đều ghi `audit_logs` (actor, action, target, detail, IP, request id).

## 6. User API (`/api/user`)

- `POST /login` (body `{api_key}`), `POST /logout`, `GET /me`.
- `POST /tts`: cùng schema native TTS, dùng key trong session, áp dụng quota/rate limit,
  trả audio binary.
- `GET /usage/summary?days=14`, `GET /requests`, `GET /requests/{id}/audio`.

## 7. Cơ sở dữ liệu (SQLite)

Các bảng: `api_keys` (thêm `monthly_asr_seconds_limit`, `monthly_llm_tokens_limit`),
`tts_requests` (thêm `service` mặc định `tts`, `usage_value`), `idempotency_keys`, `voices`,
`voice_sync_runs`, `audit_logs`, `runtime_config`. Tất cả thời gian lưu UTC. Index cho truy vấn
usage theo key/service/thời gian/trạng thái.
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
- Test pytest với engine `fake` (không cần GPU): auth, key lifecycle, quota riêng TTS/ASR/LLM,
  rate limit, idempotency, TTS native/OpenAI/streaming, ASR/LLM proxy & metering, runtime config,
  voice sync/search/sample, admin/user sessions, audit, usage, audio retention. Có smoke test
  engine thật (tuỳ chọn) trên máy có model.

## 10. Ngoài phạm vi (phiên bản này)

Endpoint orchestration `/v1/agent/converse` (Robot Agent tự ghép ASR → LLM → TTS/stream qua 3
endpoint độc lập), thanh toán, nhiều tài khoản admin, đăng ký user tự phục vụ, upload giọng
tuỳ chỉnh qua API, webhook. Có thể bổ sung sau mà không phá vỡ `/v1`.
