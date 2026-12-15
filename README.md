# DiemThiCrawler 🕷️

**DiemThiCrawler** là một công cụ Python để tự động thu thập và xuất dữ liệu điểm thi (tra cứu điểm tuyển sinh vào lớp 10) từ cổng thông tin của Sở GD&ĐT Hà Tĩnh (https://hatinh.edu.vn). Công cụ này: thu thập, lưu trữ vào SQLite và xuất kết quả để xử lý/đưa vào Excel.

---

## 📋 Mục tiêu

- Tự động hóa việc lấy điểm thi theo `số báo danh` trong một dải số.
- Lưu kết quả vào cơ sở dữ liệu SQLite với khoá chính là `(sbd, mon_chuyen)` để xử lý các trường hợp cùng SBD có nhiều bản ghi.
- Xuất dữ liệu đã thu thập sang Excel bằng `SortWorker.py`.

---

## 🔧 Tính năng chính

- Tự động điều khiển trình duyệt (Playwright) để gửi truy vấn và nhận kết quả.
- Giải CAPTCHA bằng mô-đun nội bộ (`Captcha.py`) — ảnh CAPTCHA được lưu tạm dưới `captcha_images/` và bị ignore bởi Git.
- Lưu kết quả vào `data/output.sqlite3` (SQLite).
- Retry logic: cố gắng giải CAPTCHA cho mỗi SBD nhiều lần (configurable), và thực hiện nhiều vòng thử lại cho những SBD thất bại.

---

## 🛠️ Yêu cầu

- [uv](https://docs.astral.sh/uv/) để quản lý Python và thư viện (Python 3.12+, ghi trong `.python-version`).
- Các thư viện được khai báo trong `pyproject.toml`, phiên bản khoá trong `uv.lock`. Cài bằng:

```bash
uv sync
```

---

## ⚙️ Cấu hình (.env)

Sao chép `.env.example` thành `.env` rồi chỉnh các biến theo nhu cầu:

```bash
cp .env.example .env
```

Các biến quan trọng trong `.env`:

- `URL` – địa chỉ trang tra cứu (mặc định: `https://hatinh.edu.vn/tracuudiemthi_ts10`). Biến này không đổi bộ dữ liệu được tra, việc đó do `ITEM_ID` quyết định
- `ITEM_ID` – mã bộ dữ liệu (kỳ thi). Lấy ở thuộc tính `data-id` của link kỳ thi (`class="dataset-link"`) trong mã nguồn trang `URL`. Bỏ trống thì tra tuyển sinh lớp 10 năm 2026
- `START` – bắt đầu của dải SBD (mặc định: 350001)
- `END` – kết thúc của dải SBD (mặc định: 350999)
- `OUTPUT_FILE` – đường dẫn/ tên file excel đầu ra (mặc định trong `.env.example`)
- `MAX_CAPTCHA_ATTEMPTS` – số lần thử giải CAPTCHA cho một SBD trong một vòng (mặc định: 7)
- `MAX_ROUNDS` – số vòng lặp thử lại các SBD thất bại (mặc định: 3)
- `RESPONSE_TIMEOUT` – thời gian chờ (giây) để đợi phản hồi sau khi submit (mặc định: 1.0)
- `ROUND_PAUSE_MS` – tạm dừng giữa các vòng (ms)
- `FINAL_WAIT_MS` – thời gian chờ cuối trước khi đóng trình duyệt (ms)
- `MIN_DELAY`, `MAX_DELAY` – khoảng random (giây) nghỉ giữa mỗi số báo danh để giảm tải lên server

### Cấu trúc bảng (schema)

Cột của bảng kết quả, khoá chính, cách nhóm sheet và sắp xếp khi xuất Excel đều khai báo trong `.env`; biến nào bỏ trống thì dùng mặc định trong `Schema.py` (bảng điểm tuyển sinh lớp 10 hiện tại). Xem ví dụ đầy đủ trong `.env.example`.

| Biến | Ý nghĩa | Ví dụ |
|---|---|---|
| `TABLE_NAME` | Bảng SQLite chứa kết quả | `diem_thi` |
| `STATUS_TABLE_NAME` | Bảng ghi SBD đã tra xong (mặc định `<TABLE_NAME>_trang_thai`) | `trang_thai` |
| `COLUMNS` | Các cột theo thứ tự ô `<td>`, dạng `name[:label[:type[:index]]]`; `type` là `text` hoặc `number`, `index` là vị trí ô (bỏ trống = theo thứ tự) | `sbd:Số báo danh, tong:Tổng:number` |
| `KEY_COLUMN` | Cột chứa SBD (mặc định cột đầu) | `sbd` |
| `PRIMARY_KEY` | Các cột khoá chính | `sbd, mon_chuyen` |
| `EXPORT_COLUMNS` | Cột xuất ra Excel, theo thứ tự (trống = tất cả) | `sbd, ho_va_ten, tong_chuyen` |
| `GROUP_BY` | Mỗi giá trị của cột này thành một sheet (trống = một sheet) | `mon_chuyen` |
| `SORT_BY` | Khoá sắp xếp `column[:asc\|desc]`, khoá đầu ưu tiên cao nhất | `tong_chuyen:desc, ho_va_ten:asc` |
| `BOTTOM_VALUES` | Dòng có giá trị này ở cột sắp xếp bị đẩy xuống cuối | `Vắng` |
| `DEFAULT_GROUP` | Tên sheet khi không nhóm / giá trị nhóm trống | `All` |

Cột kiểu `number` được ghi vào Excel dạng số; giá trị không phải số (vd. `Vắng`) giữ nguyên và xếp sau các số. Schema sai (cột không tồn tại, trùng tên, `order` sai...) sẽ báo lỗi ngay khi khởi động. Nếu đổi `COLUMNS`/`PRIMARY_KEY` trong khi `data/output.sqlite3` đã có bảng cũ, crawler sẽ dừng và báo lệch cột: hãy đặt `TABLE_NAME`/`STATUS_TABLE_NAME` mới hoặc dùng database khác.

Lưu ý: `.env` không nên chứa thông tin nhạy cảm đã commit — file `.env.example` chỉ là mẫu.

---

## 🚀 Chạy chương trình

1. Cài phụ thuộc (uv tự tạo `.venv`):

```bash
uv sync
```

2. Luôn chạy qua `uv run`. Gõ `python Main.py` khi chưa kích hoạt `.venv` sẽ dùng Python hệ thống và báo `ModuleNotFoundError`.

3. Chuẩn bị `.env` như ý và chạy:

```bash
uv run Main.py
```

4. Kết quả: chương trình lưu dữ liệu vào `data/output.sqlite3`. Sau khi kết thúc, `Main.py` sẽ gọi `SortWorker` để xuất file Excel (theo `OUTPUT_FILE` trong `.env`).

### Chạy nhiều worker

```bash
uv run Main.py --workers 3
```

- Mỗi worker là một process riêng (session và CAPTCHA riêng), nhận từng khối `CHUNK_SIZE` số (mặc định 20) cho đến khi hết. Kết quả ghi chung vào `data/output.sqlite3`, Excel xuất một lần ở cuối.
- Hàng đợi là file tạm `data/queue_<pid>.sqlite3`, tự xoá khi chạy xong. Worker chết giữa chừng thì khối của nó được giao lại.
- `MIN_DELAY`/`MAX_DELAY` tính cho từng worker, nên tải lên server tăng theo số worker. Một worker gặp 429/502/503/504 hoặc trang "Hệ thống đang bận" thì tất cả cùng nghỉ.
- Chỉ dùng cho một máy.

---

## 📂 Cấu trúc mã nguồn (tổng quan)

```
.
├── Crawler.py         # Luồng thu thập chính: điều khiển Playwright, xử lý CAPTCHA, lưu vào SQLite
├── Captcha.py         # Tiền xử lý ảnh CAPTCHA và gọi OCR (ddddocr)
├── Main.py            # Entrypoint: load .env, khởi tạo Crawler, gọi exporter
├── Parallel.py        # Chạy nhiều worker (--workers N)
├── WorkQueue.py       # Hàng đợi chia việc giữa các worker (SQLite)
├── Schema.py          # Đọc khai báo cấu trúc bảng (cột, nhóm, sắp xếp) từ .env
├── SortWorker.py      # Nhóm/ sắp xếp/ xuất dữ liệu ra Excel theo schema
├── pyproject.toml     # Khai báo thư viện (uv)
├── uv.lock            # Phiên bản đã khoá
├── .env.example       # Mẫu biến môi trường
├── .gitignore
├── data/              # (tự tạo) Chứa output.sqlite3
├── captcha_images/    # (tự tạo) Ảnh captcha được lưu tạm
└── Run.txt            # Các ghi chú vận hành
```

---

## 📝 Ghi chú quan trọng / Troubleshooting

- Lỗi `ModuleNotFoundError`: chạy `uv sync` rồi `uv run Main.py`. Trong IDE, chọn interpreter `.venv\Scripts\python.exe`.
- Thêm thư viện mới bằng `uv add <tên>`, không dùng `pip install`.
- Nếu bạn thấy lỗi về `.body()` (Protocol error: No data found...), đã implement cơ chế bỏ qua response không đọc được và log warning — điều này là bình thường cho một số loại response không có body.
- SQLite: `data/output.sqlite3` là lưu trữ chính; sao lưu file này nếu cần giữ kết quả lâu dài.

---

## 🙏 Đóng góp

Rất hoan nghênh PR và issue. Nếu bạn muốn mở rộng (ví dụ: thay OCR, dùng external CAPTCHA service, hoặc export thêm định dạng), hãy mở issue để thảo luận trước.

---

## 🧾 Giấy phép

Dự án phát hành theo MIT License.

---

_Chúc bạn sử dụng DiemThiCrawler hiệu quả!_
