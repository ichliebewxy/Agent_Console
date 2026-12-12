"""Validate the optional delivery contracts accepted by chat and goal requests."""

import re
from pathlib import Path, PureWindowsPath
from typing import Annotated, Literal

from artifact_service import DELIVERABLES_DIR
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from settings import LOCAL_RUN_COMMAND_MAX_CHARS

CheckText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
]


class ArtifactCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: CheckText

    @field_validator("path")
    @classmethod
    def artifact_path(cls, value: str) -> str:
        path = value.replace("\\", "/").removeprefix(f"{DELIVERABLES_DIR}/")
        if (
            PureWindowsPath(path).anchor
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or re.search(r'[\x00-\x1f:<>|"?*]', path)
        ):
            raise ValueError("请使用 deliverables 内的相对文件路径")
        return path


class FileCheck(ArtifactCheck):
    kind: Literal["file_exists", "file_nonempty"]


class TableSpec(ArtifactCheck):
    columns: list[CheckText] = Field(min_length=1, max_length=128)

    @field_validator("path")
    @classmethod
    def table_format(cls, value: str) -> str:
        if Path(value).suffix.lower() not in {".csv", ".tsv", ".xlsx"}:
            raise ValueError("表格验收支持 CSV、TSV 和 XLSX")
        return value


class TableCheck(TableSpec):
    kind: Literal["table_columns"]


class TableDataCheck(TableSpec):
    kind: Literal["table_data"]
    min_rows: int = Field(default=1, strict=True, ge=1, le=100_000)
    unique_by: CheckText | None = None


class TestCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["test_exit_code"]
    command: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=LOCAL_RUN_COMMAND_MAX_CHARS
        ),
    ]


AcceptanceCheck = Annotated[
    FileCheck | TableCheck | TableDataCheck | TestCheck, Field(discriminator="kind")
]
