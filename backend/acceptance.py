"""Executable, serializable delivery checks shared by goals and workflow steps."""

import asyncio
import csv
import io
import re
from pathlib import Path

from artifact_service import DELIVERABLES_DIR, deliverables_root, open_artifact
from bash_tool import bash
from runtime_context import active_workspace_dir
from schemas import FileCheck

# Infer only an explicit, named output. Source files mentioned as inputs do not
# become deliverables. Other checks, especially executable commands, are opt-in.
_OUTPUT_NAME = re.compile(
    r"(?:生成|创建|写入|导出|保存为|输出|\b(?:generate|create|write|export|save as)\s+)\s*"
    r"(?:(?:一个|一份|文件|报告|名为|file\s+|the\s+)\s*)*"
    r'(?:[\x60"“《](?P<quoted>[^\x60"”》\n]+)[\x60"”》]|(?P<plain>[\w./-]+?\.(?:md|txt|csv|tsv|xlsx|json|html|pdf|docx|pptx|png|svg))(?![a-zA-Z0-9_/-]|\.\w))',
    re.IGNORECASE,
)


def request_checks(text: str, supplied: list[dict] | None) -> list[dict]:
    if supplied is not None:
        return supplied
    checks = []
    for match in _OUTPUT_NAME.finditer(text):
        clause = re.split(r"[,，。;；!\n]", text[: match.start()])[-1]
        if re.search(
            r"不要|不必|不需要|无需|禁止|如何|怎么|怎样|\b(?:not|never|how)\b",
            clause,
            re.IGNORECASE,
        ):
            continue
        name = match["quoted"] or match["plain"]
        if not Path(name).suffix:
            continue
        try:
            check = FileCheck(kind="file_exists", path=name).model_dump()
        except ValueError:
            continue
        if check not in checks:
            checks.append(check)
    return checks


def check_label(check: dict) -> str:
    if check["kind"] == "test_exit_code":
        return f"测试退出码为 0 · {check['command']}"
    path = f"{DELIVERABLES_DIR}/{check['path']}"
    if check["kind"] == "table_columns":
        return f"{path} · 包含列 {', '.join(check['columns'])}"
    return f"{path} · 文件可读取"


def check_instructions(checks: list[dict]) -> str:
    if not checks:
        return ""
    return "\n\n交付验收条件\n" + "\n".join(
        f"- {check_label(check)}" for check in checks
    )


def _table_header(handle, path: Path):
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook

        workbook = load_workbook(handle, read_only=True, data_only=True)
        try:
            return next(workbook.worksheets[0].values, ())
        finally:
            workbook.close()
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    with io.TextIOWrapper(handle, encoding="utf-8-sig", newline="") as stream:
        return next(csv.reader(stream, delimiter=delimiter, strict=True), [])


def _check_file(check: dict) -> dict:
    root = deliverables_root(active_workspace_dir(create=False))
    handle, path, stat = open_artifact(root, check["path"])
    with handle:
        if check["kind"] == "file_exists":
            handle.read(1)
            return {"passed": True, "detail": f"已打开，{stat.st_size} 字节"}
        names = {
            str(name).strip()
            for name in _table_header(handle, path)
            if name is not None
        }
    missing = [name for name in check["columns"] if name not in names]
    return {
        "passed": not missing,
        "detail": f"缺少列 {', '.join(missing)}" if missing else "指定列齐全",
    }


async def run_checks(checks: list[dict]) -> list[dict]:
    # Tests can write files. Inspect the files as they stand after the tests,
    # then report all results in the order the user specified.
    results = {}
    for index, check in sorted(
        enumerate(checks), key=lambda item: item[1]["kind"] != "test_exit_code"
    ):
        try:
            if check["kind"] == "test_exit_code":
                # Use the reviewed session tool, its workspace, timeout and audit.
                # Only the runtime's leading status line can attest to an exit code.
                output = await bash.ainvoke({"command": check["command"]})
                match = re.match(
                    r"^(?:LOCAL_RUNTIME_ERROR: )?LOCAL_RUNTIME_EXIT_CODE=(-?\d+)(?:\r?\n|$)",
                    output,
                )
                code = int(match[1]) if match else None
                result = {
                    "passed": code == 0,
                    "exit_code": code,
                    "detail": f"退出码 {code}" if code is not None else output[:300],
                }
            else:
                result = await asyncio.to_thread(_check_file, check)
        except FileNotFoundError:
            result = {"passed": False, "detail": "找不到交付文件"}
        except Exception as exc:  # noqa: BLE001 - turn parser and runner failures into visible check results
            result = {"passed": False, "detail": f"验收失败 · {str(exc)[:300]}"}
        results[index] = {**check, "label": check_label(check), **result}
    return [results[i] for i in range(len(checks))]


def failed_checks(results: list[dict]) -> str:
    return "\n".join(
        f"{row['label']}：{row['detail']}" for row in results if not row["passed"]
    )
