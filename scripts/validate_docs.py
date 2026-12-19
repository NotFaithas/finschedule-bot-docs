#!/usr/bin/env python3
"""Автоматический нормоконтроль и линтинг комплекта документации Docs-as-Code.

Проверяет:
1. Отсутствие артефактов экранирования `\\|` внутри инлайн-кода и целостность таблиц Markdown.
2. Наличие атрибута `{ data-search-exclude }` и структурную целостность блоков диаграмм Mermaid
   (с поддержкой YAML-конфигурации `--- ... ---` в начале блока Mermaid).
3. Наличие обязательных реквизитов ЕСПД и раздела «Аннотация» в трёх программных документах.
"""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT / "docs"

ESPD_DOCS = [
    DOCS_DIR / "tz.md",
    DOCS_DIR / "program-description.md",
    DOCS_DIR / "programmer-guide.md",
]

INLINE_ESCAPED_PIPE_RE = re.compile(r"`[^`\n]*\\\|[^`\n]*`")
FENCE_OPEN_RE = re.compile(r"^(\s*)```mermaid(.*)$")
FENCE_CLOSE_RE = re.compile(r"^\s*```\s*$")
VALID_MERMAID_TYPES = ("flowchart ", "graph ", "sequenceDiagram", "erDiagram", "stateDiagram", "classDiagram")
MERMAID_BLOCK_OPEN_RE = re.compile(r"^\s*(subgraph|alt|loop|opt|par|critical|rect)\b")
MERMAID_BLOCK_CLOSE_RE = re.compile(r"^\s*end\s*$")


def strip_mermaid_frontmatter(lines: list[str]) -> list[str]:
    """Удаляет опциональный YAML-заголовок `--- ... ---` в начале блока Mermaid."""
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx < len(lines) and lines[idx].strip() == "---":
        idx += 1
        while idx < len(lines) and lines[idx].strip() != "---":
            idx += 1
        if idx < len(lines) and lines[idx].strip() == "---":
            return lines[idx + 1 :]
    return lines


def check_markdown_files() -> list[str]:
    errors: list[str] = []
    md_files = sorted(list(DOCS_DIR.glob("*.md")) + [ROOT / "README.md"])

    for path in md_files:
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        rel = path.relative_to(ROOT)

        in_code_fence = False
        in_mermaid = False
        mermaid_start = 0
        mermaid_lines: list[str] = []
        table_cols: int | None = None

        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()

            if not in_code_fence:
                m_mermaid = FENCE_OPEN_RE.match(line)
                if m_mermaid:
                    in_code_fence = True
                    in_mermaid = True
                    mermaid_start = idx
                    mermaid_lines = []
                    attr_part = m_mermaid.group(2)
                    if "data-search-exclude" not in attr_part:
                        errors.append(
                            f"{rel}:{idx}: блок ```mermaid должен содержать '{{ data-search-exclude }}' "
                            "для исключения кода диаграммы из поискового индекса"
                        )
                    continue
                if stripped.startswith("```"):
                    in_code_fence = True
                    table_cols = None
                    continue
            else:
                if FENCE_CLOSE_RE.match(line):
                    if in_mermaid:
                        errors.extend(validate_mermaid_block(rel, mermaid_start, mermaid_lines))
                    in_code_fence = False
                    in_mermaid = False
                    continue
                if in_mermaid:
                    mermaid_lines.append(line)
                continue

            if INLINE_ESCAPED_PIPE_RE.search(line):
                errors.append(f"{rel}:{idx}: обнаружен экранированный слеш '\\|' внутри инлайн-кода")

            if stripped.startswith("|") and stripped.endswith("|"):
                cols = len([c for c in re.split(r"(?<!\\)\|", stripped)[1:-1]])
                if table_cols is None:
                    table_cols = cols
                elif cols != table_cols:
                    errors.append(
                        f"{rel}:{idx}: несовпадение числа столбцов таблицы (ожидалось {table_cols}, получено {cols})"
                    )
            else:
                table_cols = None

        if in_code_fence:
            errors.append(f"{rel}: незакрытый блок кода ```")

    return errors


def validate_mermaid_block(rel: pathlib.Path, start_line: int, lines: list[str]) -> list[str]:
    errors: list[str] = []
    body_lines = strip_mermaid_frontmatter(lines)
    content_lines = [
        ln.strip()
        for ln in body_lines
        if ln.strip() and not ln.strip().startswith("%%")
    ]
    if not content_lines:
        errors.append(f"{rel}:{start_line}: пустой блок диаграммы Mermaid")
        return errors

    header = content_lines[0]
    if not any(header.startswith(prefix) for prefix in VALID_MERMAID_TYPES):
        errors.append(f"{rel}:{start_line}: неизвестный тип диаграммы Mermaid '{header}'")

    depth = 0
    for offset, raw in enumerate(lines, start=1):
        s = raw.strip()
        if not s or s.startswith("%%"):
            continue
        if r"\n" in raw:
            errors.append(
                f"{rel}:{start_line + offset}: используйте '<br/>' вместо литерала '\\n' в подписях Mermaid"
            )
        if MERMAID_BLOCK_OPEN_RE.match(s):
            depth += 1
        elif MERMAID_BLOCK_CLOSE_RE.match(s):
            depth -= 1
            if depth < 0:
                errors.append(f"{rel}:{start_line + offset}: лишний оператор 'end' в диаграмме Mermaid")

    if depth != 0:
        errors.append(f"{rel}:{start_line}: несбалансированные блоки (subgraph/alt/loop .. end) в Mermaid")

    return errors


def check_espd_requisites() -> list[str]:
    errors: list[str] = []
    required_markers = [
        "Обозначение документа:",
        "Обозначение программы:",
        "`RU.ТРПО.00001-01`",
        "Исполнитель:",
        "Представлено на согласование:",
        "Статус документа:",
        "## Аннотация",
    ]
    for doc in ESPD_DOCS:
        text = doc.read_text(encoding="utf-8")
        rel = doc.relative_to(ROOT)
        for marker in required_markers:
            if marker not in text:
                errors.append(f"{rel}: отсутствует обязательный реквизит/раздел '{marker}'")
    return errors


def main() -> int:
    all_errors = check_markdown_files() + check_espd_requisites()
    if all_errors:
        print("ОШИБКА НОРМОКОНТРОЛЯ ДОКУМЕНТАЦИИ:", file=sys.stderr)
        for err in all_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("OK: Все проверки разметки Markdown, диаграмм Mermaid и реквизитов ЕСПД успешно пройдены.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
