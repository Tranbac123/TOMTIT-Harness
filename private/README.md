# TOMTIT harness

Lớp agent: `tomtit.agent:TomtitAgent` (Harbor 0.27.0, Python 3.12).

## Dựng image

Chạy trong thư mục giải nén của `code.zip` (nơi có `Dockerfile`):

```bash
docker build --platform linux/amd64 -t tomtit-harness:v1 .
docker save tomtit-harness:v1 | gzip > image.tar.gz
```

`requirements.txt` ghi đúng phiên bản mọi thư viện trong image. `tomtit/wheels/` chứa các gói Python được đưa vào
môi trường task bằng `upload_dir`, nên lúc chạy không cần mạng.

## Công cụ của harness

| Công cụ | Dùng khi | Cách chạy |
|---|---|---|
| `run_shell` | mọi task | Python trong container của task, chỉ đọc và ghi trong phạm vi đề cho phép |
| `read_pdf`, `view_image` | task có tài liệu, ảnh hoặc bản scan | trích chữ, hoặc cho model xem ảnh và giữ lại ghi chú |
| `web_read`, `web_submit` | task cho sẵn phiên đăng nhập web | HTTP từ trong container, chỉ theo liên kết đã thấy, mỗi biểu mẫu gửi một lần |
| `web_page` | trang web cần JavaScript | Chromium có sẵn trong container của task, chỉ trong trang của task |
| `screen`, `finish` | task giao diện | chỉ ảnh màn hình, chuột và bàn phím |

## Cấu hình

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `TOMTIT_MODEL` | `v-swift` | Model trong `VNPTAI_MODELS`, chọn theo tên, không theo thứ tự |
| `TOMTIT_REASONING` | `off` | Chế độ suy luận |
| `TOMTIT_TPM`, `TOMTIT_RPM` | `270000`, `27` | Hạn mức mỗi phút của một task ở vòng 2, có chừa biên |

Khi chạy bằng key đội của vòng 1, đặt `TOMTIT_TPM=61000` và `TOMTIT_RPM=18`.
Địa chỉ gateway và key lấy từ `self.model_connection`, không nằm trong mã nguồn hay image.
