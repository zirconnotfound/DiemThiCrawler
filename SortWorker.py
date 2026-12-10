import math
import os
import re
import sqlite3
from contextlib import closing

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, Side

from Schema import Schema, load_schema

_THIN = Side(style="thin")
_HEADER_FONT = Font(bold=True)
_HEADER_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_HEADER_ALIGNMENT = Alignment(horizontal="center", vertical="top")
# Characters Excel does not allow in sheet names
_INVALID_SHEET_CHARS = re.compile(r"[\\/*?:\[\]]")


def _to_number(value):
    """Return value as int/float, or None if it is not a number."""
    for convert in (int, float):
        try:
            number = convert(value)
        except (TypeError, ValueError):
            continue
        return None if isinstance(number, float) and math.isnan(number) else number
    return None


class ExcelExporter:
    """Xuất bảng trong SQLite ra Excel theo phần export của schema."""

    def __init__(
        self,
        output_excel_path: str,
        database_path: str,
        schema: Schema = None,   # None = đọc từ .env / biến môi trường
    ):
        self.schema = schema or load_schema()
        self.export = self.schema.export
        self.output_excel_path = output_excel_path
        self.database_path = database_path
        self.table_name = self.schema.table
        self.db_columns = list(self.export.columns)
        self.display_columns = [self.schema.column(c).label for c in self.db_columns]

    def _load_rows_from_database(self) -> list:
        if not os.path.exists(self.database_path):
            return []

        quoted = ", ".join(f'"{c}"' for c in self.db_columns)
        with closing(sqlite3.connect(self.database_path)) as connection:
            cursor = connection.execute(f'SELECT {quoted} FROM "{self.table_name}"')
            return cursor.fetchall()

    def process_and_export_from_database(self):
        self.process_and_export(self._load_rows_from_database())

    def _group_rows(self, rows: list) -> list:
        default = self.export.default_group
        if self.export.group_by is None:
            return [(default, rows)]

        index = self.db_columns.index(self.export.group_by)
        groups = {}
        for row in rows:
            value = row[index]
            key = default if value is None or str(value).strip() == "" else str(value)
            groups.setdefault(key, []).append(row)
        return sorted(groups.items())

    def _convert_numbers(self, rows: list) -> list:
        """Ghi giá trị ở cột kiểu number thành số; chữ (vd. 'Vắng') giữ nguyên."""
        indexes = [i for i, c in enumerate(self.db_columns)
                   if self.schema.column(c).type == "number"]
        converted = []
        for row in rows:
            output = list(row)
            for i in indexes:
                number = _to_number(output[i])
                if number is not None:
                    output[i] = number
            converted.append(output)
        return converted

    def _sort_key(self, index: int, column_type: str):
        """Trả về hàm khoá (có_giá_trị, giá_trị); dòng thiếu giá trị luôn xếp sau."""
        def key(row):
            value = row[index]
            if column_type == "number":
                number = _to_number(value)
                return (number is not None, number if number is not None else 0)
            text = "" if value is None else str(value).strip()
            return (text != "", text.casefold())
        return key

    def _sort_rows(self, rows: list) -> list:
        """Sắp xếp theo export.sort (khoá đầu ưu tiên cao nhất); giá trị không hợp lệ
        xếp sau các giá trị hợp lệ, và dòng có giá trị trong bottom_values xuống cuối."""
        rows = list(rows)
        # Sort ổn định từ khoá phụ tới khoá chính
        for sort_key in reversed(self.export.sort):
            index = self.db_columns.index(sort_key.column)
            key = self._sort_key(index, self.schema.column(sort_key.column).type)
            if sort_key.order == "desc":
                rows.sort(key=key, reverse=True)
            else:
                # (False, ...) đứng trước nên đảo cờ để dòng thiếu giá trị vẫn ở sau
                rows.sort(key=lambda r, k=key: (not k(r)[0], k(r)[1]))

        bottom = set(self.export.bottom_values)
        if bottom:
            indexes = [self.db_columns.index(k.column) for k in self.export.sort]
            rows.sort(key=lambda r: any(str(r[i]).strip() in bottom for i in indexes))
        return rows

    def _write_sheet(self, workbook: Workbook, title: str, columns: list, rows: list):
        title = _INVALID_SHEET_CHARS.sub("_", title)[:31] or "All"
        sheet = workbook.create_sheet(title)

        header = []
        for name in columns:
            cell = WriteOnlyCell(sheet, value=name)
            cell.font = _HEADER_FONT
            cell.border = _HEADER_BORDER
            cell.alignment = _HEADER_ALIGNMENT
            header.append(cell)
        sheet.append(header)

        for row in rows:
            sheet.append(row)

    def process_and_export(self, rows: list):
        workbook = Workbook(write_only=True)
        columns = self.display_columns

        if not rows:
            print("No data to export. Creating empty workbook.")
            self._write_sheet(workbook, "NoData", columns, [])
        else:
            for name, group in self._group_rows(rows):
                self._write_sheet(workbook, name, columns,
                                  self._convert_numbers(self._sort_rows(group)))

        workbook.save(self.output_excel_path)
        print(f"Data has been exported to '{self.output_excel_path}'")


if __name__ == "__main__":
    exporter = ExcelExporter(
        output_excel_path=os.getenv("OUTPUT_FILE", "output.xlsx"),
        database_path=os.path.join("data", "output.sqlite3"),
    )
    exporter.process_and_export_from_database()
