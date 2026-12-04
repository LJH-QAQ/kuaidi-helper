"""快递资料 Excel 解析与校验；只读取和检查，不修改数据、不调用 AI。"""
from io import BytesIO

from openpyxl import load_workbook

from core.models import REQUIRED_FIELDS

IMPORT_FIELDS = tuple(REQUIRED_FIELDS) + ("raw_text", "source")
FIELD_LABELS = {
    "tracking_number": "快递编号",
    "station": "快递驿站",
    "recipient": "收件人",
    "pickup_code": "取件码",
    "deadline": "取件时限",
    "raw_text": "原始短信",
    "source": "来源",
}


class ImportValidationError(ValueError):
    """Excel 解析或资料校验失败，errors 保存全部可展示的错误。"""

    def __init__(self, errors):
        if isinstance(errors, str):
            errors = [errors]
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


def _parse_excel(content: bytes) -> tuple[str, list[dict]]:
    try:
        workbook = load_workbook(BytesIO(content), data_only=False)
    except Exception as exc:
        raise ImportValidationError(
            "无法读取 Excel 文件，请确认上传的是有效的 .xlsx 文件。"
        ) from exc

    try:
        worksheet = workbook.worksheets[0]
        if worksheet.merged_cells.ranges:
            raise ImportValidationError("不支持包含合并单元格的 Excel，请先取消合并。")

        formula_cells = [
            cell.coordinate
            for row in worksheet.iter_rows()
            for cell in row
            if cell.data_type == "f"
        ]
        if formula_cells:
            raise ImportValidationError(
                "不支持公式单元格，请改为固定文本后再上传："
                + "、".join(formula_cells)
            )

        cells = [list(row) for row in worksheet.iter_rows()]
        while cells and all(cell.value is None for cell in cells[-1]):
            cells.pop()
        if not cells:
            raise ImportValidationError("Excel 不能为空，第一行必须包含标准表头。")

        column_count = len(cells[0])
        while column_count and all(
            row[column_count - 1].value is None for row in cells
        ):
            column_count -= 1
        cells = [row[:column_count] for row in cells]

        header = [cell.value for cell in cells[0]]
        errors = []
        seen = set()
        duplicates = []
        for name in header:
            if name in seen and name not in duplicates:
                duplicates.append(name)
            seen.add(name)
        if duplicates:
            errors.append(
                "存在重复列名："
                + "、".join("空白列" if name is None else str(name) for name in duplicates)
            )
        if tuple(header) != IMPORT_FIELDS:
            errors.append("表头必须按顺序为：" + ",".join(IMPORT_FIELDS))
        if errors:
            raise ImportValidationError(errors)

        rows = [
            {name: cell.value for name, cell in zip(IMPORT_FIELDS, row)}
            for row in cells[1:]
        ]
        return worksheet.title, rows
    finally:
        workbook.close()


def parse_excel_with_sheet(content: bytes) -> tuple[str, list[dict]]:
    """读取第一张工作表，返回工作表名和资料字典列表。"""
    return _parse_excel(content)


def parse_excel(content: bytes) -> list[dict]:
    """读取第一张工作表并返回资料字典列表。"""
    _, rows = _parse_excel(content)
    return rows


def _row_prefix(sheet_name: str | None, excel_row: int) -> str:
    """定位到用户能直接修改的位置：工作表名 + 含表头的 Excel 行号。"""
    if sheet_name:
        return f"工作表「{sheet_name}」第 {excel_row} 行"
    return f"第 {excel_row} 行"


def validate_rows(rows: list[dict], sheet_name: str | None = None) -> list[dict]:
    """校验整批资料；全部合格时原样返回，否则集中报告错误。

    错误按「工作表 + Excel 行号 + 中文字段名」定位：Excel 第一行是表头，
    所以第 N 条资料在工作表第 N+1 行，行号从实际数据计算，不写死。
    """
    if not rows:
        raise ImportValidationError("Excel 中没有可导入的资料，请至少填写一行。")

    errors = []
    for index, row in enumerate(rows, start=1):
        prefix = _row_prefix(sheet_name, index + 1)
        if not isinstance(row, dict):
            errors.append(f"{prefix} · 资料格式不正确")
            continue
        if all(row.get(name) is None for name in IMPORT_FIELDS):
            errors.append(f"{prefix} · 整行为空，请删除空行或补齐资料")
            continue

        for name in IMPORT_FIELDS:
            label = FIELD_LABELS[name]
            value = row.get(name)
            if value is None or (isinstance(value, str) and not value.strip()):
                errors.append(f"{prefix} · {label}不能为空")
            elif not isinstance(value, str):
                errors.append(
                    f"{prefix} · {label}应为文本，实际是 {type(value).__name__}"
                )

    if errors:
        raise ImportValidationError(errors)
    return rows
