"""Hàng đợi công việc cho chế độ nhiều worker.

Một file SQLite tạm, riêng cho mỗi lần chạy, dùng chung giữa các process:
    chunks   các khối SBD và trạng thái: cho -> dang_lam -> xong (hoặc loi)
    results  kết quả từng SBD, dùng để dừng sớm và chốt các SBD không có dữ liệu
    meta     SBD lớn nhất đã biết, điểm dừng sớm, thời điểm hết tạm nghỉ
"""
import json
import sqlite3
import time

FOUND, EMPTY, FAILED = "co", "trong", "loi"
MAX_CHUNK_ATTEMPTS = 3   # khối làm worker chết quá số lần này thì bỏ


class WorkQueue:
    def __init__(self, path: str):
        # isolation_level=None: mỗi câu lệnh tự commit, nên việc nhận khối là nguyên tử
        self.connection = sqlite3.connect(path, timeout=30, isolation_level=None)
        self._numbers = None

    def close(self) -> None:
        self.connection.close()

    def create(self, chunks: list, max_found: int) -> None:
        self.connection.executescript("""
            CREATE TABLE chunks (id INTEGER PRIMARY KEY, numbers TEXT NOT NULL,
                                 state TEXT NOT NULL DEFAULT 'cho', worker TEXT,
                                 attempts INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE results (sbd INTEGER PRIMARY KEY, result TEXT NOT NULL);
            CREATE TABLE meta (max_found INTEGER NOT NULL, stop_at INTEGER,
                               pause_until REAL NOT NULL DEFAULT 0);
        """)
        self.connection.execute("INSERT INTO meta (max_found) VALUES (?)", (max_found,))
        self.connection.executemany(
            "INSERT INTO chunks (numbers) VALUES (?)", [(json.dumps(c),) for c in chunks]
        )

    # ============================ Khối công việc ============================
    def claim(self, worker: str):
        """Nhận khối đang chờ có SBD nhỏ nhất: (id, numbers), hoặc None nếu không còn."""
        rows = self.connection.execute(
            "UPDATE chunks SET state = 'dang_lam', worker = ?, attempts = attempts + 1 "
            "WHERE id = (SELECT id FROM chunks WHERE state = 'cho' ORDER BY id LIMIT 1) "
            "RETURNING id, numbers", (worker,)
        ).fetchall()
        return (rows[0][0], json.loads(rows[0][1])) if rows else None

    def complete(self, chunk_id: int) -> None:
        self.connection.execute("UPDATE chunks SET state = 'xong' WHERE id = ?", (chunk_id,))

    def release(self, worker: str) -> None:
        """Trả lại khối của một worker đã chết để worker khác làm tiếp."""
        self.connection.execute(
            "UPDATE chunks SET state = CASE WHEN attempts >= ? THEN 'loi' ELSE 'cho' END "
            "WHERE worker = ? AND state = 'dang_lam'", (MAX_CHUNK_ATTEMPTS, worker)
        )

    def unfinished(self) -> int:
        """Số khối chưa xong, gồm cả khối worker khác đang giữ."""
        return self._count("state IN ('cho', 'dang_lam')")

    def abandoned(self) -> int:
        return self._count("state = 'loi'")

    def _count(self, condition: str) -> int:
        return self.connection.execute(f"SELECT COUNT(*) FROM chunks WHERE {condition}").fetchone()[0]

    # ============================ Kết quả và dừng sớm ============================
    def record(self, sbd: int, result: str) -> None:
        self.connection.execute("INSERT OR REPLACE INTO results VALUES (?, ?)", (sbd, result))

    def is_resolved(self, sbd: int) -> bool:
        row = self.connection.execute("SELECT result FROM results WHERE sbd = ?", (sbd,)).fetchone()
        return row is not None and row[0] != FAILED

    def numbers_with(self, result: str) -> list:
        cursor = self.connection.execute(
            "SELECT sbd FROM results WHERE result = ? ORDER BY sbd", (result,))
        return [row[0] for row in cursor]

    def stop_at(self):
        return self.connection.execute("SELECT stop_at FROM meta").fetchone()[0]

    def update_stop(self, limit: int):
        """
        Đặt điểm dừng khi phía trên SBD lớn nhất có dữ liệu đã có `limit` số trống liên tiếp.
        Các khối xong không theo thứ tự, nên gặp một số chưa tra thì chưa kết luận.
        SBD tra lỗi không tính là trống. Trả về điểm dừng nếu vừa đặt mới, ngược lại None.
        """
        if limit <= 0 or self.stop_at() is not None:
            return None
        if self._numbers is None:
            cursor = self.connection.execute("SELECT numbers FROM chunks ORDER BY id")
            self._numbers = [n for row in cursor for n in json.loads(row[0])]
        results = dict(self.connection.execute("SELECT sbd, result FROM results"))
        max_found = max(
            [self.connection.execute("SELECT max_found FROM meta").fetchone()[0]]
            + [sbd for sbd, result in results.items() if result == FOUND]
        )
        empty = 0
        for sbd in self._numbers:
            if sbd <= max_found:
                continue
            result = results.get(sbd)
            if result is None:
                return None
            if result == EMPTY:
                empty += 1
                if empty >= limit:
                    cursor = self.connection.execute(
                        "UPDATE meta SET stop_at = ? WHERE stop_at IS NULL", (sbd,))
                    return sbd if cursor.rowcount else None
        return None

    # ============================ Tạm nghỉ chung ============================
    def pause(self, seconds: float) -> None:
        """Yêu cầu mọi worker ngừng gửi request trong `seconds` giây."""
        self.connection.execute(
            "UPDATE meta SET pause_until = MAX(pause_until, ?)", (time.time() + seconds,))

    def wait_if_paused(self) -> None:
        while True:
            until = self.connection.execute("SELECT pause_until FROM meta").fetchone()[0]
            remaining = until - time.time()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 1.0))
