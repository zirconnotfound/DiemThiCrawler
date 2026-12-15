"""Chạy nhiều worker (process) trên một máy, chia việc qua WorkQueue.

Mỗi worker có session và CAPTCHA riêng, tự nhận từng khối SBD cho đến khi hết.
Kết quả ghi chung vào database của Crawler.
"""
import math
import multiprocessing
import os
import random
import sys
import time
from contextlib import closing

from Crawler import DiemThiCrawler
from WorkQueue import WorkQueue, FOUND, EMPTY, FAILED


def run_parallel(crawler: DiemThiCrawler, crawler_args: dict, workers: int, chunk_size: int) -> None:
    """crawler: dùng để đọc/ghi database; crawler_args: để mỗi worker tự dựng Crawler riêng."""
    with closing(crawler._get_connection()) as connection:
        crawler._ensure_tables(connection)
        pending = [int(n) for n in crawler.pending_numbers(connection)]
        max_found = crawler._max_found_sbd(connection)
    if not pending:
        print("No pending SBDs to crawl. Exiting early.")
        return

    # Ít SBD thì thu nhỏ khối để worker nào cũng có việc
    size = max(1, min(chunk_size, math.ceil(len(pending) / workers)))
    chunks = [pending[i:i + size] for i in range(0, len(pending), size)]
    print(f"{len(pending)} SBD, {len(chunks)} khối x {size}, {workers} worker")

    queue_path = os.path.join(os.path.dirname(crawler.database_path), f"queue_{os.getpid()}.sqlite3")
    queue = WorkQueue(queue_path)
    processes = {}
    try:
        queue.create(chunks, max_found)
        # Worker thừa hưởng biến này khi khởi động, xem Captcha._create_ocr
        os.environ.setdefault("OCR_THREADS", "1")
        for i in range(1, workers + 1):
            name = f"w{i}"
            processes[name] = multiprocessing.Process(
                target=worker_main, args=(name, queue_path, crawler_args), name=name)
            processes[name].start()
        _wait(processes, queue)
        if queue.unfinished() or queue.abandoned():
            print(f"Còn {queue.unfinished() + queue.abandoned()} khối chưa xong, "
                  f"chạy lại để tra tiếp")
    finally:
        for process in processes.values():
            if process.is_alive():
                process.terminate()
            process.join()
        # Chạy cả khi bị ngắt giữa chừng, để không mất các kết luận đã có
        _finalize(crawler, queue)
        queue.close()
        os.remove(queue_path)


def _wait(processes: dict, queue: WorkQueue) -> None:
    """Đợi các worker; worker chết bất thường thì trả khối của nó về hàng đợi."""
    running = dict(processes)
    while running:
        time.sleep(0.5)
        for name, process in list(running.items()):
            if process.exitcode is None:
                continue
            del running[name]
            if process.exitcode != 0:
                print(f"Worker {name} dừng bất thường (mã {process.exitcode}), trả lại khối đang làm")
                queue.release(name)


def _finalize(crawler: DiemThiCrawler, queue: WorkQueue) -> None:
    """Lưu các SBD không có dữ liệu nằm dưới SBD lớn nhất có dữ liệu (khoảng trống thật)."""
    with closing(crawler._get_connection()) as connection:
        max_found = max([crawler._max_found_sbd(connection), *queue.numbers_with(FOUND)])
        for sbd in queue.numbers_with(EMPTY):
            if sbd < max_found:
                crawler._save_result(connection, str(sbd), [])


def worker_main(name: str, queue_path: str, crawler_args: dict) -> None:
    sys.stdout.reconfigure(line_buffering=True)
    try:
        _work(name, queue_path, crawler_args)
    except KeyboardInterrupt:
        pass


def _work(name: str, queue_path: str, crawler_args: dict) -> None:
    crawler = DiemThiCrawler(**crawler_args)
    queue = WorkQueue(queue_path)
    crawler.before_attempt = queue.wait_if_paused
    crawler.on_throttle = queue.pause
    print(f"[{name}] bắt đầu (pid {os.getpid()})")

    with closing(crawler._get_connection()) as connection:
        queue.wait_if_paused()
        crawler.start_session()
        while True:
            chunk = queue.claim(name)
            if chunk:
                chunk_id, numbers = chunk
                print(f"[{name}] nhận khối {numbers[0]}-{numbers[-1]}")
                _crawl_chunk(crawler, queue, connection, numbers)
                queue.complete(chunk_id)
            elif queue.unfinished():
                # Khối worker khác đang giữ: nếu worker đó chết, khối sẽ quay lại hàng đợi
                time.sleep(1)
            else:
                break
    queue.close()


def _crawl_chunk(crawler: DiemThiCrawler, queue: WorkQueue, connection, numbers: list) -> None:
    # Khối được giao lại thì bỏ qua các SBD worker trước đã tra xong
    pending = [n for n in numbers if not queue.is_resolved(n)]

    for round_no in range(1, crawler.max_rounds + 1):
        if round_no > 1:
            time.sleep(crawler.round_pause_ms / 1000.0)
        retry = []
        for num in pending:
            stop_at = queue.stop_at()
            if stop_at is not None and num > stop_at:
                break

            solved, rows = crawler.lookup(str(num))
            if not solved:
                retry.append(num)
                queue.record(num, FAILED)
            elif rows is None:
                print(f"[{num}] Không thấy bảng kết quả")
                queue.record(num, FAILED)
            elif not rows:
                print(f"[{num}] Không có dữ liệu")
                queue.record(num, EMPTY)
            else:
                crawler.save_rows(connection, str(num), rows)
                queue.record(num, FOUND)

            cut = queue.update_stop(crawler.max_consecutive_empty)
            if cut is not None:
                print(f"Dừng sớm tại {cut}: {crawler.max_consecutive_empty} SBD liên tiếp không có dữ liệu")
            time.sleep(random.uniform(crawler.min_delay, crawler.max_delay))

        pending = retry
        if not pending:
            break
