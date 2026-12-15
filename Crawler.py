import os
import re
import json
import time
import base64
import random
import sqlite3
import binascii
from contextlib import closing
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup, SoupStrainer

from Captcha import read_captcha
from Schema import Schema, SchemaError, load_schema

CAPTCHA_FIELDS = ("captcha_code", "captcha_check", "BDC_UserSpecifiedCaptchaId")

THROTTLE_STATUSES = (429, 502, 503, 504)
MAX_BACKOFF_SECONDS = 300.0
# Trang "Hệ thống đang bận" của cổng được trả kèm HTTP 200, chỉ nhận ra được qua nội dung
BUSY_MARKER = b"502 bad gateway"


class ServerBusyError(Exception):
    """Server trả trang báo bận thay cho nội dung được yêu cầu."""

# Trang trả về khi SBD không tồn tại: không có bảng, chỉ có dòng thông báo này
NOT_FOUND_TEXT = "Không tìm thấy kết quả tìm kiếm"

_IMG_MAGIC = (b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"BM", b"RIFF")

# Request mà nút tìm kiếm trên trang gửi đi (tải lại module Content.Listing).
# 1016 là id module do trình duyệt tự cấp khi nạp bảng kết quả.
SEARCH_PATH = (
    "/?module=Content.Listing&moduleId=1016&cmd=redraw&url_mode=rewrite"
    "&submitFormId=1016&page=&site=32982"
)
# Field cố định của POST; keyword (SBD), securityToken và CAPTCHA được thêm khi gửi
SEARCH_FIELDS = {
    "service": "Content.Decl.DataSet.Grouping.select",
    "itemId": "6a460ec2f27bb143f004ca12",   # mặc định: TS lớp 10 năm 2026, đổi bằng ITEM_ID
    "layout": "Decl.DataSet.Detail.default",
    "type": "Decl.DataSet",
    "gridModuleParentId": "16",
    "moduleParentId": "-1",
    "modulePosition": "0",
    "itemsPerPage": "1000",
    "pageNo": "1",
    "page": "",
    "orderBy": "",
    "unRegex": "",
}


def decode_image_body(body: bytes) -> bytes:
    """
    Trả về byte ảnh thật, bất kể server trả:
      - byte ảnh thô (thường gặp; DevTools chỉ *hiển thị* dạng hex)
      - chuỗi hex dạng text
      - base64 / data URL
    """
    if body.startswith(_IMG_MAGIC):
        return body
    text = body.strip().decode("ascii", errors="ignore")
    if text.startswith("data:image"):
        return base64.b64decode(text.split(",", 1)[1])
    hex_candidate = text[2:] if text.lower().startswith("0x") else text
    if hex_candidate and re.fullmatch(r"[0-9a-fA-F\s]+", hex_candidate):
        raw = bytes.fromhex(re.sub(r"\s+", "", hex_candidate))
        if raw.startswith(_IMG_MAGIC):
            return raw
    try:
        raw = base64.b64decode(text, validate=True)
        if raw.startswith(_IMG_MAGIC):
            return raw
    except (binascii.Error, ValueError):
        pass
    raise ValueError(f"Không nhận ra định dạng ảnh, 16 byte đầu: {body[:16]!r}")


class DiemThiCrawler:
    def __init__(
        self,
        start: int,
        end: int,
        base_url: str = "https://hatinh.edu.vn",
        post_path: str = SEARCH_PATH,
        form_page_path: str = "/tracuudiemthi_ts10",
        site: str = "32982",
        captcha_path: str = "/api/Common/Captcha/getCaptcha",
        keyword_field: str = "keyword",
        captcha_width: int = 150,
        captcha_height: int = 50,
        csrf_field: str = "securityToken",          # giá trị lấy từ csrfToken trong cookie JWT
        base_fields: dict = None,                   # None = dùng SEARCH_FIELDS
        extra_headers: dict = None,
        jwt_cookie_name: str = "AUTH_BEARER_default",
        max_captcha_attempts: int = 7,
        max_rounds: int = 3,
        round_pause_ms: int = 1000,
        min_delay: float = 1.0,
        max_delay: float = 2.0,
        timeout: float = 15.0,
        response_timeout: float = 1.0,
        final_wait_ms: int = 3000,
        url: str = None,                            # URL trang tra cứu, thay cho base_url + form_page_path
        schema: Schema = None,                      # None = đọc từ .env / biến môi trường
        item_id: str = None,                        # mã bộ dữ liệu, None = itemId trong base_fields
        max_consecutive_empty: int = 50,            # dừng mềm, 0 = luôn chạy tới end
    ):
        self.start = start
        self.end = end
        self.database_path = os.path.join("data", "output.sqlite3")
        self.schema = schema or load_schema()
        self.table_name = self.schema.table
        self.status_table_name = self.schema.status_table
        self.db_columns = self.schema.names

        if url:
            parts = urlsplit(url.strip())
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ValueError(f"URL không hợp lệ: {url!r}")
            base_url = f"{parts.scheme}://{parts.netloc}"
            form_page_path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

        self.base = base_url.rstrip("/")
        self.post_path = post_path
        self.form_page_path = form_page_path
        self.site = site
        self.captcha_path = captcha_path
        self.captcha_width = captcha_width
        self.captcha_height = captcha_height
        self.keyword_field = keyword_field
        self.csrf_field = csrf_field
        self.base_fields = dict(SEARCH_FIELDS if base_fields is None else base_fields)
        if item_id and item_id.strip():
            self.base_fields["itemId"] = item_id.strip()
        self.jwt_cookie_name = jwt_cookie_name
        self.timeout = float(timeout)

        self.max_captcha_attempts = int(max_captcha_attempts)
        self.max_rounds = int(max_rounds)
        self.max_consecutive_empty = int(max_consecutive_empty)
        self.round_pause_ms = int(round_pause_ms)
        self.min_delay = float(min_delay)
        self.max_delay = float(max_delay)

        # Chế độ nhiều worker gắn vào đây để mọi worker cùng tạm nghỉ khi server quá tải
        self.before_attempt = lambda: None
        self.on_throttle = lambda delay: None

        self._session_ready = False   # đã mở được trang form (có cookie) hay chưa
        self._busy_count = 0          # số lần liên tiếp server báo bận

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (DiemThiCrawler)",
            "Referer": self.base + (self.form_page_path or "/"),
            "Origin": self.base,
            "X-Requested-With": "XMLHttpRequest",
            **(extra_headers or {}),
        })

    def open_form_page(self) -> requests.Response:
        """GET trang form để có cookie JWT ban đầu (guestId, csrfToken)."""
        if not self.form_page_path:
            raise ValueError("Chưa cấu hình form_page_path")
        r = self.session.get(self.base + self.form_page_path, timeout=self.timeout)
        r.raise_for_status()
        self._check_busy(r.content)
        self._session_ready = True
        return r

    def _check_busy(self, body: bytes) -> None:
        if BUSY_MARKER in body.lower():
            raise ServerBusyError("Server trả trang 'Hệ thống đang bận'")

    def fetch_captcha(self) -> bytes:
        """
        GET ảnh CAPTCHA mới. Mỗi lần gọi ghi đè đáp án cũ phía server.
        r.content thường đã là byte JPEG thô (FF D8 FF); decode_image_body là lớp phòng hờ.
        """
        params = {
            "returnType": "image",
            "site": self.site,
            "width": self.captcha_width,
            "height": self.captcha_height,
            "t": int(time.time() * 1000),  # chống cache
        }
        r = self.session.get(self.base + self.captcha_path, params=params, timeout=self.timeout)
        r.raise_for_status()
        body = r.content
        if body.lstrip().startswith(b"<"):   # HTML thay vì ảnh
            raise ServerBusyError("Server trả trang HTML thay cho ảnh CAPTCHA")
        return body if body[:3] == b"\xff\xd8\xff" else decode_image_body(body)

    def submit(self, answer: str, fields: dict) -> requests.Response:
        """POST form: fields (keyword + csrf + field khác) + 3 field CAPTCHA mang đáp án."""
        data = dict(fields)
        for name in CAPTCHA_FIELDS:
            data[name] = answer
        return self.session.post(self.base + self.post_path, data=data, timeout=self.timeout)

    def _jwt_payload(self) -> dict:
        token = None
        if self.jwt_cookie_name:
            token = self.session.cookies.get(self.jwt_cookie_name)
        else:
            for c in self.session.cookies:
                if c.value and c.value.count(".") == 2 and c.value.startswith("eyJ"):
                    token = c.value
                    break
        if not token:
            return {}
        try:
            part = token.split(".")[1]
            part += "=" * (-len(part) % 4)
            return json.loads(base64.urlsafe_b64decode(part))
        except (IndexError, ValueError, binascii.Error):
            return {}

    def _csrf_token(self) -> str:
        data = str(self._jwt_payload().get("data", ""))
        m = re.search(r'csrfToken\|s:\d+:"([^"]*)"', data)
        return m.group(1) if m else None

    def _guest_id(self) -> str:
        data = str(self._jwt_payload().get("data", ""))
        m = re.search(r'guestId\|s:\d+:"([^"]*)"', data)
        return m.group(1) if m else None

    def _build_fields(self, keyword) -> dict:
        fields = dict(self.base_fields)
        fields[self.keyword_field] = str(keyword)   # giữ dạng chuỗi như bản cũ
        if self.csrf_field:
            token = self._csrf_token()
            if token:
                fields[self.csrf_field] = token
        return fields

    def _get_connection(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(self.database_path), exist_ok=True)
        # timeout: chờ khi worker khác đang ghi
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _ensure_tables(self, connection: sqlite3.Connection) -> None:
        column_definitions = [f'"{name}" TEXT' for name in self.db_columns]
        primary_key = ", ".join(f'"{name}"' for name in self.schema.primary_key)
        with connection:
            connection.execute(
                f'CREATE TABLE IF NOT EXISTS "{self.table_name}" '
                f'({", ".join(column_definitions)}, PRIMARY KEY ({primary_key}))'
            )
            # SBD đã tra xong, kể cả khi không có dòng điểm nào
            connection.execute(
                f'CREATE TABLE IF NOT EXISTS "{self.status_table_name}" '
                f'(sbd TEXT PRIMARY KEY, so_dong INTEGER NOT NULL, '
                f'cap_nhat TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)'
            )
        self._check_table_matches_schema(connection)

    def _check_table_matches_schema(self, connection: sqlite3.Connection) -> None:
        """Bảng tạo từ schema cũ sẽ không tự đổi cột: báo lỗi thay vì ghi lệch cột."""
        info = connection.execute(f'PRAGMA table_info("{self.table_name}")').fetchall()
        existing = [row["name"] for row in info]
        existing_pk = [row["name"] for row in sorted(info, key=lambda r: r["pk"]) if row["pk"]]
        if existing != self.db_columns or existing_pk != self.schema.primary_key:
            raise SchemaError(
                f'Bảng "{self.table_name}" trong {self.database_path} có cột {existing} '
                f'(khoá {existing_pk}), khác schema: cột {self.db_columns} '
                f'(khoá {self.schema.primary_key}). Hãy đặt TABLE_NAME/STATUS_TABLE_NAME '
                f'mới trong .env hoặc dùng database khác.'
            )

    def _save_result(self, connection: sqlite3.Connection, sbd: str, rows: list) -> None:
        """Ghi các dòng điểm và trạng thái của một SBD trong cùng một transaction."""
        placeholders = ", ".join(["?"] * len(self.db_columns))
        quoted_columns = ", ".join([f'"{c}"' for c in self.db_columns])
        with connection:  # tự commit, hoặc rollback nếu lỗi
            connection.executemany(
                f'INSERT OR IGNORE INTO "{self.table_name}" ({quoted_columns}) VALUES ({placeholders})',
                rows
            )
            connection.execute(
                f'INSERT OR REPLACE INTO "{self.status_table_name}" (sbd, so_dong) VALUES (?, ?)',
                (sbd, len(rows))
            )

    def _load_existing_sbds(self, connection: sqlite3.Connection) -> set:
        cursor = connection.execute(
            f'SELECT "{self.schema.key}" FROM "{self.table_name}" '
            f'UNION SELECT sbd FROM "{self.status_table_name}"'
        )
        return {str(row[0]) for row in cursor if row[0] is not None}

    def _max_found_sbd(self, connection: sqlite3.Connection) -> int:
        """SBD lớn nhất đã có dữ liệu trong database, -1 nếu chưa có."""
        cursor = connection.execute(
            f'SELECT "{self.schema.key}" FROM "{self.table_name}" '
            f'UNION SELECT sbd FROM "{self.status_table_name}" WHERE so_dong > 0'
        )
        return max((int(row[0]) for row in cursor if str(row[0]).isdigit()), default=-1)

    # ============================ Parse HTML ============================
    def extract_scores_from_html(self, html):
        """
        Trả về list các dòng trong tbody đầu tiên, hoặc None nếu trang không có tbody.
        html: bytes (ưu tiên, để BS tự dò charset) hoặc str.
        """
        soup = BeautifulSoup(html, "lxml", parse_only=SoupStrainer("tbody"))
        tbody = soup.find("tbody")
        if tbody is None:
            return None

        rows = []
        for row in tbody.find_all("tr"):
            cols = [col.get_text(strip=True) for col in row.find_all("td")]
            if cols:
                rows.append(cols)
        return rows

    def verify_response(self, response_url: str, html: bytes) -> bool:
        same_host = urlsplit(response_url).hostname == urlsplit(self.base).hostname
        return same_host and b"BotDetect" not in html

    def solve_captcha(self, image_bytes: bytes) -> str:
        """Giải CAPTCHA trực tiếp từ byte ảnh trong bộ nhớ."""
        return read_captcha(image_bytes)

    def _backoff(self, error: Exception, attempt: int) -> None:
        """Chờ khi server quá tải: theo Retry-After, không có thì tăng dần theo cấp số nhân."""
        response = getattr(error, "response", None)
        if isinstance(error, ServerBusyError):
            self._busy_count += 1
            self._session_ready = False   # phiên mở lúc server bận có thể thiếu cookie
            reason = str(error)
            delay = self.max_delay * 5 * 2 ** min(self._busy_count - 1, 10)
        elif response is not None and response.status_code in THROTTLE_STATUSES:
            reason = f"Server trả {response.status_code}"
            try:
                delay = float(response.headers.get("Retry-After", ""))
            except ValueError:
                delay = self.max_delay * 2 ** attempt
        else:
            return
        delay = min(max(delay, self.min_delay), MAX_BACKOFF_SECONDS)
        print(f"{reason}, chờ {delay:.1f}s")
        self.on_throttle(delay)
        time.sleep(delay)

    def pending_numbers(self, connection: sqlite3.Connection) -> list:
        """Các SBD trong khoảng start..end chưa tra xong, theo thứ tự tăng dần."""
        existing_sbds = self._load_existing_sbds(connection)
        return [
            str(n) for n in range(self.start, self.end + 1)
            if str(n) not in existing_sbds
        ]

    def start_session(self) -> None:
        """Mở trang form: lấy cookie JWT ban đầu."""
        if self.form_page_path:
            try:
                self.open_form_page()
            except Exception as e:
                print(f"Warning: could not open form page: {e}")
                self._backoff(e, 1)

    def lookup(self, num: str):
        """
        Tra một SBD, thử lại tối đa max_captcha_attempts lần.
        Trả về (đã_trả_lời, rows): rows = [] là không có dữ liệu, None là trang lạ.
        """
        for attempt in range(1, self.max_captcha_attempts + 1):
            self.before_attempt()
            try:
                if self.form_page_path and not self._session_ready:
                    self.open_form_page()
                captcha_bytes = self.fetch_captcha()
                captcha_solution = self.solve_captcha(captcha_bytes)
            except Exception as e:
                print(f"Error fetching/solving CAPTCHA for {num} "
                      f"(attempt {attempt}/{self.max_captcha_attempts}): {e}")
                if attempt == self.max_captcha_attempts:
                    print(f"Failed to solve CAPTCHA for {num} "
                          f"after {self.max_captcha_attempts} attempts.")
                self._backoff(e, attempt)
                continue

            if not captcha_solution:
                print(f"Bỏ qua {num}: không có đáp án CAPTCHA.")
                break

            fields = self._build_fields(num)
            try:
                resp = self.submit(captcha_solution.strip(), fields)
                resp.raise_for_status()
                self._check_busy(resp.content)
            except Exception as e:
                print(f"Error submitting for {num} (attempt {attempt}): {e}")
                self._backoff(e, attempt)
                continue

            if self.verify_response(resp.url, resp.content):
                self._busy_count = 0
                rows = self.extract_scores_from_html(resp.content)
                if rows is None and NOT_FOUND_TEXT.encode("utf-8") in resp.content:
                    rows = []
                return True, rows

            print(f"No valid response for {num} on attempt "
                  f"{attempt}/{self.max_captcha_attempts}. Retrying...")

        return False, None

    def save_rows(self, connection: sqlite3.Connection, num: str, rows: list) -> None:
        """Ghi các dòng điểm của một SBD nếu khớp schema."""
        values = [self.schema.row_from_cells(row) for row in rows]
        if any(v is None for v in values):
            print(f"[{num}] Số ô không khớp schema, không lưu")
        else:
            self._save_result(connection, num, values)
            print(f"[{num}] OK - {len(rows)} dòng")

    def run(self) -> None:
        if not self.post_path:
            raise ValueError("Chưa cấu hình post_path")

        with closing(self._get_connection()) as connection:
            self._ensure_tables(connection)
            pending_numbers = self.pending_numbers(connection)
            if not pending_numbers:
                print("No pending SBDs to crawl. Exiting early.")
                return

            self.start_session()

            max_found = self._max_found_sbd(connection)
            # SBD không tìm thấy nằm trên max_found. Chưa lưu vì có thể đã vượt quá SBD cuối
            # hoặc chưa công bố điểm; chỉ lưu khi thấy dữ liệu ở SBD lớn hơn (khoảng trống thật).
            unconfirmed = []
            stopped = False

            for round_no in range(1, self.max_rounds + 1):
                if not pending_numbers:
                    break
                print(f"Round {round_no}/{self.max_rounds} - attempting {len(pending_numbers)} numbers")
                next_round = []

                for num in list(pending_numbers):
                    solved, rows = self.lookup(num)

                    if not solved:
                        next_round.append(num)
                    elif rows is None:
                        # Trang lạ: không lưu trạng thái, lần chạy sau sẽ tra lại
                        print(f"[{num}] Không thấy bảng kết quả")
                    elif not rows:
                        print(f"[{num}] Không có dữ liệu")
                        if int(num) < max_found:
                            self._save_result(connection, num, [])
                        else:
                            unconfirmed.append(num)
                    else:
                        max_found = max(max_found, int(num))
                        for gap in [s for s in unconfirmed if int(s) < max_found]:
                            self._save_result(connection, gap, [])
                            unconfirmed.remove(gap)
                        self.save_rows(connection, num, rows)

                    # Chỉ cắt phần đuôi một lần; SBD lỗi trước điểm dừng vẫn được thử lại
                    if not stopped and 0 < self.max_consecutive_empty <= len(unconfirmed):
                        stopped = True
                        print(f"Dừng sớm tại {num}: {len(unconfirmed)} SBD liên tiếp không có dữ liệu")
                        break

                    time.sleep(random.uniform(self.min_delay, self.max_delay))

                pending_numbers = next_round
                if pending_numbers:
                    time.sleep(self.round_pause_ms / 1000.0)

        return None


if __name__ == "__main__":
    crawler = DiemThiCrawler(
        start=350001,
        end=350001,
    )
    crawler.run()
