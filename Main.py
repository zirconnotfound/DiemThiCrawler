from Crawler import DiemThiCrawler as Crawler
from SortWorker import ExcelExporter as Exporter
from Schema import load_schema
from Parallel import run_parallel
import argparse
import multiprocessing
import os
from dotenv import load_dotenv

def parse_args():
    parser = argparse.ArgumentParser(description="Tra cứu điểm thi theo dải số báo danh")
    parser.add_argument("--workers", type=int, default=1,
                        help="số worker (process) chạy song song, mặc định 1")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers phải >= 1")
    return args

def main():
    args = parse_args()
    load_dotenv()
    # Trang tra cứu; bỏ trống thì dùng mặc định trong Crawler
    url = os.getenv("URL")
    # Mã bộ dữ liệu (kỳ thi) cần tra
    item_id = os.getenv("ITEM_ID")
    # Read numeric configuration from environment (fall back to defaults)
    start = int(os.getenv("START", "350001"))
    end = int(os.getenv("END", "350999"))
    max_captcha_attempts = int(os.getenv("MAX_CAPTCHA_ATTEMPTS", "7"))
    max_rounds = int(os.getenv("MAX_ROUNDS", "3"))
    response_timeout = float(os.getenv("RESPONSE_TIMEOUT", "1.0"))
    round_pause_ms = int(os.getenv("ROUND_PAUSE_MS", "1000"))
    final_wait_ms = int(os.getenv("FINAL_WAIT_MS", "3000"))
    min_delay = float(os.getenv("MIN_DELAY", "1.0"))
    max_delay = float(os.getenv("MAX_DELAY", "2.0"))
    # Dừng sớm sau chừng này SBD liên tiếp không có dữ liệu (0 = luôn chạy tới END)
    max_consecutive_empty = int(os.getenv("MAX_CONSECUTIVE_EMPTY", "50"))
    # Cấu trúc bảng (cột, nhóm, sắp xếp) khai báo qua .env, xem Schema.py
    schema = load_schema()

    # Số SBD trong một khối công việc khi chạy nhiều worker
    chunk_size = int(os.getenv("CHUNK_SIZE", "20"))

    crawler_args = dict(
        start=start,
        end=end,
        max_captcha_attempts=max_captcha_attempts,
        max_rounds=max_rounds,
        response_timeout=response_timeout,
        round_pause_ms=round_pause_ms,
        final_wait_ms=final_wait_ms,
        min_delay=min_delay,
        max_delay=max_delay,
        schema=schema,
        url=url,
        item_id=item_id,
        max_consecutive_empty=max_consecutive_empty,
    )
    crawler = Crawler(**crawler_args)

    # Run the crawler to populate the database
    if args.workers == 1:
        crawler.run()
    else:
        run_parallel(crawler, crawler_args, args.workers, chunk_size)

    output_excel = os.getenv("OUTPUT_FILE", "output.xlsx")
    exporter = Exporter(
        output_excel_path=output_excel,
        database_path=crawler.database_path,
        schema=schema,
    )
    exporter.process_and_export_from_database()

if __name__ == "__main__":
    multiprocessing.freeze_support()   # cần khi đóng gói bằng pyinstaller
    main()