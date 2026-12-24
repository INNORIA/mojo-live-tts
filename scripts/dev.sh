#!/usr/bin/env bash
# Chạy Mojo TTS ở chế độ phát triển: tự sinh .env nếu chưa có, rồi khởi động uvicorn --reload.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PYTHON_BIN="$ROOT/.venv/bin/python"
fi

if [[ ! -f .env ]]; then
  echo "[dev] Chưa có .env — tạo từ .env.example với bí mật ngẫu nhiên."
  "$PYTHON_BIN" - <<'PY'
import pathlib, secrets

src = pathlib.Path(".env.example").read_text(encoding="utf-8")
secret = secrets.token_urlsafe(48)
password = "mojo-" + secrets.token_urlsafe(9)
out = src
out = out.replace("doi-mat-khau-admin", password)
out = out.replace("doi-secret-key-toi-thieu-32-ky-tu-xxxxxxxxxxxxxxxxxxxx", secret)
pathlib.Path(".env").write_text(out, encoding="utf-8")
print(f"[dev] Đã tạo .env. Mật khẩu admin tạm thời: {password}")
PY
fi

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"
# Engine fake là mặc định khi dev nếu người dùng chưa chủ động chọn engine.
echo "[dev] Khởi động http://${HOST}:${PORT} (admin: /admin, studio: /, docs: /docs)"
exec "$PYTHON_BIN" -m uvicorn app.main:app --host "$HOST" --port "$PORT" --reload
