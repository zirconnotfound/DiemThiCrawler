"""Khai báo cấu trúc bảng (schema) dùng chung cho Crawler, SortWorker và Extract.

Schema lấy từ biến môi trường (thường đặt trong .env); biến nào không đặt thì dùng
giá trị mặc định trong DEFAULTS bên dưới (bảng điểm tuyển sinh lớp 10 hiện tại).

    TABLE_NAME         tên bảng SQLite chứa kết quả
    STATUS_TABLE_NAME  tên bảng ghi SBD đã tra xong (mặc định <TABLE_NAME>_trang_thai)
    COLUMNS            các cột theo thứ tự ô <td>, cách nhau dấu phẩy; mỗi cột là
                       name[:label[:type[:index]]], type = text | number,
                       index = vị trí ô <td> (bỏ trống = theo thứ tự khai báo)
    KEY_COLUMN         cột chứa SBD (mặc định cột đầu tiên)
    PRIMARY_KEY        các cột làm khoá chính, cách nhau dấu phẩy
    EXPORT_COLUMNS     các cột xuất ra Excel, theo thứ tự (bỏ trống = tất cả)
    GROUP_BY           cột chia sheet (bỏ trống = một sheet)
    SORT_BY            column[:asc|desc], cách nhau dấu phẩy; khoá đầu ưu tiên cao nhất
    BOTTOM_VALUES      giá trị ở cột sắp xếp khiến dòng bị đẩy xuống cuối (vd. Vắng)
    DEFAULT_GROUP      tên sheet khi không nhóm / cho dòng có giá trị nhóm trống
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import List, Optional

DEFAULTS = {
    "TABLE_NAME": "diem_thi",
    "STATUS_TABLE_NAME": "trang_thai",
    "COLUMNS": (
        "sbd:Số báo danh, ho_va_ten:Họ và tên, diem_toan:Điểm Toán, diem_anh:Điểm Anh, "
        "diem_van:Điểm Văn, diem_ut:Điểm ƯT, diem_kk:Điểm KK, "
        "tong_khong_chuyen:Tổng không chuyên:number, mon_chuyen:Môn chuyên, "
        "diem_chuyen:Điểm chuyên:number, tong_chuyen:Tổng chuyên:number, ghi_chu:Ghi chú"
    ),
    "KEY_COLUMN": "sbd",
    "PRIMARY_KEY": "sbd, mon_chuyen",
    "EXPORT_COLUMNS": "",
    "GROUP_BY": "mon_chuyen",
    "SORT_BY": "tong_chuyen:desc, diem_chuyen:desc, tong_khong_chuyen:desc",
    "BOTTOM_VALUES": "Vắng",
    "DEFAULT_GROUP": "All",
}
COLUMN_TYPES = ("text", "number")
SORT_ORDERS = ("asc", "desc")

# Tên bảng/cột được ghép thẳng vào câu SQL nên chỉ cho phép định danh đơn giản
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class SchemaError(ValueError):
    """Schema khai báo sai."""


@dataclass(frozen=True)
class Column:
    name: str                    # tên cột trong SQLite
    label: str                   # tiêu đề hiển thị trong Excel
    type: str = "text"           # "text" | "number": number được ghi ra Excel dạng số
    index: Optional[int] = None  # vị trí ô <td> trong dòng kết quả; None = theo thứ tự khai báo


@dataclass(frozen=True)
class SortKey:
    column: str
    order: str = "desc"


@dataclass(frozen=True)
class ExportConfig:
    columns: List[str]           # các cột xuất ra Excel, theo thứ tự
    group_by: Optional[str]      # mỗi giá trị của cột này là một sheet; None = một sheet
    sort: List[SortKey]          # khoá sắp xếp, ưu tiên theo thứ tự
    bottom_values: List[str]     # dòng có giá trị này ở một cột sắp xếp bị đẩy xuống cuối
    default_group: str = "All"   # tên sheet khi không nhóm, hoặc cho dòng có giá trị nhóm trống


@dataclass(frozen=True)
class Schema:
    table: str
    status_table: str
    key: str                     # cột chứa SBD đã tra
    primary_key: List[str]
    columns: List[Column]
    export: ExportConfig

    @property
    def names(self) -> List[str]:
        return [c.name for c in self.columns]

    def column(self, name: str) -> Column:
        for c in self.columns:
            if c.name == name:
                return c
        raise KeyError(name)

    def cell_indexes(self) -> List[int]:
        return [i if c.index is None else c.index for i, c in enumerate(self.columns)]

    def row_from_cells(self, cells: list) -> Optional[list]:
        """Chuyển các ô <td> của một dòng thành giá trị theo thứ tự cột; None nếu không khớp."""
        indexes = self.cell_indexes()
        if all(c.index is None for c in self.columns):
            # Không khai báo vị trí: số ô phải khớp đúng số cột
            if len(cells) != len(self.columns):
                return None
        elif len(cells) <= max(indexes):
            return None
        return [cells[i] for i in indexes]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SchemaError(message)


def _identifier(value, what: str) -> str:
    _require(isinstance(value, str) and bool(_IDENTIFIER.match(value)),
             f"{what} phải gồm tên định danh dạng [A-Za-z_][A-Za-z0-9_]*, nhận: {value!r}")
    return value


def _parse_column(raw, position: int) -> Column:
    if isinstance(raw, str):
        raw = {"name": raw}
    _require(isinstance(raw, dict), "COLUMNS: mỗi cột phải là object hoặc chuỗi")
    name = _identifier(raw.get("name"), "COLUMNS")
    col_type = raw.get("type", "text")
    _require(col_type in COLUMN_TYPES,
             f"COLUMNS: cột {name!r} có type phải là một trong {COLUMN_TYPES}, nhận {col_type!r}")
    index = raw.get("index")
    _require(index is None or (isinstance(index, int) and not isinstance(index, bool) and index >= 0),
             f"COLUMNS: index của {name!r} phải là số nguyên >= 0")
    return Column(name=name, label=str(raw.get("label", name)), type=col_type, index=index)


def _parse_sort_key(raw, names: set) -> SortKey:
    if isinstance(raw, str):
        raw = {"column": raw}
    _require(isinstance(raw, dict), "SORT_BY chỉ chứa chuỗi hoặc object {column, order}")
    column = raw.get("column")
    _require(column in names, f"SORT_BY: cột {column!r} không có trong COLUMNS")
    order = raw.get("order", "desc")
    _require(order in SORT_ORDERS, f"SORT_BY: order của {column!r} phải là asc hoặc desc")
    return SortKey(column=column, order=order)


def parse_schema(data: dict) -> Schema:
    _require(isinstance(data, dict), "Schema phải là một object JSON")

    raw_columns = data.get("columns")
    _require(isinstance(raw_columns, list) and raw_columns, "COLUMNS không được rỗng")
    columns = [_parse_column(raw, i) for i, raw in enumerate(raw_columns)]
    names = [c.name for c in columns]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    _require(not duplicates, f"COLUMNS: tên cột bị trùng: {duplicates}")
    name_set = set(names)

    table = _identifier(data.get("table"), "TABLE_NAME")
    status_table = _identifier(data.get("status_table", f"{table}_trang_thai"), "STATUS_TABLE_NAME")
    _require(status_table != table, "STATUS_TABLE_NAME phải khác TABLE_NAME")

    key = data.get("key", names[0])
    _require(key in name_set, f"KEY_COLUMN {key!r} không có trong COLUMNS")

    primary_key = data.get("primary_key", [key])
    _require(isinstance(primary_key, list) and primary_key, "PRIMARY_KEY không được rỗng")
    missing = [c for c in primary_key if c not in name_set]
    _require(not missing, f"PRIMARY_KEY có cột không tồn tại: {missing}")

    raw_export = data.get("export", {})
    _require(isinstance(raw_export, dict), "export phải là object")

    export_columns = raw_export.get("columns", names)
    _require(isinstance(export_columns, list) and export_columns,
             "EXPORT_COLUMNS phải là danh sách không rỗng")
    missing = [c for c in export_columns if c not in name_set]
    _require(not missing, f"EXPORT_COLUMNS có cột không tồn tại: {missing}")

    group_by = raw_export.get("group_by")
    _require(group_by is None or group_by in name_set, f"GROUP_BY {group_by!r} không có trong COLUMNS")

    raw_sort = raw_export.get("sort", [])
    _require(isinstance(raw_sort, list), "SORT_BY phải là danh sách")
    sort = [_parse_sort_key(raw, name_set) for raw in raw_sort]
    missing = [k.column for k in sort if k.column not in export_columns]
    _require(not missing, f"Cột trong SORT_BY phải nằm trong EXPORT_COLUMNS: {missing}")

    bottom_values = raw_export.get("bottom_values", [])
    _require(isinstance(bottom_values, list), "BOTTOM_VALUES phải là danh sách")

    export = ExportConfig(
        columns=list(export_columns),
        group_by=group_by,
        sort=sort,
        bottom_values=[str(v).strip() for v in bottom_values],
        default_group=str(raw_export.get("default_group", "All")),
    )
    return Schema(
        table=table,
        status_table=status_table,
        key=key,
        primary_key=list(primary_key),
        columns=columns,
        export=export,
    )


def _split(value: str) -> list:
    return [part.strip() for part in value.split(",") if part.strip()]


def _parse_column_spec(spec: str) -> dict:
    parts = [p.strip() for p in spec.split(":")]
    _require(len(parts) <= 4, f"COLUMNS: {spec!r} phải có dạng name[:label[:type[:index]]]")
    column = {"name": parts[0]}
    if len(parts) > 1 and parts[1]:
        column["label"] = parts[1]
    if len(parts) > 2 and parts[2]:
        column["type"] = parts[2]
    if len(parts) > 3 and parts[3]:
        _require(parts[3].isdigit(), f"COLUMNS: index của {parts[0]!r} phải là số nguyên >= 0")
        column["index"] = int(parts[3])
    return column


def _parse_sort_spec(spec: str) -> dict:
    column, _, order = spec.partition(":")
    return {"column": column.strip(), "order": order.strip().lower() or "desc"}


def schema_from_env(env=None) -> Schema:
    """Dựng schema từ biến môi trường; biến không đặt hoặc để trống dùng DEFAULTS
    (riêng EXPORT_COLUMNS, GROUP_BY, SORT_BY, BOTTOM_VALUES: để trống nghĩa là không dùng)."""
    env = os.environ if env is None else env

    def get(name: str, allow_empty: bool = False) -> str:
        value = env.get(name)
        if value is None or (not allow_empty and not value.strip()):
            return DEFAULTS[name]
        return value.strip()

    table = get("TABLE_NAME")
    data = {
        "table": table,
        "columns": [_parse_column_spec(spec) for spec in _split(get("COLUMNS"))],
        "primary_key": _split(get("PRIMARY_KEY")),
        "export": {
            "group_by": get("GROUP_BY", allow_empty=True) or None,
            "sort": [_parse_sort_spec(spec) for spec in _split(get("SORT_BY", allow_empty=True))],
            "bottom_values": _split(get("BOTTOM_VALUES", allow_empty=True)),
            "default_group": get("DEFAULT_GROUP"),
        },
    }
    # Đổi bảng mà không khai báo bảng trạng thái thì không dùng chung bảng trạng thái mặc định
    if env.get("STATUS_TABLE_NAME", "").strip() or table == DEFAULTS["TABLE_NAME"]:
        data["status_table"] = get("STATUS_TABLE_NAME")
    export_columns = _split(get("EXPORT_COLUMNS", allow_empty=True))
    if export_columns:
        data["export"]["columns"] = export_columns
    key = env.get("KEY_COLUMN", "").strip()
    if key or not env.get("COLUMNS", "").strip():
        data["key"] = key or DEFAULTS["KEY_COLUMN"]
    try:
        return parse_schema(data)
    except SchemaError as e:
        raise SchemaError(f"Cấu hình schema trong .env/biến môi trường sai: {e}") from None


def load_schema() -> Schema:
    """Nạp .env (nếu có python-dotenv) rồi dựng schema từ biến môi trường."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    return schema_from_env()
