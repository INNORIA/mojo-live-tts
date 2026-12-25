# AGENTS.md — Mojo (TTS · ASR · LLM)

Hướng dẫn dành cho AI Agent / lập trình viên tự động làm việc với dịch vụ **Mojo** (TTS OmniVoice
có streaming, ASR Cohere, LLM Qwen3).
Bản đầy đủ (bảng lỗi chi tiết, ví dụ, best practices): `docs/AGENT_GUIDE.md` (trên server:
`GET /agent-guide.md`; OpenAPI: `GET /openapi.json`; bản ngắn: `GET /llms.txt`).
Trong repo này, `AGENTS.md` cũng là hướng dẫn để Agent phát triển/thay đổi mã nguồn.

## 1. Gọi API (khi là client)

- **Base URL**: lấy từ môi trường/người dùng (ví dụ `http://127.0.0.1:8000`). Không đoán domain.
- **Auth**: `Authorization: Bearer mjk_...`. Key do admin cấp; không bao giờ in lại key đầy đủ
  trong log/chat. Thiếu là `401 unauthenticated`, sai là `401 invalid_api_key`.
- **Sẵn sàng**: gọi `GET /readyz` (public, 200 = ok) trước khi chạy hàng loạt. Không cần auth.
- **Model** (`GET /v1/models`, `GET /v1/models/{id}` — 3 service đang chạy):
  TTS `mojo-tts-1` (alias `mojo-tts`, `omnivoice`, `tts-1`, `tts-1-hd`);
  ASR `cohere` (alias OpenAI `whisper-1`, `gpt-4o-transcribe`, `gpt-4o-mini-transcribe`);
  LLM `Qwen/Qwen3-14B-AWQ` (alias OpenAI `gpt-4o`, `gpt-4o-mini`, `gpt-4.1`, `gpt-3.5-turbo`,
  `o1`, `o3`, `o4-mini`, ...). Model lạ → `404 model_not_found` theo envelope OpenAI.
  Có thể dùng chung `base_url` + một key cho OpenAI SDK (`audio.speech.create`,
  `audio.transcriptions.create`, `chat.completions.create`).

### Endpoint chính

| Mục đích | Request |
|---|---|
| Danh sách / chi tiết model | `GET /v1/models`, `GET /v1/models/{model_id}` (`{model_id:path}` nhận cả `Qwen/Qwen3-14B-AWQ`) |
| Tổng hợp (native, khuyến nghị) | `POST /v1/tts` JSON → bytes audio |
| Streaming theo câu (robot, độ trễ thấp) | `POST /v1/tts/stream` JSON → NDJSON (default) hoặc SSE (`Accept: text/event-stream`) |
| Tổng hợp (OpenAI SDK) | `POST /v1/audio/speech` JSON → bytes audio |
| ASR (nhận diện giọng nói) | `POST /v1/audio/transcriptions` multipart `file` → JSON/text (tính **giây audio**) |
| LLM (chat, JSON/SSE) | `POST /v1/chat/completions` JSON → JSON hoặc SSE (tính **input+output token**) |
| Tìm giọng | `GET /v1/voices?language=vi&cloneable=true&gender=female&sort=popular&limit=20` |
| Chi tiết giọng / nghe thử | `GET /v1/voices/{id}`, `GET /v1/voices/{id}/sample` |
| Bộ lọc khả dụng | `GET /v1/voices/facets` |
| Kiểm tra key + quota | `GET /v1/me` (`quota` = TTS, `quotas` = cả 3 dịch vụ) |
| Usage | `GET /v1/usage/summary?days=14` (có `by_service`), `GET /v1/usage/requests?service=asr`, `GET /v1/usage/requests/{id}` |
| Tải audio cũ | `GET /v1/usage/requests/{id}/audio` |

Catalog chỉ công bố các `voice_id` trong `MOJO_VOICE_PUBLISH_FILE` (mặc định
`MOJO_DEFAULT_VOICE_ID` = `ede99b3e-7405-5018-bf2b-2318852fdbb1`, "Nhi - Southern Vietnamese News").
5 giọng `featured_voice_ids` đứng đầu `GET /v1/voices`; cập nhật manifest để bổ sung/đổi mặc định,
không cần sửa code hay restart. Khi bật `MOJO_VOICE_ALLOW_UNPUBLISHED_ID=1`, `/v1/tts`,
`/v1/audio/speech`, `/v1/tts/stream` cũng chấp nhận `voice_id` bất kỳ có trong voice DB đã sync
(vẫn đủ auth/quota/audit); `/v1/voices*` giữ nguyên danh sách publish.

Chưa có `/v1/agent/converse`: Robot Agent ghép luồng ASR → LLM → `/v1/tts/stream` theo câu.
Một API key dùng cho cả 3 dịch vụ, nhưng **quota tháng tính riêng**: TTS = ký tự, ASR = giây
audio, LLM = token; `429 quota_exceeded` kèm `X-Mojo-Quota-*` của dịch vụ tương ứng.

### Body `POST /v1/tts`

```json
{
  "model": "mojo-tts-1",
  "text": "Nội dung cần đọc",
  "voice_id": "000ed103-4f38-56bf-a455-76e33ca09484",
  "language": "vi",
  "response_format": "mp3",
  "speed": 1.0
}
```

- Mode: `clone` = có `voice_id`; `design` = có `instruct`; `auto` = không có cả hai.
  `voice_id` + `instruct` cùng lúc → 422. `/v1/tts` **không nhận trường lạ** (extra=forbid).
- `text`: 1..`max_text_chars` (mặc định 5000). `response_format`: `mp3` (default), `wav`,
  `flac`, `opus`, `aac`, `pcm`. `speed` 0.5..1.5; `duration` 0.5..300s (ưu tiên hơn `speed`).
- `instruct` (design) phải dùng từ khóa chuẩn của OmniVoice, ví dụ
  `"female, young adult, moderate pitch, british accent"`. Câu mô tả tự do dài dòng →
  `400 engine_rejected_request`.
- OpenAI `/v1/audio/speech`: `{input, voice, model?, response_format?, speed?, instructions?}`;
  `voice` = `auto` | `design` | `design:<instruct>` | `<voice_id>`; trường lạ bị bỏ qua.
- `POST /v1/tts/stream` nhận cùng body, chia câu và phát `chunk` với `audio` = base64 PCM16
  24 kHz mono: `{"type":"chunk","index":0,"text":"...","audio":"...","sample_rate":24000,
  "duration_seconds":...}`, cuối là `{"type":"done",...}` hoặc `{"type":"error",...}`.
  NDJSON mặc định; `Accept: text/event-stream` → SSE. Nối `audio` theo `index` để phát liền mạch.

### Chọn giọng clone

1. `GET /v1/voices?language=<lang>&cloneable=true&sort=popular&limit=5`.
2. Chỉ dùng `voice_id` có `cloneable=true`. Với `sample.has_transcript=false`, server lấy
   transcript qua ASR nội bộ (`MOJO_ASR_BASE_URL`) hoặc engine ASR (`MOJO_OMNIVOICE_ENABLE_ASR=1`)
   rồi cache; nếu cả hai không có → `400 voice_not_cloneable`, chọn giọng khác hoặc dùng
   `design`/`auto`.
3. Giọng ví dụ tiếng Việt nam, có transcript: `000ed103-4f38-56bf-a455-76e33ca09484` ("Anh Dũng").
   Luôn có thể khám phá lại catalog thay vì hard-code id.

### Kết quả thành công

`200` + bytes audio; `Content-Type` theo format (`audio/mpeg`, `audio/wav`, `audio/flac`,
`audio/ogg` cho opus, `audio/aac`, `audio/pcm`). Header hữu ích: `X-Mojo-Request-Id`,
`X-Mojo-Mode`, `X-Mojo-Audio-Duration-Seconds`, `X-Mojo-Processing-Ms`, `X-Mojo-Queue-Ms`,
`X-Mojo-Quota-*`, `X-RateLimit-*`, `Idempotent-Replayed`. Ghi file theo đuôi đúng
(`opus` → `.ogg`).

### Lỗi & retry

- Mọi lỗi là JSON: `{"error":{"code","message","type","param","request_id"}}`; mọi response có
  `X-Request-Id`. Log `code` + `request_id`, không chỉ status.
- Retry được (có `Idempotency-Key`): lỗi mạng, `429` (theo `Retry-After`), `503`, `504`.
  Không retry: `400`, `401`, `403`, `404`, `422` — sửa request/key.
- `429 rate_limit_exceeded` = vượt RPM; `429 quota_exceeded` = vượt hạn mức tháng của **dịch vụ
  đang gọi** (TTS ký tự / ASR giây / LLM token; xem `X-Mojo-Quota-*`, `X-Mojo-Quota-Reset`).
  Cả hai đều có `Retry-After` giây.
- `409 idempotency_conflict` = cùng `Idempotency-Key` khác payload; `409 idempotency_in_progress`
  = chờ 1s rồi retry cùng key; `409 idempotency_result_unavailable` = audio cũ đã hết retention.
- Gửi `Idempotency-Key: <ổn định, ≤200 ký tự>` cho mỗi nội dung; retry cùng key + cùng payload
  trả lại audio cũ (`Idempotent-Replayed: true`), không trừ quota thêm.
- Các mã khác: `unauthenticated`, `invalid_api_key`, `key_revoked`, `key_expired`,
  `model_not_found`, `voice_not_found`, `voice_not_cloneable`, `engine_rejected_request`,
  `text_too_long`, `missing_instructions`, `engine_unavailable` (503),
  `engine_timeout` (504), `sample_unavailable` (502), `asr_unavailable`/`llm_unavailable` (503),
  `asr_failed`/`llm_failed` (400), `empty_audio` (400), `payload_too_large` (413).

### Ví dụ tối thiểu

```bash
curl -s "$BASE_URL/readyz"
curl -s "$BASE_URL/v1/models"
curl -s "$BASE_URL/v1/voices?language=vi&cloneable=true&limit=3"
curl -s -X POST "$BASE_URL/v1/tts" \
  -H "Authorization: Bearer $MOJO_KEY" -H "Content-Type: application/json" \
  -H "Idempotency-Key: job-0001" \
  -d '{"text":"Xin chào, đây là Mojo TTS.","voice_id":"000ed103-4f38-56bf-a455-76e33ca09484","language":"vi","response_format":"mp3"}' \
  -o out.mp3 -D out.headers

# Streaming audio theo câu (NDJSON)
curl -N -X POST "$BASE_URL/v1/tts/stream" \
  -H "Authorization: Bearer $MOJO_KEY" -H "Content-Type: application/json" \
  -d '{"text":"Chào bạn. Hôm nay thời tiết thế nào?","voice_id":"000ed103-4f38-56bf-a455-76e33ca09484"}'

# ASR & LLM (dùng chung key, quota riêng; alias OpenAI được ánh xạ sang model đang chạy)
curl -s -X POST "$BASE_URL/v1/audio/transcriptions" \
  -H "Authorization: Bearer $MOJO_KEY" -F "file=@audio.wav" -F "language=vi" -F "model=whisper-1"
curl -s -X POST "$BASE_URL/v1/chat/completions" \
  -H "Authorization: Bearer $MOJO_KEY" -H "Content-Type: application/json" \
  -d '{"model":"gpt-4o-mini","messages":[{"role":"user","content":"Xin chào"}]}'
```

Với OpenAI Python SDK, đặt `base_url="$BASE_URL/v1"`, `api_key="$MOJO_KEY"` và dùng
`model="tts-1"` / `"whisper-1"` / `"gpt-4o-mini"` cho 3 dịch vụ; alias được ánh xạ sang
model GPU thực tế (`mojo-tts-1`, `cohere`, `Qwen/Qwen3-14B-AWQ`) ở `app/models.py`.

## 2. Phát triển repo này (khi là coding agent)

- Stack: Python 3.11, FastAPI, SQLAlchemy 2 async + SQLite (WAL), httpx, soundfile, numpy;
  frontend HTML/Jinja2 + vanilla JS (không build step). Engine thật ở submodule `engine/`
  (fork `INNORIA/Mj-OmniVoice`, nhánh `mojo/main`), import qua `omnivoice.serving`.
- Đặc tả là hợp đồng: `docs/SPEC.md`. Mọi thay đổi hành vi API phải cập nhật đặc tả + test +
  `docs/AGENT_GUIDE.md`/`AGENTS.md`/`llms.txt` nếu ảnh hưởng Agent.
- Chạy test (không cần GPU/model): `python3 -m pytest tests/ -q` (86 test, engine `fake`);
  serving fork: `PYTHONPATH=engine python3 -m pytest engine/tests/test_serving.py -q` (12 test).
  Test dùng fixture trong `tests/conftest.py` (`app`, `client`, `services`, `mock`).
- Cấu hình qua `MOJO_*` trong `app/config.py`; thêm biến mới phải cập nhật `.env.example`,
  `README.md`, `docs/DEPLOYMENT.md` và test nếu liên quan.
- Xử lý lỗi: luôn raise `APIError(status, code, message, type=..., param=...)` từ
  `app/errors.py` để giữ envelope thống nhất; không trả JSON lỗi tự chế.
- Xác thực: admin/user dùng cookie HMAC + CSRF (`app/security.py`, `app/deps.py`); API dùng
  `require_bearer`. Request ghi của admin/user phải dùng dependency `require_*_write` để kiểm
  tra CSRF. Mọi thao tác ghi admin gọi `write_audit`.
- TTS: mọi đường vào (API, user studio, playground) đi qua `TTSService.execute` (hoặc
  `prepare_stream`/`stream_frames` cho `/v1/tts/stream`) với `TTSJob` từ
  `build_native_job`/`build_openai_job`; không gọi engine trực tiếp trong router.
- ASR/LLM: mọi request đi qua `UnitService` (`app/units.py`) để dùng chung rate limit, kiểm tra
  quota riêng theo dịch vụ và ghi `tts_requests.service`/`usage_value`; không proxy trực tiếp.
- Dữ liệu: thời gian lưu UTC naive (`app/timeutil.py`); audio lưu dưới
  `settings.audio_dir/YYYY/MM/<request_id>.<ext>`; không trả đường dẫn nội bộ ra client.
- Frontend: gọi API qua helper `window.Mojo` (`static/common.js`); CSRF lấy từ `/me`; giữ
  selector/ID khớp với `templates/admin.html` / `templates/user.html`.
- Không sửa lõi upstream trong `engine/omnivoice/` (chỉ `engine/omnivoice/serving/` và
  `engine/docs/`, `engine/tests/test_serving.py`); xem `docs/UPSTREAM.md` trước khi bump
  submodule. Không commit `.env`, `data/`, `__pycache__`.
