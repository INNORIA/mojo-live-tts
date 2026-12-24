# Fork OmniVoice & đồng bộ upstream

Mojo TTS không sửa trực tiếp engine upstream. Nó dùng một **fork mỏng** của OmniVoice để:

1. Có chỗ đặt lớp tích hợp ổn định (`omnivoice.serving`) mà không đụng vào code model upstream.
2. Vẫn merge được các bản cập nhật từ `k2-fsa/OmniVoice` mà không xung đột lớn.
3. Pin chính xác phiên bản engine service đang chạy qua git submodule `engine/`.

## 1. Repo & nhánh

| Repo / nhánh | Vai trò |
|---|---|
| `k2-fsa/OmniVoice` (`master`) | Upstream gốc |
| `INNORIA/Mj-OmniVoice` (`master`) | Bản sao sạch của upstream, **chỉ fast-forward** (không commit riêng) |
| `INNORIA/Mj-OmniVoice` (`mojo/main`, mặc định) | Nhánh tích hợp: code fork + `omnivoice/serving/` + workflow đồng bộ |
| Repo này (`main`) | Service Mojo TTS; `engine/` là submodule trỏ tới commit cụ thể trên `mojo/main` |

Thiết lập ban đầu (đã làm, ghi lại để tham chiếu):

```bash
git clone https://github.com/INNORIA/Mj-OmniVoice.git
cd Mj-OmniVoice
git remote add upstream https://github.com/k2-fsa/OmniVoice.git
git fetch upstream
git checkout master
git merge --ff-only upstream/master
git push origin master

# Trong repo Mojo TTS:
git submodule add -b mojo/main https://github.com/INNORIA/Mj-OmniVoice.git engine
```

## 2. Tự động (khuyến nghị)

Workflow `.github/workflows/upstream-sync.yml` trong fork chạy **hằng ngày** (cron) và có
thể bấm tay (`workflow_dispatch`):

1. Fast-forward nhánh `master` từ `upstream/master` (nếu upstream có commit mới).
2. Nếu có thay đổi, tạo PR `sync/upstream-<run>` nhắm vào `mojo/main` để review/merge.

Khi PR được merge vào `mojo/main`, bump submodule trong repo service (mục 4).

## 3. Thủ công

```bash
# --- Trong fork Mj-OmniVoice ---
git clone https://github.com/INNORIA/Mj-OmniVoice.git
cd Mj-OmniVoice
git remote add upstream https://github.com/k2-fsa/OmniVoice.git   # nếu chưa có

# 1) Đồng bộ master = upstream/master
git checkout master
git fetch upstream
git merge --ff-only upstream/master
git push origin master

# 2) Merge master vào nhánh tích hợp
git checkout mojo/main
git merge master
# Giải quyết xung đột (hiếm; thường chỉ ở docs/README hoặc serving nếu upstream đổi API).
# Không sửa code upstream để né xung đột — chuyển phần tùy biến vào omnivoice/serving/.
pip install -e ".[tn]"   # hoặc môi trường dev của engine
pytest tests/test_serving.py -q
git push origin mojo/main
```

Kiểm tra lớp serving sau khi merge:
- `ServingEngine.load(ServingConfig(...))` chạy được (load model).
- `engine.synthesize(...)` cho 3 chế độ auto / design / clone.
- `engine.describe()` đủ trường cho `/api/admin/system` và `/readyz`.
- `tests/test_serving.py` pass.

## 4. Cập nhật engine cho service Mojo TTS

Chỉ sau khi commit mới đã ở `origin/mojo/main` của fork:

```bash
# Trong repo mojo-live-tts
git -C engine fetch origin
git -C engine checkout mojo/main
git -C engine pull --ff-only
git -C engine log --oneline -1          # ghi lại commit mới
git add engine && git commit -m "Bump engine to <short-commit>"
```

Sau đó chạy kiểm thử trước khi deploy:

```bash
python3 -m pytest tests/ -q
# Smoke engine thật (máy có model/GPU, xem docs/DEPLOYMENT.md):
MOJO_ENGINE=omnivoice MOJO_OMNIVOICE_ENABLE_ASR=false python3 -m pytest tests/ -q
```

Sau khi deploy, kiểm tra `GET /readyz` → `checks.engine` là `ready` và thử một request
`/v1/tts` (clone + design) như trong `docs/AGENT_GUIDE.md`.

## 5. Quy ước khi thêm tùy biến vào fork

- Chỉ thêm vào `omnivoice/serving/`, `tests/test_serving.py`, `docs/` (tài liệu fork),
  `MOJO_FORK.md`, `.github/workflows/upstream-sync.yml`.
- **Không** sửa `omnivoice/models/`, `omnivoice/utils/`, `omnivoice/training/`, `examples/`,
  `pyproject.toml` (trừ khi bắt buộc; ghi rõ lý do trong `MOJO_FORK.md`).
- Nếu buộc phải patch code upstream: cố định commit gốc, ghi rõ trong PR, ưu tiên gửi PR
  lên `k2-fsa/OmniVoice`; sau khi upstream nhận, xoá patch khỏi fork.
- Mọi logic nghiệp vụ (API key, quota, catalog, web, usage) thuộc repo service, **không** đưa
  vào fork.
- API `omnivoice.serving` xem `engine/docs/serving.md`; mô tả fork xem `engine/MOJO_FORK.md`.

## 6. Xử lý xung đột thường gặp

| Xung đột | Cách xử lý |
|---|---|
| `README.md`, `docs/*` upstream thay đổi | Giữ bản upstream cho file gốc; tài liệu fork để riêng (`MOJO_FORK.md`, `docs/serving.md`). |
| `pyproject.toml` thêm dependency | Lấy upstream, giữ thay đổi của fork ở dưới; chạy lại test serving. |
| API `OmniVoice.generate()` / `OmniVoiceGenerationConfig` đổi | Sửa wrapper trong `omnivoice/serving/engine.py`; chạy `tests/test_serving.py` và smoke service. |
| Conflict trong `tests/` upstream | Giữ upstream cho test gốc; `test_serving.py` là file riêng của fork. |
| `master` không fast-forward được | Nghĩa là có commit lạ trên `master` của fork: `git checkout master && git reset --hard upstream/master && git push --force-with-lease origin master` (chỉ khi chắc chắn không mất commit riêng — mọi tùy biến phải nằm ở `mojo/main`). |

## 7. Pin phiên bản & rollback

- Service chạy đúng commit submodule đang stage/commit — muốn rollback engine, checkout commit
  cũ trong `engine/` rồi `git add engine && git commit`.
- Không dùng `branch = mojo/main` để tự động cập nhật khi deploy: luôn deploy theo commit đã
  pin để tái lập được lỗi.
