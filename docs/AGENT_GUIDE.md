# Mojo (TTS · ASR · LLM) — Hướng dẫn cho Agent

Tài liệu đầy đủ để một Agent (hoặc lập trình viên) gọi **Mojo** thành công trong lần đầu:
xác thực, khám phá giọng, tổng hợp giọng nói (kể cả streaming theo câu), ASR, LLM, xử lý lỗi,
retry/idempotency, ba hạn mức tháng riêng biệt, và các endpoint quản trị. Mọi URL trong tài liệu tính từ `BASE_URL` (ví dụ `http://127.0.0.1:8000`
hoặc `https://tts.example.com`). OpenAPI máy đọc: `GET {BASE_URL}/openapi.json`; Swagger UI:
`GET {BASE_URL}/docs`.

> Ngôn ngữ: tiếng Việt; tên endpoint, trường JSON, mã lỗi và header giữ tiếng Anh.
> Tài liệu ngắn gọn cho LLM: `GET {BASE_URL}/llms.txt`. Bản này cũng có tại
> `GET {BASE_URL}/agent-guide.md` và `GET {BASE_URL}/AGENTS.md`.

## 1. Bắt buộc biết trước (TL;DR)

- **Auth API**: header `Authorization: Bearer mjk_...`. API key do admin cấp qua `/admin`
  hoặc `POST /api/admin/keys`. Key chỉ hiện một lần khi tạo/rotate — hãy lưu ngay.
- **Ba dịch vụ dùng chung một API key, quota tháng tính riêng** (`GET /v1/models` liệt kê
  đủ 3 model đang chạy, `GET /v1/models/{id}` xem chi tiết kể cả alias và billing_unit):
  - TTS `mojo-tts-1` (alias: `mojo-tts`, `omnivoice`, `tts-1`, `tts-1-hd`) → **ký tự văn bản**.
  - ASR `cohere` (Cohere Transcribe 2.0; alias OpenAI: `whisper-1`, `gpt-4o-transcribe`,
    `gpt-4o-mini-transcribe`) → **giây audio**.
  - LLM `Qwen/Qwen3-14B-AWQ` mặc định (alias OpenAI: `gpt-4o`, `gpt-4o-mini`, `gpt-4.1`,
    `gpt-3.5-turbo`, `o1`, `o3`, `o4-mini`, …; admin có thể đổi preset hoặc dùng LLM ngoài)
    → **input + output token**.
  - Model không tồn tại → `404 model_not_found`. Với OpenAI SDK, dùng chung
    `base_url="$BASE_URL/v1"` + một API key cho cả 3 dịch vụ; alias được ánh xạ sang model GPU thực tế.
- **Tổng hợp giọng**: `POST /v1/tts` (native, khuyến nghị), `POST /v1/tts/stream` (streaming
  audio theo từng câu cho robot, NDJSON/SSE), hoặc `POST /v1/audio/speech` (tương thích OpenAI).
  Hai endpoint đầu trả bytes audio; `/v1/tts/stream` trả luồng frame chứa base64 PCM16 24 kHz mono.
- **ASR & LLM**: `POST /v1/audio/transcriptions` (multipart) và `POST /v1/chat/completions`
  (JSON/SSE), tương thích OpenAI. Chưa có `/v1/agent/converse`: Robot Agent tự ghép
  ASR → LLM → `/v1/tts/stream` theo câu.
- **3 chế độ** (chọn bằng trường trong body, không cần tham số riêng):
  - `auto`: không có `voice_id` và không có `instruct` → OmniVoice tự chọn giọng.
  - `design`: có `instruct` (mô tả giọng, ví dụ `"female, young adult, moderate pitch, british accent"`) → tạo giọng theo mô tả.
  - `clone`: có `voice_id` trong catalog → dùng mẫu giọng catalog làm reference.
  - `voice_id` và `instruct` **loại trừ nhau** (gửi cả hai → 422).
- **Định dạng**: `mp3` (mặc định), `wav`, `flac`, `opus`, `aac`, `pcm` (24 kHz mono s16le).
  `Content-Type`: `audio/mpeg`, `audio/wav`, `audio/flac`, `audio/ogg` (opus), `audio/aac`, `audio/pcm`.
- **Giới hạn mặc định**: `text` 1..5000 ký tự (`MOJO_MAX_TEXT_CHARS`), `speed` 0.5..1.5,
  `duration` 0.5..300 giây (ưu tiên hơn `speed`), rate limit 60 request/phút/key dùng chung
  cả 3 dịch vụ (cấu hình theo key), ba quota tháng UTC độc lập: TTS ký tự
  (`monthly_char_limit`), ASR giây (`monthly_asr_seconds_limit`), LLM token
  (`monthly_llm_tokens_limit`); `null` = không giới hạn.
- **Lỗi**: luôn là JSON `{"error":{"code","message","type","param","request_id"}}`; mọi response
  có header `X-Request-Id`. Khi báo lỗi cho người dùng, gửi kèm `error.code` + `request_id`.
- **Chống trùng**: gửi `Idempotency-Key` cho mỗi lần gọi TTS; retry cùng key + cùng payload sẽ
  nhận lại audio cũ (`Idempotent-Replayed: true`), không tốn quota lần hai.
- **Catalog**: `GET /v1/voices` (public, không cần auth). Chọn giọng `cloneable=true` để dùng
  với `voice_id`; nghe thử `GET /v1/voices/{id}/sample` hoặc `sample.preview_url`.

## 2. Xác thực

### 2.1. API key

```http
Authorization: Bearer mjk_xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
Content-Type: application/json
```

- Định dạng key: `mjk_` + 43 ký tự URL-safe. Không log/echo key đầy đủ.
- Key có thể có: `expires_at` (hết hạn → `401 key_expired`), trạng thái `revoked`
  (`401 key_revoked`), `rate_limit_rpm` (dùng chung), và ba hạn mức tháng riêng
  `monthly_char_limit` (TTS), `monthly_asr_seconds_limit` (ASR), `monthly_llm_tokens_limit` (LLM).
- Thiếu header → `401 unauthenticated`; key sai → `401 invalid_api_key`.
- Kiểm tra key & hạn mức hiện tại: `GET /v1/me` (Bearer).

### 2.2. Lấy key (admin)

Admin đăng nhập web `/admin` bằng `MOJO_ADMIN_USERNAME` / `MOJO_ADMIN_PASSWORD`, hoặc gọi API:

```bash
# 1) Đăng nhập admin -> cookie mojo_admin_session + csrf_token
curl -s -c cookies.txt -X POST "$BASE_URL/api/admin/login" \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"<MOJO_ADMIN_PASSWORD>"}'
# -> {"ok":true,"csrf_token":"...","expires_at":"...","user":{"username":"admin"}}

# 2) Tạo API key (mọi request ghi cần X-CSRF-Token)
curl -s -b cookies.txt -X POST "$BASE_URL/api/admin/keys" \
  -H "Content-Type: application/json" \
  -H "X-CSRF-Token: <csrf_token>" \
  -d '{"name":"agent-1","rate_limit_rpm":60,"monthly_char_limit":100000,"monthly_asr_seconds_limit":3600,"monthly_llm_tokens_limit":2000000,"expires_in_days":30}'
# 201 -> {"object":"api_key","api_key":"mjk_...","key":{...},"quota":{...},"warning":"..."}
```

`api_key` chỉ có trong response tạo/rotate. Cần lấy lại key khác → rotate (key cũ mất hiệu lực).

### 2.3. User web (studio)

Người dùng cuối không đăng ký tài khoản; họ vào `{BASE_URL}/` và dán API key để đăng nhập:

- `POST /api/user/login` body `{"api_key":"mjk_..."}` → cookie `mojo_user_session` + `csrf_token`.
- `GET /api/user/me` → thông tin key, quota, rate limit, limits của server.
- `POST /api/user/tts` (cookie + `X-CSRF-Token`) → cùng schema với `POST /v1/tts`, áp dụng
  quota/rate limit của key đó; dùng cho UI studio.
- `POST /api/user/logout`.
- User web dùng cookie; Agent tích hợp hệ thống nên gọi `/v1/*` với Bearer thay vì mô phỏng cookie.

## 3. Khám phá model & giọng nói

### 3.1. Model

```bash
curl -s "$BASE_URL/v1/models"
curl -s "$BASE_URL/v1/models/mojo-tts-1"
curl -s "$BASE_URL/v1/models/Qwen/Qwen3-14B-AWQ"   # id chứa '/' nên dùng path param
curl -s "$BASE_URL/v1/models/gpt-4o-mini"           # alias → Qwen/Qwen3-14B-AWQ
```

`/v1/models` trả `{"object":"list","data":[{...}]}` theo chuẩn OpenAI với 3 phần tử
(TTS, ASR, LLM), mỗi phần tử có `id`, `object`, `created`, `owned_by`, `service`,
`endpoint`, `aliases`, `capabilities` (gồm `openai_compatible` và `billing_unit`).
Model TTS bổ sung `modes` (`auto`/`design`/`clone`), `response_formats`,
`default_format`, `max_text_chars`, `speed_range`, `duration_range_seconds`.

### 3.2. Tìm giọng (public, không cần auth)

`GET /v1/voices` — query:

| Param | Ý nghĩa |
|---|---|
| `q` | tìm kiếm tự do (tên, mô tả, ngôn ngữ, tag…) |
| `language` | mã ngôn ngữ chính (`vi`, `en`, …) |
| `gender` | `male` hoặc `female` |
| `provider` | provider catalog (`vieneu`, `elevenlabs`, …) |
| `accent` | quốc gia/vùng giọng |
| `tag`, `style` | khớp chính xác 1 tag / style |
| `cloneable` | `true` = chỉ giọng dùng được với `voice_id` |
| `sort` | `recommended` (mặc định), `name`, `popular` |
| `limit` | 1..100, mặc định 24 |
| `offset` | phân trang, mặc định 0 |

Ví dụ chọn nhanh giọng tiếng Việt clone được, nghe thử:

```bash
curl -s "$BASE_URL/v1/voices?language=vi&gender=male&cloneable=true&sort=popular&limit=5"
curl -s "$BASE_URL/v1/voices/facets"          # đếm giá trị cho các bộ lọc
curl -s "$BASE_URL/v1/voices/000ed103-4f38-56bf-a455-76e33ca09484"
curl -s "$BASE_URL/v1/voices/000ed103-4f38-56bf-a455-76e33ca09484/sample" -o sample.mp3
```

Response `GET /v1/voices` có thêm `default_voice_id` (giọng mặc định). Catalog chỉ công bố
nhóm giọng đã chọn qua `MOJO_VOICE_PUBLISH_FILE`: 5 giọng featured đứng đầu `sort=recommended`
theo thứ tự khai báo; giọng chưa publish trả `404 voice_not_found` ở `/v1/voices/{id}` và
`/sample`, và ở `/v1/tts` trừ khi server bật `MOJO_VOICE_ALLOW_UNPUBLISHED_ID=1`. Khi flag này
bật, `/v1/tts`, `/v1/audio/speech` và `/v1/tts/stream` nhận mọi `voice_id` có trong voice DB
đã sync (vẫn áp auth, rate limit, quota ký tự, idempotency, usage/audit và kiểm tra cloneable),
còn `/v1/voices*` vẫn chỉ liệt kê nhóm đã publish.

Mỗi phần tử trong `data` (và `GET /v1/voices/{id}`) có dạng:

```json
{
  "id": "000ed103-4f38-56bf-a455-76e33ca09484",
  "name": "Anh Dũng",
  "description": "Giọng nam Bắc Bộ, trầm ấm",
  "language": "vi",
  "languages": {"primary": "vi", "additional": []},
  "gender": "male",
  "accent": {"country": "VN", "region": "north"},
  "provider": "vieneu",
  "provider_variant": null,
  "styles": ["storytelling"],
  "tags": ["northern", "warm"],
  "sample": {
    "url": "https://...",
    "playback_url": "https://...",
    "preview_url": "/v1/voices/000ed103-4f38-56bf-a455-76e33ca09484/sample",
    "media_type": "audio/mpeg",
    "duration_seconds": 8.4,
    "byte_size": 134720,
    "has_transcript": true,
    "sha256": "..."
  },
  "cloneable": true,
  "ranking": {"all": {"rank": 12, "share": 0.021, "delta": 3, "computed_at": "..."}, "7d": null}
}
```

Quy tắc chọn giọng để **clone**:
1. `cloneable` phải là `true`.
2. `sample.has_transcript=true` → luôn clone được.
3. `sample.has_transcript=false` → clone được khi server có ASR nội bộ
   (`MOJO_ASR_BASE_URL`, Cohere ASR dùng để lấy transcript rồi cache trên đĩa) **hoặc** bật
   engine ASR (`MOJO_OMNIVOICE_ENABLE_ASR=1`); lần đầu sẽ chậm hơn do transcribe rồi cache prompt.
   Nếu cả hai đều không có, request trả `400 voice_not_cloneable` → hãy chọn giọng khác có
   transcript hoặc dùng `design`/`auto`.

`GET /v1/voices/facets` trả `total`, `cloneable`, `languages`, `genders`, `providers`,
`accents`, `styles`, `tags` (mỗi mục `{value,count}`; accent `{country,region,count}`).

Sample audio: `GET /v1/voices/{id}/sample` trả bytes audio (hỗ trợ `ETag`/`304`, cache 24h).
Lỗi: `404 voice_not_found`, `502 sample_unavailable`.

## 4. Tổng hợp giọng nói

### 4.1. Native `POST /v1/tts` (khuyến nghị)

Headers: `Authorization: Bearer ...`, `Content-Type: application/json`,
tùy chọn `Idempotency-Key: <chuỗi ≤ 200 ký tự>`.

```json
{
  "model": "mojo-tts-1",
  "text": "Xin chào, đây là Mojo TTS.",
  "voice_id": "000ed103-4f38-56bf-a455-76e33ca09484",
  "language": "vi",
  "response_format": "mp3",
  "speed": 1.0,
  "options": {"num_step": 32, "guidance_scale": 2.0, "denoise": true, "normalize_text": true}
}
```

| Trường | Kiểu | Mặc định | Ghi chú |
|---|---|---|---|
| `text` | string | bắt buộc | 1..`MOJO_MAX_TEXT_CHARS` (mặc định 5000). Giữ nguyên ký hiệu điều khiển OmniVoice như `[laughter]`. |
| `model` | string | `mojo-tts-1` | Alias hợp lệ: `mojo-tts`, `omnivoice`, `tts-1`, `tts-1-hd`. Khác → `404 model_not_found`. |
| `voice_id` | string? | `null` | Id giọng catalog → mode `clone`. Loại trừ `instruct`. |
| `instruct` | string? | `null` | Mô tả giọng (≤ 500 ký tự) → mode `design`. Loại trừ `voice_id`. |
| `language` | string? | `null` (auto) | Mã (`vi`, `en`…) hoặc tên đầy đủ (`Vietnamese`); `"auto"` = bỏ trống. |
| `response_format` | enum | `mp3` | `mp3`, `wav`, `flac`, `opus`, `aac`, `pcm`. |
| `speed` | float | `1.0` | 0.5..1.5. Bị bỏ qua nếu có `duration`. |
| `duration` | float? | `null` | 0.5..300 giây; đặt độ dài đích, ưu tiên hơn `speed`. |
| `options` | object | `{}` | Tinh chỉnh nâng cao OmniVoice (xem 4.3). |

Không gửi trường lạ trong `/v1/tts`: schema `extra="forbid"` → 422.

Ba ví dụ:

```bash
# Clone giọng catalog (tiếng Việt)
curl -s -X POST "$BASE_URL/v1/tts" \
  -H "Authorization: Bearer $MOJO_KEY" -H "Content-Type: application/json" \
  -H "Idempotency-Key: clone-0001" \
  -d '{"text":"Xin chào, đây là bản thử nghiệm giọng nói tiếng Việt của Mojo TTS.","voice_id":"000ed103-4f38-56bf-a455-76e33ca09484","language":"vi","response_format":"mp3"}' \
  -o out.mp3 -D out.headers

# Design giọng bằng mô tả (chỉ dùng từ khóa upstream hỗ trợ)
curl -s -X POST "$BASE_URL/v1/tts" \
  -H "Authorization: Bearer $MOJO_KEY" -H "Content-Type: application/json" \
  -d '{"text":"Hello from Mojo TTS, this is a design voice test.","instruct":"female, young adult, moderate pitch, british accent","response_format":"wav"}' \
  -o design.wav

# Auto (không voice_id, không instruct)
curl -s -X POST "$BASE_URL/v1/tts" \
  -H "Authorization: Bearer $MOJO_KEY" -H "Content-Type: application/json" \
  -d '{"text":"Chào bạn, đây là chế độ tự động.","language":"vi","response_format":"mp3"}' \
  -o auto.mp3
```

> **Lưu ý `instruct` (voice design)**: upstream chỉ chấp nhận các thuộc tính giọng cụ thể
> (giới tính, độ tuổi, pitch, accent/dialect…) cách nhau bằng dấu phẩy. Câu văn mô tả tự do
> kiểu `"A warm, calm female narrator with a gentle storytelling tone."` sẽ bị từ chối với
> `400 engine_rejected_request` (message nêu rõ token không hỗ trợ). Hãy dùng ví dụ chuẩn
> như `"female, young adult, moderate pitch, british accent"` hoặc
> `"male, middle-aged, low pitch, american accent"`. Xem thêm
> `engine/omnivoice/utils/voice_design.py` / `engine/docs/` để biết danh sách giá trị.

### 4.2. OpenAI-compatible `POST /v1/audio/speech`

Cùng auth, cùng định dạng output. Body:

```json
{
  "model": "mojo-tts-1",
  "input": "Hello from Mojo TTS.",
  "voice": "auto",
  "response_format": "mp3",
  "speed": 1.0
}
```

| Trường | Ghi chú |
|---|---|
| `input` | bắt buộc, text cần đọc (1..`MOJO_MAX_TEXT_CHARS`) |
| `voice` | `auto` (mặc định), `design` (dùng `instructions`), `design:<instruct>`, hoặc `voice_id` catalog |
| `instructions` | mô tả giọng, dùng với `voice=design` hoặc `voice=design:` |
| `model` | tùy chọn; alias OpenAI như `tts-1`, `tts-1-hd` được chấp nhận |
| `response_format` | `mp3` (mặc định), `wav`, `flac`, `opus`, `aac`, `pcm` |
| `speed`, `duration`, `language`, `options` | như native |

Trường lạ bị **bỏ qua** (không lỗi). Ví dụ:

```bash
curl -s -X POST "$BASE_URL/v1/audio/speech" \
  -H "Authorization: Bearer $MOJO_KEY" -H "Content-Type: application/json" \
  -d '{"model":"tts-1","input":"Chào bạn, đây là chế độ tự động.","voice":"auto","response_format":"mp3"}' \
  -o auto.mp3
```

Lỗi riêng: `voice=design`/`design:` thiếu mô tả → `422 missing_instructions`.

### 4.3. `options` nâng cao (OmniVoice generation)

Tất cả tùy chọn; bỏ trống = mặc định upstream. Giá trị ngoài miền → 422.

| Trường | Miền | Mặc định upstream | Ý nghĩa |
|---|---|---|---|
| `num_step` | 1..200 | 32 | Số bước diffusion; giảm để nhanh hơn (chất lượng có thể giảm). |
| `guidance_scale` | 0..20 | 2.0 | Classifier-free guidance. |
| `t_shift` | 0..2 | 0.1 | Time-step shift. |
| `layer_penalty_factor` | 0..50 | — | Phạt layer (nâng cao). |
| `position_temperature` | 0..50 | — | Nhiệt độ vị trí (nâng cao). |
| `class_temperature` | 0..50 | — | Nhiệt độ class (nâng cao). |
| `denoise` | bool | true | Làm sạch reference audio (clone). |
| `preprocess_prompt` | bool | — | Tiền xử lý prompt. |
| `postprocess_output` | bool | — | Hậu xử lý output. |
| `audio_chunk_duration` | 1..60 | — | Độ dài chunk (giây) cho text dài. |
| `audio_chunk_threshold` | 1..600 | — | Ngưỡng chia chunk. |
| `pad_duration` | 0..5 | — | Đệm đầu/cuối (giây). |
| `fade_duration` | 0..5 | — | Fade (giây). |
| `normalize_text` | bool | true | Chuẩn hóa số, ngày, giờ, tỷ lệ, đơn vị và viết tắt sang từ đọc được (vi/en); giữ nguyên thẻ `[...]`. Đặt `false` để đọc nguyên văn. |

Khuyến nghị: chỉ dùng `options` khi cần; với text dài hãy thử `num_step` thấp hơn hoặc
`audio_chunk_duration` để tránh timeout.

### 4.4. Phản hồi thành công

Status `200`, body là bytes audio. Headers quan trọng:

| Header | Ý nghĩa |
|---|---|
| `Content-Type` | `audio/mpeg` / `audio/wav` / `audio/flac` / `audio/ogg` / `audio/aac` / `audio/pcm` |
| `Content-Disposition` | `inline; filename="tts_<...>.<ext>"` |
| `Cache-Control` | `no-store` (API) |
| `X-Request-Id` | id tương quan của HTTP request (mọi response đều có) |
| `X-Mojo-Request-Id` | id bản ghi TTS (`tts_...`), dùng với `/v1/usage/requests/{id}` |
| `X-Mojo-Mode` | `auto` \| `design` \| `clone` (thực tế engine đã dùng) |
| `X-Mojo-Audio-Duration-Seconds` | thời lượng audio đầu ra (giây) |
| `X-Mojo-Processing-Ms` | thời gian engine xử lý (ms) |
| `X-Mojo-Queue-Ms` | thời gian chờ hàng đợi trước khi xử lý (ms) |
| `X-Mojo-Model` | `mojo-tts-1` |
| `X-Mojo-Quota-Limit`, `X-Mojo-Quota-Used`, `X-Mojo-Quota-Remaining`, `X-Mojo-Quota-Reset` | quota tháng UTC **sau** request (`unlimited` nếu không giới hạn) |
| `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset` | rate limit cửa sổ 60 giây (reset = giây tới khi cửa sổ mở lại) |
| `Idempotent-Replayed` | `true` khi trả lại audio đã lưu cho cùng `Idempotency-Key` |

Lưu ý quota: nếu key giới hạn 10 ký tự, request 6 ký tự đầu tiên trả
`X-Mojo-Quota-Used: 6`, `X-Mojo-Quota-Remaining: 4`. Quota tính **ký tự của các request
thành công + đang xử lý**, theo tháng dương lịch UTC. Request vượt quota bị từ chối
(`429 quota_exceeded`) và không trừ quota.

### 4.5. Idempotency (chống tạo/tính phí trùng)

Gửi `Idempotency-Key` (chuỗi tùy ý ≤ 200 ký tự, duy nhất trong phạm vi một API key):

- Cùng key + cùng payload (các trường ảnh hưởng kết quả: model, text, voice_id, instruct,
  language, format, speed, duration, options) → trả lại **cùng bytes audio** đã lưu, header
  `Idempotent-Replayed: true`; **không** gọi engine, **không** trừ quota/rate limit lần nữa.
- Cùng key + payload khác → `409 idempotency_conflict` (param `Idempotency-Key`).
- Key đang được xử lý → `409 idempotency_in_progress` + `Retry-After: 1`; chờ và retry.
- Request trước đó thất bại → được phép thử lại với cùng key + payload.
- Audio của kết quả cũ đã bị dọn do hết retention → `409 idempotency_result_unavailable`;
  tạo `Idempotency-Key` mới.
- Key rỗng/toàn khoảng trắng = không dùng idempotency; > 200 ký tự → `400 invalid_idempotency_key`.

Chiến lược retry an toàn: đặt `Idempotency-Key` cố định cho một nội dung (ví dụ UUID sinh một
lần ở client) và retry cùng key khi gặp lỗi mạng, `429`, `503`, `504`.

### 4.6. Streaming theo câu `POST /v1/tts/stream` (robot, TTFA thấp)

Dành cho hội thoại robot: văn bản được chia theo câu, **một `VoiceClonePrompt` được tái dùng**
cho toàn bộ request, và audio được phát ngay khi sinh xong từng câu thay vì đợi đủ đoạn.

- Body: **giống hệt** `POST /v1/tts` (cùng `text`, `voice_id`/`instruct`, `options`, ...).
- Chọn định dạng qua header `Accept`:
  - `application/x-ndjson` (mặc định): mỗi dòng là một JSON.
  - `text/event-stream`: SSE, mỗi event `data: <json>\n\n`.
- Response headers: `Cache-Control: no-store`, `X-Accel-Buffering: no`, `X-Mojo-Request-Id`,
  `X-Mojo-Mode`, `X-RateLimit-*`, `X-Mojo-Quota-*` (quota TTS tính theo ký tự văn bản vào,
  giống `/v1/tts`).
- Frame:
  ```json
  {"type":"chunk","index":0,"text":"Chào bạn.","audio":"<base64 PCM16 24kHz mono>","sample_rate":24000,"duration_seconds":1.12}
  {"type":"done","request_id":"req_...","audio_duration_seconds":3.4,"chunks":2}
  {"type":"error","code":"...","message":"..."}
  ```
- Client giải mã `audio` từ base64, nối theo `index` để phát liền mạch (PCM16 s16le 24 kHz mono;
  có thể phát trực tiếp qua Web Audio / gửi vào bộ đệm phát của robot). Khi xong, các chunk được
  nối và lưu thành file audio để tải lại qua `/v1/usage/requests/{id}/audio`.
- Ví dụ (Python, NDJSON):
  ```python
  import base64, json, httpx
  with httpx.Client(base_url=BASE, timeout=180.0) as client:
      client.headers["Authorization"] = f"Bearer {KEY}"
      with client.stream("POST", "/v1/tts/stream", json={
          "text": "Chào bạn. Hôm nay thời tiết thế nào?",
          "voice_id": voice_id, "language": "vi",
      }) as r:
          r.raise_for_status()
          pcm = bytearray()
          for line in r.iter_lines():
              if not line: continue
              frame = json.loads(line)
              if frame["type"] == "chunk":
                  pcm += base64.b64decode(frame["audio"])
              elif frame["type"] == "error":
                  raise RuntimeError(frame["message"])
  ```
  Với SSE, thêm `headers={"Accept": "text/event-stream"}` và đọc dòng bắt đầu bằng `data:`.

### 4.7. ASR `POST /v1/audio/transcriptions` (tính giây audio)

- Multipart form (tương thích OpenAI):
  - `file` (bắt buộc): `mp3`, `wav`, `flac`, `ogg`, `webm`, `m4a`, … tối đa
    `MOJO_ASR_MAX_FILE_BYTES` (mặc định 50 MiB; vượt → `413 payload_too_large`).
  - Tuỳ chọn: `model` (mặc định `cohere`; nhận alias `whisper-1`, `gpt-4o-transcribe`,
    `gpt-4o-mini-transcribe`, model lạ → `404 model_not_found`), `language` (vd `vi`),
    `response_format` (`json` mặc định | `text` | `srt` | `vtt` | `verbose_json`),
    `prompt`, `temperature`, `timestamp_granularities` (`word`, `segment` — với `verbose_json`).
- Request gửi xuống `mojo-asr` luôn mang `model` chuẩn (`cohere`), bất kể client dùng id hay alias.
- Response: passthrough từ `mojo-asr` (Cohere Transcribe 2.0 trên vLLM), kèm headers
  `X-Mojo-Request-Id`, `X-Mojo-Processing-Ms`, `X-Mojo-Usage-Value` (giây audio), `X-Mojo-Quota-*`,
  `X-RateLimit-*`.
- Số giây lấy từ probe file audio thực tế (fallback `kích thước / 16000`); quota riêng
  `monthly_asr_seconds_limit`, lưu vào `tts_requests` với `service='asr'`.
- Lỗi thường gặp: `400 empty_audio`, `400 asr_failed`, `503 asr_unavailable`.

```bash
curl -s -X POST "$BASE_URL/v1/audio/transcriptions" \
  -H "Authorization: Bearer $MOJO_KEY" \
  -F "file=@audio.wav" -F "language=vi" -F "response_format=json"
```

### 4.8. LLM `POST /v1/chat/completions` (tính input + output token)

- Body OpenAI-compatible: `messages`, `model` (mặc định model server; nhận alias phổ biến
  như `gpt-4o`, `gpt-4o-mini`, `gpt-4.1`, `gpt-3.5-turbo`, `o1`, `o3`, `o4-mini`; model lạ
  → `404 model_not_found`), `stream`, `temperature`, `max_tokens`, `tools`, …;
  request gửi xuống upstream luôn mang `model` thực tế; response JSON hoặc SSE passthrough
  từ `mojo-llm` (vLLM Qwen3) / LLM ngoài do admin cấu hình.
- Khi `stream: true`, server tự thêm `stream_options.include_usage=true` để lấy số token chính
  xác từ chunk cuối; nếu upstream không trả usage thì ước lượng từ input/output text.
- Quota riêng `monthly_llm_tokens_limit` = `prompt_tokens + completion_tokens`, lưu vào
  `tts_requests` với `service='llm'`; header `X-Mojo-Usage-Value` (token) ở chế độ JSON.
- Lỗi thường gặp: `400 llm_failed`, `503 llm_unavailable`.

```bash
curl -s -X POST "$BASE_URL/v1/chat/completions" \
  -H "Authorization: Bearer $MOJO_KEY" -H "Content-Type: application/json" \
  -d '{"messages":[{"role":"system","content":"Bạn là trợ lý robot ngắn gọn bằng tiếng Việt."},{"role":"user","content":"Chào bạn"}],"stream":false}'
```

## 5. Lỗi, retry & giới hạn

### 5.1. Định dạng lỗi

```json
{
  "error": {
    "code": "rate_limit_exceeded",
    "message": "Rate limit exceeded (60 requests per minute). Retry after 12 seconds.",
    "type": "rate_limit_error",
    "param": null,
    "request_id": "req_1a2b3c4d5e6f7a8b"
  }
}
```

Mọi response (kể cả lỗi validation 422 của FastAPI và lỗi 500 không bắt được) đều được bọc
envelope này và có `X-Request-Id`. Hãy log `error.code` + `error.request_id`.

### 5.2. Bảng mã lỗi thường gặp

| HTTP | `error.code` | Nguyên nhân / cách xử lý |
|---|---|---|
| 400 | `invalid_request` | Body không hợp lệ (vd thiếu `instruct` cho design). |
| 400 | `engine_rejected_request` | Engine từ chối tham số (vd `instruct` không hỗ trợ, xung đột reference/instruct). Sửa nội dung. |
| 400 | `voice_not_cloneable` (param `voice_id`) | Giọng không có sample, hoặc thiếu transcript và không lấy được transcript qua ASR. Chọn giọng khác hoặc `auto`/`design`. |
| 400 | `asr_failed` / `llm_failed` | Upstream ASR/LLM từ chối request; xem `error.message` để sửa audio/body. |
| 400 | `empty_audio` | File upload ASR rỗng. |
| 401 | `unauthenticated` | Thiếu/sai định dạng header `Authorization: Bearer ...`. |
| 401 | `invalid_api_key` | Key không tồn tại. |
| 401 | `key_revoked` / `key_expired` | Key bị thu hồi/hết hạn; xin key mới. |
| 401 | `admin_auth_required` | Admin chưa đăng nhập / cookie hết hạn. |
| 401 | `user_session_invalid` | Cookie studio hết hạn/không hợp lệ; đăng nhập lại. |
| 403 | `csrf_failed` | Thiếu/sai `X-CSRF-Token` trên request ghi của admin/user (lấy từ `/api/.../me`). |
| 404 | `model_not_found` (param `model`) | Model không hỗ trợ; dùng id/alias trong `GET /v1/models` (`mojo-tts-1`, `cohere`, `Qwen/Qwen3-14B-AWQ` hoặc alias OpenAI tương ứng). |
| 404 | `voice_not_found` (param `voice_id`) | `voice_id` không có trong catalog. |
| 404 | `request_not_found` | Request id không tồn tại hoặc thuộc key khác. |
| 404 | `audio_not_available` | Audio đã bị dọn theo retention hoặc request chưa/chưa có audio. |
| 409 | `idempotency_conflict` / `idempotency_in_progress` / `idempotency_result_unavailable` | Xem 4.5. |
| 409 | `engine_reload_not_allowed` | Admin reload engine khi engine đang ready. |
| 413 | `payload_too_large` | Body JSON vượt `MOJO_MAX_BODY_BYTES`, hoặc file ASR vượt `MOJO_ASR_MAX_FILE_BYTES`. |
| 422 | `invalid_request` (có `param`) | Validation schema (thiếu trường, sai kiểu/miền, trường lạ ở `/v1/tts`). |
| 422 | `text_too_long` | `text`/`input` vượt `MOJO_MAX_TEXT_CHARS`. Chia nhỏ text. |
| 422 | `missing_instructions` | `voice=design` nhưng thiếu `instructions`. |
| 422 | `invalid_expiry` | Admin tạo/sửa key với `expires_at` trong quá khứ. |
| 429 | `rate_limit_exceeded` | Vượt rate limit RPM (dùng chung cả 3 dịch vụ); đọc `Retry-After` (giây) và `X-RateLimit-Reset`. |
| 429 | `quota_exceeded` | Vượt quota tháng của **dịch vụ đang gọi** (TTS ký tự / ASR giây / LLM token); đọc `Retry-After`, `X-Mojo-Quota-*`, `X-Mojo-Quota-Reset`; chờ kỳ sau hoặc nhờ admin tăng hạn mức tương ứng. |
| 429 | `too_many_attempts` | Sai đăng nhập admin/user quá nhiều lần từ một IP; chờ `Retry-After`. |
| 500 | `synthesis_failed` / `audio_encoding_failed` / `audio_storage_failed` / `internal_error` | Lỗi phía server; retry sau, kèm `request_id` khi báo admin. |
| 502 | `sample_unavailable` | Không tải được mẫu giọng từ nguồn catalog; thử lại hoặc giọng khác. |
| 502 | `voices_sync_failed` | Admin sync catalog thất bại (mạng/nguồn). |
| 503 | `engine_unavailable` | Engine TTS đang load/chưa sẵn sàng/lỗi; kiểm tra `/readyz`, retry với backoff. |
| 503 | `asr_unavailable` / `llm_unavailable` | Dịch vụ `mojo-asr` / `mojo-llm` chưa sẵn sàng hoặc sai key nội bộ; kiểm tra `/health` và cấu hình admin. |
| 504 | `engine_timeout` | Suy luận vượt `MOJO_TTS_QUEUE_TIMEOUT_SECONDS`; giảm text/`num_step` hoặc thử lại. |

Request bị từ chối do rate limit/quota vẫn được ghi vào lịch sử ở trạng thái `failed` (với
`error_code` tương ứng, `http_status=429`) nhưng **không** bị trừ quota.

### 5.3. Retry & backoff

- Không retry ngay lập tức với cùng payload nếu không có `Idempotency-Key`.
- Retry được với: lỗi mạng/timeout client, `429` (theo `Retry-After`), `503`, `504`.
- Không retry vô ích với: `400`, `401`, `403`, `404`, `422` — sửa request/key trước.
- Backoff gợi ý: exponential 1s, 2s, 4s… + jitter, tối đa 3–5 lần; tôn trọng `Retry-After`.

## 6. Theo dõi usage

Tất cả endpoint dưới đây dùng Bearer key hiện tại; chỉ thấy dữ liệu của chính key đó.

| Method | Path | Mô tả |
|---|---|---|
| GET | `/v1/me` | Thông tin key (`id`, `name`, `masked_key`, `status`, `expires_at`, `usage`, `quota` (TTS), `quotas:{tts,asr,llm}`, `rate_limit`, `model`) |
| GET | `/v1/usage/summary?days=14` | Summary theo khoảng `days` (1..90): `summary`, `daily`, `by_service:{tts,asr,llm}`, `top_voices`, `by_format`, `by_mode`, `by_source`, `quota`, `rate_limit`, `period` |
| GET | `/v1/usage/requests` | Lịch sử request của key. Query: `service` (`tts`/`asr`/`llm`), `status` (`queued`/`processing`/`succeeded`/`failed`), `mode`, `format`, `voice_id`, `days`, `limit` (1..100), `offset` |
| GET | `/v1/usage/requests/{id}` | Chi tiết: thêm `service`, `usage_value` (ký tự / giây / token), `text`, `instruct`, `options`, `audio_sha256`, `timings:{queue_ms,prep_ms,processing_ms,prompt_ms,generate_ms,total_ms}`, `client_ip`, `user_agent` |
| GET | `/v1/usage/requests/{id}/audio` | Tải audio còn lưu (thêm `?download=true` để attachment). `404 audio_not_available` nếu hết retention |

Mỗi phần tử request có: `id`, `service`, `usage_value`, `status`, `mode`, `model`, `language`, `voice_id`, `voice_name`,
`response_format`, `speed`, `duration_requested`, `text_chars`, `text_preview`,
`audio_duration_seconds`, `audio_bytes`, `content_type`, `error_code`, `error_message`,
`http_status`, `queue_ms`, `processing_ms`, `total_ms`, `prompt_cache_hit`, `prompt_cache_used`,
`has_audio`, `audio_url`, `created_at`, `started_at`, `finished_at`.

Ví dụ (Python, httpx):

```python
import httpx

BASE = "https://tts.example.com"
KEY = "mjk_..."  # không hard-code trong code production; đọc từ biến môi trường

with httpx.Client(base_url=BASE, timeout=180.0) as client:
    client.headers["Authorization"] = f"Bearer {KEY}"

    # 1) Chọn một giọng clone được
    voices = client.get("/v1/voices", params={
        "language": "vi", "cloneable": True, "sort": "popular", "limit": 1,
    }).raise_for_status().json()["data"]
    voice_id = voices[0]["id"]

    # 2) Tổng hợp (idempotent)
    r = client.post(
        "/v1/tts",
        headers={"Idempotency-Key": f"chapter-1-{voice_id}-{hash('Xin chào')}"},
        json={
            "text": "Xin chào, đây là Mojo TTS.",
            "voice_id": voice_id,
            "language": "vi",
            "response_format": "mp3",
        },
    )
    r.raise_for_status()
    open("out.mp3", "wb").write(r.content)
    print(r.headers["X-Mojo-Mode"], r.headers["X-Mojo-Audio-Duration-Seconds"],
          r.headers["X-Mojo-Request-Id"])
```

Ví dụ (JavaScript, fetch trong Node 18+):

```js
const BASE = process.env.MOJO_BASE_URL;
const KEY = process.env.MOJO_API_KEY;

const res = await fetch(`${BASE}/v1/audio/speech`, {
  method: "POST",
  headers: {
    Authorization: `Bearer ${KEY}`,
    "Content-Type": "application/json",
    "Idempotency-Key": crypto.randomUUID(),
  },
  body: JSON.stringify({ model: "mojo-tts-1", input: "Hello from Mojo TTS.", voice: "auto" }),
});
if (!res.ok) {
  const { error } = await res.json();
  throw new Error(`${res.status} ${error.code}: ${error.message} (request_id=${error.request_id})`);
}
const audio = Buffer.from(await res.arrayBuffer());
```

## 7. API Admin (tóm tắt cho Agent quản trị)

Prefix `/api/admin`; xác thực bằng cookie `mojo_admin_session` (từ `POST /api/admin/login`);
mọi request ghi cần `X-CSRF-Token` (lấy từ response login hoặc `GET /api/admin/me`).
Lỗi tập trung: mọi thao tác ghi đều ghi `audit_logs`.

| Method | Path | Mô tả |
|---|---|---|
| POST | `/login` | body `{username,password}` → cookie + `csrf_token`, `expires_at`, `user` |
| POST | `/logout` | xoá cookie |
| GET | `/me` | session hiện tại + `csrf_token` + server info |
| GET | `/overview?days=14` | KPI `summary`, `daily`, `by_service`, `top_voices`, `by_format`, `by_mode`, `by_source`, `top_keys`, `keys_summary`, `recent_errors`, `recent_requests`, `engine`, `catalog`, `voice_sync_runs` |
| GET | `/keys?status=active\|revoked\|expired&q=&limit=&offset=` | danh sách key (kèm `usage`, `quotas`) |
| POST | `/keys` | tạo key: `{name, expires_in_days? hoặc expires_at?, rate_limit_rpm?, monthly_char_limit?, monthly_asr_seconds_limit?, monthly_llm_tokens_limit?, notes?}` → 201 `{api_key, key, quota, quotas}` (api_key chỉ trả ở đây) |
| GET | `/keys/{id}` | chi tiết key + usage + `quota`/`quotas` + rate_limit + recent requests + limits |
| PATCH | `/keys/{id}` | sửa `name`, `expires_at`, `rate_limit_rpm`, `monthly_char_limit`, `monthly_asr_seconds_limit`, `monthly_llm_tokens_limit`, `notes` |
| POST | `/keys/{id}/revoke` | body tùy chọn `{reason}` → thu hồi ngay (cookie user của key mất hiệu lực) |
| POST | `/keys/{id}/rotate` | tạo secret mới cho cùng key (key cũ mất hiệu lực, session cũ bị đá) → trả `api_key` mới |
| GET | `/requests?service=&status=&mode=&format=&source=&key_id=&q=&days=&limit=&offset=` | tất cả request |
| GET | `/requests/{id}` | chi tiết request (gồm `text`, `instruct`, timings, ip, agent) |
| GET | `/requests/{id}/audio?download=true` | audio đã lưu |
| GET | `/voices/status` | trạng thái catalog + sync runs gần đây |
| POST | `/voices/sync` | kích hoạt sync catalog ngay (lỗi → 502 `voices_sync_failed`) |
| GET | `/audit?action=&limit=&offset=` | audit log (actor, action, target, detail, ip, request id) |
| GET | `/system` | thông tin engine, storage, cấu hình, limits, `runtime_config` (không lộ secret) |
| GET | `/runtime-config` | cấu hình hiện tại + danh sách `llm_presets` / `asr_presets` |
| PUT | `/runtime-config` | cập nhật `{llm_mode, llm_model, llm_external_base_url, asr_model, llm_gpu_utilization, asr_gpu_utilization, default_num_step, default_speed, deploy?}`; `llm_mode='external'` áp dụng tức thì, `deploy=true` gọi GitHub Actions `workflow_dispatch` tạo lại `mojo-asr`/`mojo-llm` (cần `MOJO_DEPLOY_GITHUB_TOKEN`; thiếu → 409 `deploy_not_configured`) |
| POST | `/engine/reload` | reload engine — chỉ khi engine không ready; đang ready → 409 `engine_reload_not_allowed` |
| POST | `/playground/tts` | test TTS bằng session admin (source `playground`, không trừ quota key) |

Ví dụ rotate key:

```bash
CSRF=$(curl -s -b cookies.txt "$BASE_URL/api/admin/me" | python3 -c 'import sys,json;print(json.load(sys.stdin)["csrf_token"])')
curl -s -b cookies.txt -X POST "$BASE_URL/api/admin/keys/key_xxxxxxxx/rotate" \
  -H "X-CSRF-Token: $CSRF" -H "Content-Type: application/json" -d '{}'
```

User studio API (`/api/user`, cookie `mojo_user_session` + CSRF cho request ghi):
`POST /login` `{api_key}`, `POST /logout`, `GET /me`, `POST /tts`,
`GET /usage/summary?days=`, `GET /requests`, `GET /requests/{id}`, `GET /requests/{id}/audio`.

## 8. Vận hành & kiểm tra sức khoẻ

| Endpoint | Auth | Mô tả |
|---|---|---|
| `GET /healthz` | public | Liveness: `{"status":"ok",...}` |
| `GET /readyz` | public | Readiness: `200` khi DB + engine + catalog ok; gồm `checks.{database,engine,catalog}`. `503` nếu chưa sẵn sàng. |
| `GET /metrics` | Bearer `MOJO_METRICS_TOKEN` | Prometheus text (`mojo_*` gauges/counters). 404 nếu chưa cấu hình token. |
| `GET /openapi.json`, `/docs` | public (nếu bật docs) | OpenAPI + Swagger UI. |

Trước khi gọi TTS hàng loạt, Agent nên gọi `/readyz` (hoặc `/v1/me`) để xác nhận server sẵn
sàng và key còn hiệu lực; nếu `/readyz` trả 503, chờ và retry với backoff thay vì gửi TTS.

## 9. Best practices cho Agent

1. **Chọn giọng có mục đích**: lọc `cloneable=true`, `language=vi` (hoặc ngôn ngữ đích); nếu
   muốn giọng nam/nữ cụ thể thêm `gender`; ưu tiên `sort=popular`/`recommended`, sau đó nghe
   thử sample nếu môi trường cho phép.
2. **Giữ 1 giọng cho cả nội dung dài** để nhất quán; tạo lại từng đoạn với cùng `voice_id`.
3. **Chia text dài** ≤ `MOJO_MAX_TEXT_CHARS`; mỗi đoạn dùng một `Idempotency-Key` riêng ổn định.
4. **Xử lý 429 đúng cách**: đọc `Retry-After` (giây) cho cả `rate_limit_exceeded` và
   `quota_exceeded`, kiểm tra `X-Mojo-Quota-*` của đúng dịch vụ (ký tự / giây / token); không spam retry.
4b. **Hội thoại robot**: dùng `POST /v1/tts/stream` (NDJSON hoặc SSE) để phát audio từng câu,
   giữ TTFA thấp; đặt `options.num_step` 16..24 nếu cần nhanh hơn (admin cũng có thể đặt mặc định).
5. **Kiểm tra Content-Type** thay vì đoán định dạng; lưu file theo đuôi tương ứng
   (`mp3`, `wav`, `flac`, `opus`→`.ogg`, `aac`, `pcm`).
6. **Không gửi `scene`/`instructions` vào `/v1/tts`** (bị 422 vì extra=forbid); dùng
   `instruct` cho native hoặc `instructions` cho OpenAI endpoint.
7. **`instruct` phải dùng từ khóa chuẩn**; câu mô tả tự do dài dòng dễ bị `engine_rejected_request`.
8. **Không log API key**; lưu trong secret manager/biến môi trường. Nếu lộ, nhờ admin rotate.
9. **Dùng `X-Mojo-Request-Id`/`error.request_id`** khi debug hoặc báo lỗi; admin tra được qua
   `/admin` → Requests hoặc `GET /api/admin/requests/{id}`.
10. **Với text có ký hiệu điều khiển** (ví dụ `[laughter]`), gửi nguyên văn; chuẩn hóa số/ngày
    bật mặc định cho vi/en, dùng `options.normalize_text=false` nếu cần đọc nguyên văn.

## 10. Khắc phục sự cố nhanh

| Triệu chứng | Kiểm tra |
|---|---|
| `401 unauthenticated` | Có gửi `Authorization: Bearer mjk_...`? Sai tên header? Key có khoảng trắng? |
| `401 key_revoked` / `key_expired` | Nhờ admin cấp/rotate key; đăng nhập lại studio. |
| `404 voice_not_found` | Voice id đúng chưa? Liệt kê lại qua `/v1/voices?q=...`. |
| `400 voice_not_cloneable` | Giọng thiếu transcript và server tắt ASR, hoặc giọng không có sample. Chọn giọng `cloneable=true` khác. |
| `400 engine_rejected_request` | `instruct` không đúng từ khóa; xem message để biết token bị từ chối. |
| `422 invalid_request` | Đọc `error.param`; `/v1/tts` không nhận trường lạ. |
| `429 rate_limit_exceeded` | Giảm tần suất, chờ `Retry-After`, hoặc xin tăng `rate_limit_rpm`. |
| `429 quota_exceeded` | Kiểm tra `GET /v1/me` → `quotas.{tts,asr,llm}`; chờ kỳ mới hoặc nhờ admin tăng đúng hạn mức dịch vụ đang gọi. |
| `503 asr_unavailable` / `llm_unavailable` | Kiểm tra `mojo-asr`/`mojo-llm` trên admin → System; có thể admin vừa đổi model, chờ deploy xong rồi thử lại. |
| `503 engine_unavailable` / `504 engine_timeout` | `GET /readyz`; chờ model load xong; giảm text/`num_step`; thử lại có `Idempotency-Key`. |
| `409 idempotency_conflict` | Đang dùng lại key cho payload khác; sinh key mới. |
| `409 idempotency_in_progress` | Chờ 1s và retry cùng key. |
| `404 audio_not_available` | Audio đã hết retention (`MOJO_AUDIO_RETENTION_DAYS`) hoặc request thất bại — gọi TTS lại. |
| Web studio báo `csrf_failed` | Tải lại trang để lấy CSRF token mới qua `/api/user/me`, hoặc đăng nhập lại. |
| Ảnh/âm thanh không phát được | Kiểm tra `Content-Type` header; tên file đuôi đúng; trình duyệt hỗ trợ codec (wav/mp3 an toàn nhất). |

## 11. Ghi chú về hành vi engine

- Engine chạy **tuần tự một worker** (semaphore = 1) để bảo vệ GPU/MPS: nhiều request đồng
  thời sẽ xếp hàng, `X-Mojo-Queue-Ms` phản ánh thời gian chờ. Rate limit mặc định 60 RPM/key
  nhưng thời gian phản hồi thực tế phụ thuộc độ dài text và tốc độ máy.
- Clone lần đầu với một `voice_id` sẽ tải sample (cache đĩa), và nếu thiếu transcript thì
  transcribe bằng ASR nội bộ (`mojo-asr`); prompt đã mã hoá được cache đĩa để lần sau nhanh hơn
  (`prompt_cache_hit=true` trong request detail). Trong production, `MOJO_PREWARM_VOICE_IDS`
  prebuild sẵn prompt lúc khởi động để xoá độ trễ lạnh.
- Ba dịch vụ chạy trên cùng GPU: `mojo-tts` (OmniVoice, Whisper nội bộ tắt), `mojo-asr`
  (Cohere Transcribe 2.0, cổng 8002), `mojo-llm` (vLLM Qwen3, cổng 8000). Admin đổi model
  local qua GitHub Actions `workflow_dispatch`, không làm gián đoạn `mojo-tts`.
- Audio đầu ra được lưu trong `data/audio/` để tải lại qua API trong thời hạn retention
  (mặc định 14 ngày; `MOJO_AUDIO_RETENTION_DAYS=0` giữ vô hạn). Metadata request vẫn còn sau
  khi file audio bị dọn (`has_audio=false`, `audio_not_available`).
- Model mặc định `k2-fsa/OmniVoice`; thiết bị tự phát hiện (CUDA → XPU → MPS → CPU) hoặc ép
  bằng `MOJO_OMNIVOICE_DEVICE`. Nếu engine lỗi/không load được, `/readyz` trả 503 và TTS trả
  `503 engine_unavailable`; admin có thể xem chi tiết và reload tại `/admin` → System hoặc
  `POST /api/admin/engine/reload`.

## 12. Liên kết hữu ích

- OpenAPI JSON: `{BASE_URL}/openapi.json` — Swagger UI: `{BASE_URL}/docs`
- Hướng dẫn ngắn cho LLM: `{BASE_URL}/llms.txt`, `{BASE_URL}/AGENTS.md`, `{BASE_URL}/agent-guide.md`
- Đặc tả hệ thống: `docs/SPEC.md` — Triển khai: `docs/DEPLOYMENT.md` — Fork/upstream: `docs/UPSTREAM.md`
- Web studio: `{BASE_URL}/` — Admin: `{BASE_URL}/admin`
