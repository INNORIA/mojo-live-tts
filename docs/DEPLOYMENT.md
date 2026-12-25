# Triển khai production

Hướng dẫn đưa Mojo TTS lên server thật: chuẩn bị, cấu hình, chạy nền (systemd / Docker),
reverse proxy HTTPS, bảo mật, backup, nâng cấp và xử lý sự cố.

## 1. Yêu cầu

- **Python 3.11+** (3.12 cũng được), `ffmpeg` (cho mp3/opus/aac; wav/flac/pcm không cần).
- **Engine thật**: cài `pip install -e ./engine` (kéo `torch`, `transformers`, …).
  - GPU NVIDIA: cài torch bản CUDA trước theo hướng dẫn `engine/README.md`, kiểm tra
    `torch.cuda.is_available()`. Mặc định engine chọn `cuda` nếu có.
  - Apple Silicon: MPS (`MOJO_OMNIVOICE_DEVICE=mps`); ASR Whisper nên chạy CPU (mặc định
    engine tự đặt CPU cho ASR trên MPS).
  - CPU: chậm hơn nhiều; dùng cho thử nghiệm hoặc tải thấp.
- Tài nguyên gợi ý: GPU ≥ 8 GB VRAM (hoặc MPS/unified memory tương đương), RAM ≥ 16 GB,
  ổ đĩa trống ≥ 15 GB cho model + audio (audio tăng theo usage, có retention dọn định kỳ).
- Không cần Redis/Postgres: SQLite (WAL) trong `MOJO_DATA_DIR` là đủ cho một instance.

## 2. Cấu hình production

Tạo `.env` (hoặc đặt biến môi trường qua systemd/secret manager):

```dotenv
MOJO_ENV=production
MOJO_ADMIN_USERNAME=admin
MOJO_ADMIN_PASSWORD=<mật khẩu mạnh ≥ 8 ký tự>
MOJO_SECRET_KEY=<python3 -c "import secrets; print(secrets.token_urlsafe(48))">
MOJO_DATA_DIR=/var/lib/mojo-tts

# Chạy sau HTTPS reverse proxy
MOJO_COOKIE_SECURE=1
MOJO_TRUST_PROXY=1
MOJO_PUBLIC_BASE_URL=https://tts.example.com

# Engine (ASR Whisper nội bộ tắt để nhường VRAM cho mojo-asr/mojo-llm)
MOJO_ENGINE=omnivoice
MOJO_OMNIVOICE_DEVICE=cuda          # hoặc mps / cpu / để trống = auto
MOJO_OMNIVOICE_ENABLE_ASR=0
MOJO_DEFAULT_NUM_STEP=
MOJO_DEFAULT_SPEED=
MOJO_PREWARM_VOICE_IDS=
# Chỉ công bố 200 giọng đã chọn; 5 giọng featured đứng đầu /v1/voices
MOJO_VOICE_PUBLISH_FILE=/data/published-voices.json
MOJO_DEFAULT_VOICE_ID=ede99b3e-7405-5018-bf2b-2318852fdbb1
# Opt-in: TTS theo voice_id ngoài manifest (catalog vẫn 200 giọng)
MOJO_VOICE_ALLOW_UNPUBLISHED_ID=1
MOJO_TTS_QUEUE_TIMEOUT_SECONDS=300

# ASR / LLM (chạy cùng stack)
MOJO_ASR_BASE_URL=http://mojo-asr:8002/v1
MOJO_ASR_MODEL=cohere                                  # served alias của vLLM
MOJO_ASR_HF_MODEL=CohereLabs/cohere-transcribe-2.0-vllm # HF id truyền cho --model
MOJO_LLM_BASE_URL=http://mojo-llm:8000/v1
MOJO_LLM_MODEL=Qwen/Qwen3-14B-AWQ
MOJO_INTERNAL_AI_KEY=<khớp INTERNAL_AI_KEY của compose>
MOJO_DEPLOY_GITHUB_TOKEN=<PAT có quyền Actions: write để đổi model local từ admin>

# Catalog & lưu trữ
MOJO_VOICE_DATA_URL=https://s3.iz.io.vn/voice-data/voices.json
MOJO_VOICE_SYNC_INTERVAL_SECONDS=21600
MOJO_AUDIO_RETENTION_DAYS=14

# Quan sát
MOJO_LOG_LEVEL=INFO
MOJO_LOG_JSON=1
MOJO_ENABLE_DOCS=1
MOJO_METRICS_TOKEN=<token ngẫu nhiên ≥ 24 ký tự>
```

Lưu ý bắt buộc khi `MOJO_ENV=production`:
- `MOJO_ADMIN_PASSWORD` ≥ 8 ký tự và `MOJO_SECRET_KEY` ≥ 32 ký tự (nếu thiếu server từ chối
  khởi động — cố ý, để không chạy production với secret tạm).
- `MOJO_SECRET_KEY` cố định: đổi key sẽ vô hiệu hoá mọi cookie admin/user đang đăng nhập.
- `MOJO_ADMIN_PASSWORD` truyền qua secret manager, không commit vào repo.
- `MOJO_TRUST_PROXY=1` **chỉ** khi server ở sau reverse proxy tin cậy (nginx/Caddy/Traefik)
  để lấy đúng client IP và scheme HTTPS cho cookie `Secure`.

## 3. Chạy nền với systemd

```ini
# /etc/systemd/system/mojo-tts.service
[Unit]
Description=Mojo TTS
After=network-online.target
Wants=network-online.target

[Service]
Type=exec
User=mojo
Group=mojo
WorkingDirectory=/opt/mojo-live-tts
EnvironmentFile=/opt/mojo-live-tts/.env
ExecStart=/opt/mojo-live-tts/.venv/bin/python -m uvicorn app.main:app \
  --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips=127.0.0.1
Restart=on-failure
RestartSec=5
TimeoutStopSec=30
# Giới hạn file/bộ nhớ nếu cần
LimitNOFILE=65535
# Bảo vệ cơ bản (tùy chỉnh đường dẫn dữ liệu)
ReadWritePaths=/var/lib/mojo-tts

[Install]
WantedBy=multi-user.target
```

```bash
sudo useradd -r -m -d /var/lib/mojo-tts mojo
sudo mkdir -p /var/lib/mojo-tts && sudo chown mojo:mojo /var/lib/mojo-tts
sudo systemctl daemon-reload
sudo systemctl enable --now mojo-tts
curl -s http://127.0.0.1:8000/readyz
```

> Không đặt `WEB_CONCURRENCY > 1`: mỗi worker sẽ nạp một bản model (nhân VRAM). Một process
> chạy một engine tuần tự là thiết kế dự kiến. Cần throughput cao hơn → tăng máy hoặc thay
> engine bằng upstream có batching/streaming.

## 4. Docker / Docker Compose

Có sẵn `Dockerfile` và `docker-compose.yml` ở gốc repo.

```bash
cp .env.example .env    # sửa MOJO_ENV=production, mật khẩu, secret, token…
mkdir -p data && sudo chown -R 1000:1000 data

# Bản engine fake (nhẹ, kiểm tra hạ tầng/UI): mặc định compose
docker compose up -d --build

# Bản engine thật (cài torch... trong image, build lâu, image lớn):
INSTALL_ENGINE=1 docker compose build --build-arg INSTALL_ENGINE=1
INSTALL_ENGINE=1 docker compose up -d
```

- Ảnh mặc định dùng `INSTALL_ENGINE=0` (không kéo torch; nên đặt `MOJO_ENGINE=fake` khi chỉ
  muốn thử UI/API). Với `INSTALL_ENGINE=1`, image cài thêm engine; cần GPU thì dùng base CUDA
  và `deploy.resources.reservations.devices` (xem chú thích trong `docker-compose.yml`).
- Dữ liệu (`mojo.db`, audio, cache catalog, prompt cache) nằm trong volume `mojo-data`
  mount tại `/data`; container chạy user `mojo` (UID 10001).
- Container expose `8000`; đặt sau reverse proxy HTTPS như mục 5, đặt `MOJO_COOKIE_SECURE=1`.
- Kiểm tra: `curl -s http://127.0.0.1:8000/readyz`; log: `docker compose logs -f`.

### 4b. CI/CD tự động lên server GPU (GitHub Actions + GHCR)

Repo đã có sẵn pipeline:

- `.github/workflows/ci.yml` — chạy test (engine `fake`, không cần GPU) cho mọi push `main`/PR.
- `.github/workflows/deploy.yml` có hai nhánh:
  1. **Push `main` / chạy tay không có `deploy_units`**: build image `INSTALL_ENGINE=1`
     (torch CUDA cu128 + fork `engine/`), push `ghcr.io/innoria/mojo-live-tts:latest` và
     `:sha-<12 ký tự>`, SSH vào server, copy `deploy/docker-compose.prod.yml` →
     `/opt/mojo-live-tts/docker-compose.yml`, `docker compose pull && up -d`, chờ
     `http://127.0.0.1:8000/readyz` trả 200 (tối đa 10 phút), rồi xoá image cũ.
  2. **`workflow_dispatch` với `deploy_units=true`** (được gọi tự động từ nút “Áp dụng &
     triển khai” trên web admin): cập nhật `MOJO_LLM_MODEL`, `MOJO_ASR_HF_MODEL`,
     `MOJO_LLM_GPU_UTIL`, `MOJO_ASR_GPU_UTIL` trong `/opt/mojo-live-tts/.env`, tạo lại **riêng**
     `mojo-asr` và `mojo-llm` (`up -d --no-deps --force-recreate`), chờ `/health` của cả hai.
     Không build lại image TTS, không gián đoạn `mojo-tts`.

Chuẩn bị server (một lần):

```bash
# Trên server
sudo mkdir -p /opt/mojo-live-tts && sudo chown "$USER":"$USER" /opt/mojo-live-tts
# Tạo /opt/mojo-live-tts/.env (quyền 600) theo mẫu mục 2, ví dụ:
#   MOJO_ENV=production MOJO_DATA_DIR=/data MOJO_ENGINE=omnivoice
#   MOJO_OMNIVOICE_MODEL=k2-fsa/OmniVoice MOJO_OMNIVOICE_DEVICE=cuda MOJO_OMNIVOICE_DTYPE=auto
#   MOJO_OMNIVOICE_ENABLE_ASR=0
#   MOJO_ASR_BASE_URL=http://mojo-asr:8002/v1 MOJO_LLM_BASE_URL=http://mojo-llm:8000/v1
#   INTERNAL_AI_KEY=<token nội bộ> MOJO_INTERNAL_AI_KEY=<cùng token>
#   MOJO_COOKIE_SECURE=0 MOJO_TRUST_PROXY=0 (khi chỉ nghe 127.0.0.1 + tunnel HTTPS)
# Server cần Docker + compose plugin + NVIDIA Container Toolkit + GPU và
# /opt/mojo-gpu_hf_cache (cache HF dùng chung giữa TTS/ASR/LLM).
```

GitHub secrets (`Settings → Secrets and variables → Actions`):

| Secret | Giá trị |
| --- | --- |
| `DEPLOY_SSH_KEY` | Private key ed25519 của user deploy (public key đã thêm vào `~/.ssh/authorized_keys` server) |
| `DEPLOY_HOST` | IP/hostname server (ví dụ `52.87.171.6`) |
| `DEPLOY_USER` | User SSH (ví dụ `ubuntu`) |

Thêm `MOJO_DEPLOY_GITHUB_TOKEN` vào `/opt/mojo-live-tts/.env` (PAT classic/fine-grained có
quyền `Actions: write` trên `INNORIA/mojo-live-tts`) để web admin gọi `workflow_dispatch`.

Lưu ý vận hành:
- Compose production gồm **3 dịch vụ dùng chung 1 GPU**: `mojo-tts` (bind `127.0.0.1:8000`,
  name `mojo-live-tts`, ~2–3 GB VRAM), `mojo-asr` (port nội bộ 8002, image
  `vllm/vllm-openai:cohere-asr-v2`, `--gpu-memory-utilization` mặc định `0.32`,
  `--max-num-seqs 32`, `--max-num-batched-tokens 4096`), `mojo-llm`
  (port nội bộ 8000, `--gpu-memory-utilization` mặc định `0.55`). Cả ba join network ngoài
  `mojo-gpu_default` với alias tương ứng; dùng chung cache HF `/opt/mojo-gpu_hf_cache`
  (cần `sudo chmod -R a+rwX /opt/mojo-gpu_hf_cache` vì `mojo-tts` chạy với uid 10001,
  còn vLLM chạy root). Nếu network chưa tồn tại: `docker network create mojo-gpu_default`.
- Stack `/opt/mojo-gpu` chỉ giữ `gateway`, `cloudflared`, `searxng`; gateway trỏ
  `STT_BASE_URL=http://mojo-asr:8002/v1`, `LLM_BASE_URL=http://mojo-llm:8000/v1`,
  `TTS_BASE_URL=http://mojo-tts:8000/v1` với `TTS_MODEL=mojo-tts-1`, đồng thời ngừng các
  container `asr`/`llm`/`tts` cũ để tránh tranh VRAM.
- GHCR package phải public để server pull không cần login; nếu để private, thêm bước
  `docker login ghcr.io` bằng PAT trên server hoặc trong workflow.
- `MOJO_OMNIVOICE_ENABLE_ASR=0` bắt buộc trong production để không nạp Whisper vào VRAM;
  transcript cho giọng thiếu được hỏi qua `mojo-asr` (Cohere).
- Cân bằng VRAM (RTX PRO 4500 Blackwell 32,6 GB): mặc định ~27–28 GB đã dùng, ~4–5 GB trống.
  Nếu cần thêm đầu, chọn `CohereLabs/cohere-transcribe-2.0-nano-vllm`, `Qwen/Qwen3-8B-AWQ`,
  hoặc giảm `MOJO_LLM_GPU_UTIL`/`MOJO_ASR_GPU_UTIL` trên web admin rồi “Áp dụng & triển khai”.
  Lưu ý `--gpu-memory-utilization` của vLLM tính theo **toàn bộ VRAM** rồi trừ phần các container
  khác đang giữ: với `max-num-seqs 1024` / `max-num-batched-tokens 16384`, profiling encoder của
  Cohere ASR cần ~4,5 GB activation nên không còn đủ block KV (`ValueError: No available memory
  for the cache blocks`); giảm xuống `32` / `4096` và `MOJO_ASR_GPU_UTIL=0.32` để ASR khởi động
  ổn định (~150 s lần đầu do FlashInfer autotune).
- FlashInfer không dùng được trên SM 12.0 / CUDA 12.8 (`FlashInfer requires GPUs with sm75 or
  higher`); không bật trong image vLLM.
- Deploy chạy nền `docker compose`; nếu bước chờ `/readyz` timeout, xem
  `docker compose -f /opt/mojo-live-tts/docker-compose.yml logs --tail 120`.

### 4c. Đưa web ra Internet khi server chỉ bind loopback

- **Cloudflare named tunnel** (khuyến nghị): thêm public hostname trong dashboard Cloudflare
  Zero Trust → tunnel hiện có → route tới `http://mojo-tts:8000` (container trong network
  `mojo-gpu_default`). Khi có HTTPS domain, đổi `.env` thành `MOJO_COOKIE_SECURE=1`,
  `MOJO_TRUST_PROXY=1`, `MOJO_PUBLIC_BASE_URL=https://<domain>` và restart.
- **Cloudflare quick tunnel** (tạm thời, URL đổi mỗi lần tạo container):
  ```bash
  docker run -d --name mojo-tts-tunnel --network host --restart unless-stopped \
    cloudflare/cloudflared:latest tunnel --no-autoupdate --url http://127.0.0.1:8000
  docker logs mojo-tts-tunnel 2>&1 | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | head -1
  ```
- **SSH tunnel** (debug/nội bộ): `ssh -L 8000:127.0.0.1:8000 ubuntu@<server>` rồi mở
  `http://127.0.0.1:8000/`.

## 5. Reverse proxy HTTPS

Ví dụ nginx (TLS kết thúc ở nginx):

```nginx
server {
    listen 443 ssl http2;
    server_name tts.example.com;

    ssl_certificate     /etc/letsencrypt/live/tts.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/tts.example.com/privkey.pem;

    client_max_body_size 55m;         # ≥ MOJO_ASR_MAX_FILE_BYTES (50 MiB) cho /v1/audio/transcriptions

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Request-Id $request_id;
        proxy_read_timeout 360s;      # ≥ MOJO_TTS_QUEUE_TIMEOUT_SECONDS + encode
        proxy_send_timeout 360s;
    }
}
server {
    listen 80;
    server_name tts.example.com;
    return 301 https://$host$request_uri;
}
```

Caddy tương đương:

```
tts.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Lưu ý:
- `proxy_read_timeout` phải đủ lớn cho text dài/`num_step` cao (mặc định timeout engine 300s).
- Giữ `Host` và `X-Forwarded-*`; nếu không dùng proxy, bỏ `MOJO_TRUST_PROXY` và `--proxy-headers`.
- Nếu có CDN/WAF phía trước, giới hạn body tối thiểu bằng `MOJO_MAX_BODY_BYTES`.
- `/admin` nên giới hạn IP/VPN nếu có thể; API `/v1/*` mở theo nhu cầu.

## 6. Bảo mật & vận hành

- **Secrets**: chỉ trong `.env` (quyền `600`, chủ sở hữu user chạy service) hoặc secret
  manager; không commit. `.gitignore` đã loại `.env`, `data/`, log.
- **HTTPS bắt buộc**: `MOJO_COOKIE_SECURE=1`; HSTS thêm ở reverse proxy.
- **API key**: chỉ hiện một lần khi tạo/rotate; cấp key theo mục đích (mỗi khách/tích hợp một
  key), đặt `expires_at`/`rate_limit_rpm` và ba hạn mức tháng riêng
  `monthly_char_limit` (TTS), `monthly_asr_seconds_limit` (ASR), `monthly_llm_tokens_limit`
  (LLM); thu hồi ngay khi lộ hoặc hết dùng. Kiểm tra key nào đang dùng ở `/admin` → Keys/Usage.
- **Admin**: mật khẩu mạnh, không dùng chung; xem `/admin` → Audit để rà thao tác đăng nhập
  thất bại/thu hồi key. Có throttle thử đăng nhập theo IP.
- **Docs/Metrics**: `/openapi.json` + `/docs` công khai khi `MOJO_ENABLE_DOCS=1` (bật mặc định
  cho Agent); nếu không muốn lộ API surface, đặt `MOJO_ENABLE_DOCS=0`. `/metrics` chỉ trả dữ
  liệu khi đặt `MOJO_METRICS_TOKEN` và gọi kèm `Authorization: Bearer <token>`.
- **Giới hạn**: `MOJO_MAX_TEXT_CHARS`, `MOJO_DEFAULT_RATE_LIMIT_RPM`,
  `MOJO_DEFAULT_MONTHLY_CHAR_LIMIT`, `MOJO_DEFAULT_MONTHLY_ASR_SECONDS_LIMIT`,
  `MOJO_DEFAULT_MONTHLY_LLM_TOKENS_LIMIT` (để trống = không giới hạn), `MOJO_MAX_BODY_BYTES`,
  `MOJO_ASR_MAX_FILE_BYTES`.
- **Dữ liệu audio**: `MOJO_AUDIO_RETENTION_DAYS` (mặc định 14; 0 = giữ mãi). Cleanup chạy nền
  mỗi `MOJO_CLEANUP_INTERVAL_SECONDS` (mặc định 3600), xoá file cũ và set `audio_path=NULL`
  nhưng giữ metadata request.

## 7. Giám sát & log

- `GET /healthz` — process sống; `GET /readyz` — DB + engine + catalog sẵn sàng (200) hay
  chưa (503, kèm `checks`). Dùng `/readyz` cho load balancer/uptime check.
- `GET /metrics` (Bearer token) — Prometheus text: `mojo_*` gauges cho engine/catalog/requests/
  keys/uptime + counter/histogram request TTS.
- `MOJO_LOG_JSON=1` xuất log JSON (uvicorn + app logger `mojo.*`), tiện gửi Loki/ELK.
- `/admin` → Overview: request, ký tự, giây ASR, token LLM, thời lượng audio, tỉ lệ thành công,
  latency trung bình/p95, chuỗi theo ngày, top voice/key, phân bổ theo dịch vụ, lỗi gần đây,
  trạng thái engine/catalog, sync runs.
- `/api/admin/audit` hoặc `/admin` → Audit: đăng nhập admin (kể cả thất bại), tạo/sửa/thu hồi/
  rotate key, sync catalog, reload engine, cập nhật `runtime_config`, playground.

## 8. Backup & khôi phục

Dữ liệu cần backup nằm trong `MOJO_DATA_DIR`:
- `mojo.db` (cùng `-wal`/`-shm` nếu đang chạy) — nguồn sự thật: API keys, request/usage, audit,
  catalog giọng, idempotency.
- `audio/` — file audio đầu ra (có thể bỏ qua nếu chấp nhận mất audio cũ; retention ngắn).
- `cache/` — `voices.json` và sample giọng (tự tải lại được).
- `prompts/` — prompt cache của engine (tự tạo lại; mất chỉ làm request đầu chậm).

Ví dụ backup SQLite nhất quán khi đang chạy:

```bash
sqlite3 /var/lib/mojo-tts/mojo.db ".backup '/backup/mojo-$(date +%F).db'"
# hoặc dừng service rồi tar cả thư mục:
sudo systemctl stop mojo-tts
tar czf /backup/mojo-$(date +%F).tgz -C /var/lib mojo-tts
sudo systemctl start mojo-tts
```

Khôi phục: dừng service → chép `mojo.db` (và `audio/` nếu có) vào `MOJO_DATA_DIR` → khởi động
→ kiểm tra `/readyz`. Key vẫn dùng được vì DB giữ hash; `MOJO_SECRET_KEY` phải giữ nguyên nếu
muốn cookie cũ còn hiệu lực (không bắt buộc — mọi người chỉ cần đăng nhập lại).

## 9. Nâng cấp

```bash
cd /opt/mojo-live-tts
sudo systemctl stop mojo-tts
git pull --ff-only
git submodule update --init --recursive
.venv/bin/pip install -e ".[dev]"          # khi dependency service đổi
.venv/bin/pip install -e ./engine          # khi engine/bump submodule (torch đã có sẵn)
.venv/bin/python -m pytest tests/ -q
sudo systemctl start mojo-tts
curl -s http://127.0.0.1:8000/readyz
```

- Schema SQLite được tạo/mở rộng tự động khi khởi động (`Database.init`); nên backup trước
  khi nâng cấp lớn.
- Engine mới: xem `docs/UPSTREAM.md`; smoke test `/v1/tts` (clone + design) sau khi nâng cấp.
- Rollback: `git checkout <tag/commit cũ> && git submodule update` rồi khởi động lại; backup
  DB nếu bản mới đã migrate dữ liệu.

## 10. Xử lý sự cố

| Hiện tượng | Nguyên nhân thường gặp | Cách xử lý |
|---|---|---|
| Server không khởi động, log `MOJO_ADMIN_PASSWORD ...` / `MOJO_SECRET_KEY ...` | Thiếu secret production | Đặt biến trong `.env`/systemd; đủ độ dài |
| `/readyz` 503, `checks.engine` = `error`/`loading` | Model đang tải, thiếu VRAM/OOM, lỗi CUDA/torch | Xem log `mojo.engine`; giảm tải/đặt `MOJO_OMNIVOICE_DEVICE=cpu` để thử; kiểm tra `pip show torch`; bật lại ASR nếu thiếu RAM; admin `POST /api/admin/engine/reload` sau khi sửa |
| `engine_rejected_request` khi design | `instruct` không theo từ khóa chuẩn | Dùng `"female, young adult, moderate pitch, british accent"`… |
| `voice_not_cloneable` | Thiếu transcript + không gọi được ASR nội bộ | Chọn giọng `has_transcript=true` hoặc kiểm tra `mojo-asr` `/health` |
| `audio_encoding_failed` cho mp3/opus/aac | Thiếu `ffmpeg` | `apt install ffmpeg` / `apk add ffmpeg`; wav/flac/pcm không cần ffmpeg |
| `/readyz` 503, `checks.catalog` lỗi | Chưa sync được `voices.json`, chưa có cache | Kiểm tra mạng tới `MOJO_VOICE_DATA_URL`; cache cũ vẫn dùng nếu có; admin Sync lại; lần đầu cần mạng để có catalog |
| `sample_unavailable` | Không tải được sample từ S3 | Kiểm tra mạng/DNS; thử lại; chọn giọng khác |
| 503 `asr_unavailable` / `llm_unavailable` | `mojo-asr` / `mojo-llm` chưa sẵn sàng hoặc sai `INTERNAL_AI_KEY` | `docker compose ps` + `logs mojo-asr mojo-llm`; kiểm tra `/health` và key nội bộ |
| 429 hàng loạt | Vượt rate limit hoặc quota riêng của TTS/ASR/LLM | Xem header `X-Mojo-Quota-*`; tăng hạn mức dịch vụ tương ứng trên key hoặc tạo thêm key |
| `504 engine_timeout` | Text dài, `num_step` cao, hàng đợi lâu | Tăng `MOJO_TTS_QUEUE_TIMEOUT_SECONDS`, giảm text/`num_step`, tăng `proxy_read_timeout` |
| Ổ đĩa đầy | Audio không được dọn hoặc retention = 0 | Đặt `MOJO_AUDIO_RETENTION_DAYS` > 0; kiểm tra cleanup trong log; dọn tay `audio/` cũ |
| Login admin lỗi `too_many_attempts` | Thử sai nhiều lần cùng IP | Chờ hết cửa sổ throttle hoặc khởi động lại (reset bộ nhớ limiter) |
| Cookie không gửi qua HTTPS | Thiếu `Secure` hoặc sai proxy | `MOJO_COOKIE_SECURE=1`, `MOJO_TRUST_PROXY=1`, forward `X-Forwarded-Proto` |

Kiểm tra nhanh:

```bash
curl -s http://127.0.0.1:8000/healthz
curl -s http://127.0.0.1:8000/readyz | python3 -m json.tool
curl -s http://127.0.0.1:8000/v1/voices?limit=1 | python3 -m json.tool | head
journalctl -u mojo-tts -n 100 --no-pager         # hoặc docker compose logs -f
```
