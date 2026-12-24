#!/usr/bin/env python3
"""Генератор эталонных PDF-документов комплекта по ГОСТ 19.104-78 и ГОСТ 19.106-78.

Формирует из единых исходников Markdown (`docs/*.md`):
1. `docs/pdf/RU.TRPO.00001-01_TZ_01.pdf` — Техническое задание (`RU.ТРПО.00001-01 ТЗ 01`)
2. `docs/pdf/RU.TRPO.00001-01_13_01.pdf` — Описание программы (`RU.ТРПО.00001-01 13 01`)
3. `docs/pdf/RU.TRPO.00001-01_33_01.pdf` — Руководство программиста (`RU.ТРПО.00001-01 33 01`)
4. `docs/pdf/RU.TRPO.00001-01_Full_Set.pdf` — Полный комплект программной документации (с закладками)

Особенности оформления по ЕСПД:
- Формат А4 без чертёжных рамок (ГОСТ 19.106-78), поля: левое 25 мм, правое 10 мм, верхнее 20 мм, нижнее 20 мм.
- Шрифт Times New Roman / Liberation Serif 14 пт, межстрочный интервал 1,5, абзацный отступ 1,25 см.
- Титульный лист по ГОСТ 19.104-78 с автоматическим подсчётом точного числа листов (`Листов N`).
- Верхний колонтитул со 2-го листа: номер страницы посередине, шифр документа справа (ГОСТ 19.106-78, п. 3.9–3.10).
- Двухпроходная сборка: точные номера страниц в разделе «СОДЕРЖАНИЕ» с отточием и кликабельными ссылками.
- Векторный рендеринг диаграмм Mermaid с подрисуночными подписями «Рисунок N — ...».
- Разворачивание всех интерактивных вкладок MkDocs (`=== "..."`) в последовательные печатные блоки.
- Завершающий «ЛИСТ РЕГИСТРАЦИИ ИЗМЕНЕНИЙ» (Форма 1 по ГОСТ 19.106-78) в конце каждого документа.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import html
import io
import pathlib
import re
import sys
import urllib.request

import markdown
from playwright.sync_api import Browser, sync_playwright
from pypdf import PdfReader, PdfWriter

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT / "docs"
DEFAULT_OUTPUT_DIR = DOCS_DIR / "pdf"
CACHE_DIR = ROOT / ".cache"
MERMAID_CACHE_PATH = CACHE_DIR / "mermaid.min.js"
MERMAID_CDN_URL = "https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js"

PORTAL_BASE_URL = "https://notfaithas.github.io/finschedule-bot-docs/"


@dataclass(frozen=True)
class DocumentSpec:
    source_md: pathlib.Path
    doc_code: str
    doc_kind: str
    output_filename: str
    figure_captions: tuple[str, ...] = ()


DOCUMENTS: tuple[DocumentSpec, ...] = (
    DocumentSpec(
        source_md=DOCS_DIR / "tz.md",
        doc_code="RU.ТРПО.00001-01 ТЗ 01",
        doc_kind="Техническое задание",
        output_filename="RU.TRPO.00001-01_TZ_01.pdf",
    ),
    DocumentSpec(
        source_md=DOCS_DIR / "program-description.md",
        doc_code="RU.ТРПО.00001-01 13 01",
        doc_kind="Описание программы",
        output_filename="RU.TRPO.00001-01_13_01.pdf",
        figure_captions=(
            "Схема модульной архитектуры ПС «ФинРасписание-Бот»",
            "Схема структуры локальной базы данных SQLite",
            "Диаграмма последовательности отказоустойчивого чтения расписания",
        ),
    ),
    DocumentSpec(
        source_md=DOCS_DIR / "programmer-guide.md",
        doc_code="RU.ТРПО.00001-01 33 01",
        doc_kind="Руководство программиста",
        output_filename="RU.TRPO.00001-01_33_01.pdf",
    ),
)

FULL_SET_FILENAME = "RU.TRPO.00001-01_Full_Set.pdf"


@dataclass
class TocEntry:
    anchor_id: str
    probe_token: str
    title: str
    level: int  # 1 = структурная часть / раздел h2, 2 = подраздел h3


@dataclass
class LriRecord:
    izm_num: str
    tag_name: str
    date_str: str


def ensure_mermaid_bundle() -> pathlib.Path:
    """Возвращает локальный путь к mermaid.min.js, скачивая при отсутствии в кэше."""
    if MERMAID_CACHE_PATH.exists() and MERMAID_CACHE_PATH.stat().st_size > 100_000:
        return MERMAID_CACHE_PATH
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Загрузка Mermaid JS из {MERMAID_CDN_URL} ...", flush=True)
    req = urllib.request.Request(
        MERMAID_CDN_URL,
        headers={"User-Agent": "FinScheduleBot-GOST-PDF-Builder/1.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    MERMAID_CACHE_PATH.write_bytes(data)
    return MERMAID_CACHE_PATH


def parse_changelog_records() -> list[LriRecord]:
    """Извлекает записи изменений из разд. 1 `docs/changelog.md` в хронологическом порядке (Изм. 1 -> Изм. N)."""
    changelog_path = DOCS_DIR / "changelog.md"
    if not changelog_path.exists():
        return []
    records: list[LriRecord] = []
    text = changelog_path.read_text(encoding="utf-8")
    in_sec1 = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## 1."):
            in_sec1 = True
            continue
        if in_sec1 and s.startswith("## "):
            break
        if not in_sec1 or not (s.startswith("|") and s.endswith("|")):
            continue
        cells = [c.strip() for c in s.split("|")[1:-1]]
        if len(cells) < 6 or cells[0].startswith(":") or "Изм." == cells[0]:
            continue
        m_izm = re.search(r"Изм\.\s*(\d+)", cells[0])
        if not m_izm:
            continue
        izm_num = m_izm.group(1)
        m_tag = re.search(r"`(v\d+\.\d+\.\d+)`", cells[1])
        tag_name = m_tag.group(1) if m_tag else "Git"
        date_str = cells[2].strip("` ")
        records.append(LriRecord(izm_num=izm_num, tag_name=tag_name, date_str=date_str))
    records.reverse()
    return records


def strip_mermaid_frontmatter(code: str) -> str:
    """Убирает YAML-блок `--- ... ---` и директивы `%%{init...}%%`, оставляя чистый код схемы для печати."""
    lines = code.splitlines()
    idx = 0
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    if idx < len(lines) and lines[idx].strip() == "---":
        idx += 1
        while idx < len(lines) and lines[idx].strip() != "---":
            idx += 1
        if idx < len(lines) and lines[idx].strip() == "---":
            lines = lines[idx + 1 :]
    cleaned = [ln for ln in lines if not ln.strip().startswith("%%{init:")]
    return "\n".join(cleaned).strip()


def preprocess_markdown(raw_md: str, figure_captions: tuple[str, ...]) -> tuple[str, str]:
    """Разделяет документ на текст Аннотации и основную часть, адаптируя конструкции MkDocs под ГОСТ."""
    # 1. Удаляем веб-панель кнопок скачивания PDF
    text = re.sub(
        r"<!--\s*pdf-exclude-start\s*-->.*?<!--\s*pdf-exclude-end\s*-->",
        "",
        raw_md,
        flags=re.DOTALL,
    )

    lines = text.splitlines()
    out_lines: list[str] = []
    i = 0
    n = len(lines)

    # 2. Удаляем верхний заголовок `# ...` и блок `!!! abstract "Реквизиты документа"`
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("# ") and not stripped.startswith("## "):
            i += 1
            continue
        if stripped.startswith('!!! abstract "Реквизиты документа"'):
            i += 1
            while i < n and (not lines[i].strip() or lines[i].startswith("    ")):
                i += 1
            continue
        break

    # 3. Извлекаем раздел `## Аннотация`
    annotation_lines: list[str] = []
    in_annotation = False
    body_raw_lines: list[str] = []

    while i < n:
        line = lines[i]
        stripped = line.strip()
        if stripped == "## Аннотация":
            in_annotation = True
            i += 1
            continue
        if in_annotation:
            if stripped.startswith("## "):
                in_annotation = False
                body_raw_lines.append(line)
            elif stripped != "---":
                annotation_lines.append(line)
            i += 1
            continue
        body_raw_lines.append(line)
        i += 1

    # 4. Преобразуем вкладки `=== "..."`, разделители `---`, блоки Mermaid и внутренние ссылки
    fig_idx = 0
    j = 0
    m = len(body_raw_lines)
    in_fence = False

    while j < m:
        line = body_raw_lines[j]
        stripped = line.strip()

        # Блоки диаграмм Mermaid (в том числе с отступом или без)
        m_mermaid = re.match(r"^\s*```mermaid.*$", line)
        if not in_fence and m_mermaid:
            j += 1
            mermaid_buf: list[str] = []
            while j < m and not re.match(r"^\s*```\s*$", body_raw_lines[j]):
                mermaid_buf.append(body_raw_lines[j])
                j += 1
            j += 1  # пропускаем закрывающий ```
            fig_idx += 1
            caption = (
                figure_captions[fig_idx - 1]
                if fig_idx - 1 < len(figure_captions)
                else f"Схема структуры и алгоритма работы (схема {fig_idx})"
            )
            clean_diagram = html.escape(strip_mermaid_frontmatter("\n".join(mermaid_buf)))
            out_lines.append("")
            out_lines.append('<figure class="gost-figure">')
            out_lines.append(f'<pre class="mermaid">{clean_diagram}</pre>')
            out_lines.append(f"<figcaption>Рисунок {fig_idx} — {html.escape(caption)}</figcaption>")
            out_lines.append("</figure>")
            out_lines.append("")
            continue

        if stripped.startswith("```"):
            in_fence = not in_fence
            out_lines.append(line)
            j += 1
            continue

        if in_fence:
            out_lines.append(line)
            j += 1
            continue

        # Убираем декоративные горизонтальные линии `---`
        if stripped == "---":
            j += 1
            continue

        # Разворачиваем вкладки `=== "Название вкладки"`
        m_tab = re.match(r'^===\s+"([^"]+)"\s*$', stripped)
        if m_tab:
            tab_title = m_tab.group(1)
            out_lines.append("")
            out_lines.append(f"**Вариант — {tab_title}:**")
            out_lines.append("")
            j += 1
            while j < m:
                tline = body_raw_lines[j]
                if not tline.strip():
                    out_lines.append("")
                    j += 1
                elif tline.startswith("    "):
                    out_lines.append(tline[4:])
                    j += 1
                else:
                    break
            continue

        out_lines.append(line)
        j += 1

    annotation_md = "\n".join(annotation_lines).strip()
    body_md = "\n".join(out_lines).strip()

    # Переписываем относительные ссылки на `.md` в нейтральный текст/ссылки на портал
    link_pattern = re.compile(r"\]\((?:docs/)?([a-zA-Z0-9_-]+)\.md(?:#[^\)]*)?\)")
    annotation_md = link_pattern.sub(
        lambda mo: f"]({PORTAL_BASE_URL}{'' if mo.group(1) == 'index' else mo.group(1) + '/'})",
        annotation_md,
    )
    body_md = link_pattern.sub(
        lambda mo: f"]({PORTAL_BASE_URL}{'' if mo.group(1) == 'index' else mo.group(1) + '/'})",
        body_md,
    )

    return annotation_md, body_md


def convert_admonitions_to_gost_notes(rendered_html: str) -> str:
    """Преобразует блоки `<div class="admonition ...">` в текстовые примечания по ГОСТ 19.106-78."""

    def repl(match: re.Match[str]) -> str:
        inner = match.group(1)
        m_title = re.search(r'<p class="admonition-title">(.*?)</p>', inner, flags=re.DOTALL)
        title = m_title.group(1).strip() if m_title else ""
        if m_title:
            inner = inner[: m_title.start()] + inner[m_title.end() :]
        inner = inner.strip()
        prefix = f"Примечание ({title}) — " if title else "Примечание — "
        if inner.startswith("<p>"):
            inner = f"<p><strong>{prefix}</strong>" + inner[3:]
        else:
            inner = f"<p><strong>{prefix}</strong></p>\n{inner}"
        return f'<div class="gost-note">{inner}</div>'

    return re.sub(
        r'<div class="admonition[^"]*">\s*(.*?)\s*</div>',
        repl,
        rendered_html,
        flags=re.DOTALL,
    )


def clean_heading_title(raw_html_heading: str) -> str:
    """Удаляет HTML-теги и лишние точки в номерах/конце заголовков разделов по ГОСТ 19.106-78."""
    plain = re.sub(r"<[^>]+>", "", raw_html_heading)
    plain = html.unescape(plain).strip()
    plain = re.sub(r"^(\d+(?:\.\d+)*)\.\s+", r"\1 ", plain)
    if plain.endswith("."):
        plain = plain[:-1]
    return plain


def instrument_headings_and_build_toc(
    body_html: str,
    include_probes: bool,
) -> tuple[str, list[TocEntry]]:
    """Присваивает якоря разделам h2/h3, оформляет Приложения с новой страницы и собирает структуру СОДЕРЖАНИЯ."""
    toc_entries: list[TocEntry] = [
        TocEntry(
            anchor_id="sec-annotation",
            probe_token="PGMK000",
            title="Аннотация",
            level=1,
        )
    ]
    counter = 1

    def heading_repl(match: re.Match[str]) -> str:
        nonlocal counter
        tag = match.group(1).lower()
        inner_html = match.group(2).strip()
        raw_plain = re.sub(r"<[^>]+>", "", inner_html)
        raw_plain = html.unescape(raw_plain).strip()

        # Проверка на Приложение («Приложение А. Перечень принятых сокращений»)
        m_app = re.match(r"^(Приложение\s+[А-ЯЁA-Z])\.\s*(.+)$", raw_plain, flags=re.IGNORECASE)
        clean_title = clean_heading_title(inner_html)
        is_numbered = bool(re.match(r"^\d+(?:\.\d+)*\s+", clean_title))

        # Ненумерованные вспомогательные подзаголовки h3 не включаем в СОДЕРЖАНИЕ
        if tag == "h3" and not is_numbered and not m_app:
            return f'<h4 class="gost-subcaption">{inner_html}</h4>'

        anchor_id = f"sec-{counter:03d}"
        probe_token = f"PGMK{counter:03d}"
        counter += 1

        level = 1 if tag == "h2" else 2
        toc_title = f"{m_app.group(1)}. {m_app.group(2).strip()}" if m_app else clean_title
        toc_entries.append(
            TocEntry(
                anchor_id=anchor_id,
                probe_token=probe_token,
                title=toc_title,
                level=level,
            )
        )
        probe_span = f'<span class="pg-probe">{probe_token}</span>' if include_probes else ""

        if tag == "h2" and m_app:
            app_num = m_app.group(1).upper()
            app_name = m_app.group(2).strip()
            return (
                f'<div class="gost-appendix-header" id="{anchor_id}">'
                f'<div class="app-code">{html.escape(app_num)}{probe_span}</div>'
                f'<div class="app-status">(справочное)</div>'
                f'<div class="app-title">{html.escape(app_name)}</div>'
                f"</div>"
            )

        display_html = re.sub(r"^(\d+(?:\.\d+)*)\.\s+", r"\1 ", inner_html)
        if display_html.endswith("."):
            display_html = display_html[:-1]

        return f'<{tag} id="{anchor_id}" class="gost-{tag}">{display_html}{probe_span}</{tag}>'

    instrumented = re.sub(
        r"<(h[23])(?:\s+[^>]*)?>(.*?)</\1>",
        heading_repl,
        body_html,
        flags=re.DOTALL | re.IGNORECASE,
    )

    toc_entries.append(
        TocEntry(
            anchor_id="sec-lri",
            probe_token=f"PGMK{counter:03d}",
            title="Лист регистрации изменений",
            level=1,
        )
    )
    return instrumented, toc_entries


def render_lri_table(records: list[LriRecord], total_pages: int | str) -> str:
    """Формирует 10-графовую таблицу «Лист регистрации изменений» по Форме 1 ГОСТ 19.106-78."""
    rows_html: list[str] = []
    # Показываем актуальные изменения (до 10 последних, чтобы таблица помещалась на 1 лист)
    shown = records[-10:]
    for rec in shown:
        rows_html.append(
            "<tr>"
            f'<td class="c-center">{html.escape(rec.izm_num)}</td>'
            '<td class="c-center">Все</td>'
            '<td class="c-center">—</td>'
            '<td class="c-center">—</td>'
            '<td class="c-center">—</td>'
            f'<td class="c-center">{total_pages}</td>'
            f'<td class="c-center">Git {html.escape(rec.tag_name)}</td>'
            '<td class="c-center">—</td>'
            '<td class="c-center">Сергеев</td>'
            f'<td class="c-center">{html.escape(rec.date_str)}</td>'
            "</tr>"
        )

    empty_count = max(6, 16 - len(shown))
    for _ in range(empty_count):
        rows_html.append(
            '<tr class="lri-empty-row">'
            + "".join("<td>&nbsp;</td>" for _ in range(10))
            + "</tr>"
        )

    return f"""
    <table class="gost-lri-table">
      <thead>
        <tr>
          <th rowspan="2" style="width: 7%;">Изм.</th>
          <th colspan="4" style="width: 34%;">Номера листов (страниц)</th>
          <th rowspan="2" style="width: 11%;">Всего листов (страниц) в докум.</th>
          <th rowspan="2" style="width: 14%;">№ документа</th>
          <th rowspan="2" style="width: 13%;">Входящий № сопроводительного докум. и дата</th>
          <th rowspan="2" style="width: 10%;">Подп.</th>
          <th rowspan="2" style="width: 11%;">Дата</th>
        </tr>
        <tr>
          <th style="width: 8.5%;">изменён-<br>ных</th>
          <th style="width: 8.5%;">заменён-<br>ных</th>
          <th style="width: 8.5%;">новых</th>
          <th style="width: 8.5%;">аннулиро-<br>ванных</th>
        </tr>
      </thead>
      <tbody>
        {''.join(rows_html)}
      </tbody>
    </table>
    """


def build_gost_css(doc_code: str) -> str:
    escaped_code = doc_code.replace('"', '\\"')
    return f"""
    @page {{
      size: A4 portrait;
      margin: 22mm 10mm 20mm 25mm;
      @top-center {{
        content: counter(page);
        font-family: "Times New Roman", "Liberation Serif", serif;
        font-size: 12pt;
        color: #000000;
        vertical-align: bottom;
        padding-bottom: 4mm;
      }}
      @top-right {{
        content: "{escaped_code}";
        font-family: "Times New Roman", "Liberation Serif", serif;
        font-size: 12pt;
        color: #000000;
        vertical-align: bottom;
        padding-bottom: 4mm;
      }}
    }}

    @page :first {{
      margin: 20mm 10mm 20mm 25mm;
      @top-center {{
        content: none;
      }}
      @top-right {{
        content: none;
      }}
    }}

    * {{
      box-sizing: border-box;
    }}

    html, body {{
      margin: 0;
      padding: 0;
      background: #ffffff;
      color: #000000;
      font-family: "Times New Roman", "Liberation Serif", "PT Serif", serif;
      font-size: 14pt;
      line-height: 1.5;
      -webkit-print-color-adjust: exact;
      print-color-adjust: exact;
    }}

    a {{
      color: #000000;
      text-decoration: none;
    }}

    .pg-probe {{
      font-size: 1pt;
      line-height: 1;
      color: #ffffff;
      user-select: none;
    }}

    /* --- ТИТУЛЬНЫЙ ЛИСТ ПО ГОСТ 19.104-78 --- */
    .gost-title-page {{
      height: 255mm;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      page-break-after: always;
      break-after: page;
    }}

    .tp-org {{
      text-align: center;
      font-size: 13pt;
      line-height: 1.35;
      text-transform: uppercase;
      font-weight: normal;
      margin-top: 2mm;
    }}

    .tp-approvals {{
      display: flex;
      justify-content: space-between;
      margin-top: 10mm;
      font-size: 12.5pt;
      line-height: 1.35;
    }}

    .tp-col-left {{
      width: 46%;
    }}

    .tp-col-right {{
      width: 48%;
    }}

    .tp-stamp-heading {{
      font-weight: bold;
      letter-spacing: 0.04em;
      margin-bottom: 2mm;
    }}

    .tp-sign-line {{
      margin-top: 6mm;
    }}

    .tp-center-block {{
      text-align: center;
      margin: auto 0;
      padding: 8mm 0;
    }}

    .tp-prog-name {{
      font-size: 14pt;
      line-height: 1.45;
      text-transform: uppercase;
      font-weight: bold;
      margin-bottom: 7mm;
    }}

    .tp-doc-kind {{
      font-size: 16pt;
      line-height: 1.4;
      font-weight: bold;
      margin-bottom: 8mm;
    }}

    .tp-doc-code {{
      font-size: 14pt;
      line-height: 1.5;
      margin-bottom: 2mm;
    }}

    .tp-sheet-count {{
      font-size: 14pt;
      line-height: 1.5;
    }}

    .tp-developers {{
      display: flex;
      justify-content: flex-end;
      font-size: 12.5pt;
      line-height: 1.4;
      margin-bottom: 12mm;
    }}

    .tp-dev-box {{
      width: 58%;
    }}

    .tp-year {{
      text-align: center;
      font-size: 14pt;
    }}

    /* --- СТРУКТУРНЫЕ ЧАСТИ (АННОТАЦИЯ, СОДЕРЖАНИЕ, ЛРИ) --- */
    .gost-structural-page {{
      page-break-before: always;
      break-before: page;
    }}

    .gost-structural-title {{
      text-align: center;
      font-size: 14pt;
      font-weight: bold;
      text-transform: uppercase;
      margin: 0 0 8mm 0;
      text-indent: 0;
    }}

    /* --- СОДЕРЖАНИЕ С ОТТОЧИЕМ --- */
    .gost-toc-list {{
      margin: 0;
      padding: 0;
      list-style: none;
    }}

    .gost-toc-item {{
      display: flex;
      align-items: baseline;
      font-size: 13.5pt;
      line-height: 1.45;
      margin-bottom: 1.5mm;
    }}

    .gost-toc-item.level-2 {{
      padding-left: 10mm;
      font-size: 13pt;
    }}

    .gost-toc-title {{
      flex: 0 1 auto;
    }}

    .gost-toc-leaders {{
      flex: 1 1 auto;
      border-bottom: 1px dotted #000000;
      margin: 0 2.5mm;
      min-width: 10mm;
      transform: translateY(-3px);
    }}

    .gost-toc-page {{
      flex: 0 0 auto;
      text-align: right;
      min-width: 7mm;
    }}

    /* --- ОСНОВНОЙ ТЕКСТ И ЗАГОЛОВКИ ПО ГОСТ 19.106-78 --- */
    .gost-body p {{
      text-indent: 1.25cm;
      text-align: justify;
      margin: 0 0 2mm 0;
    }}

    .gost-h2 {{
      font-size: 14pt;
      font-weight: bold;
      line-height: 1.4;
      margin: 8mm 0 4mm 0;
      text-indent: 1.25cm;
      text-align: left;
      page-break-after: avoid;
      break-after: avoid;
    }}

    .gost-body > .gost-h2:first-child {{
      margin-top: 0;
    }}

    .gost-h3 {{
      font-size: 14pt;
      font-weight: bold;
      line-height: 1.4;
      margin: 6mm 0 3mm 0;
      text-indent: 1.25cm;
      text-align: left;
      page-break-after: avoid;
      break-after: avoid;
    }}

    .gost-body h4 {{
      font-size: 14pt;
      font-weight: bold;
      line-height: 1.4;
      margin: 5mm 0 2.5mm 0;
      text-indent: 1.25cm;
      text-align: left;
      page-break-after: avoid;
      break-after: avoid;
    }}

    .gost-body ul,
    .gost-body ol {{
      margin: 1.5mm 0 3mm 0;
      padding-left: 1.8cm;
      text-align: justify;
    }}

    .gost-body li {{
      margin-bottom: 1.2mm;
    }}

    .gost-body li p {{
      text-indent: 0;
      margin: 0 0 1mm 0;
    }}

    .gost-note {{
      margin: 3mm 0 4mm 0;
      font-size: 12.5pt;
      line-height: 1.4;
    }}

    .gost-note p {{
      text-indent: 1.25cm;
      text-align: justify;
      margin: 0 0 1.5mm 0;
    }}

    /* --- ПРИЛОЖЕНИЯ --- */
    .gost-appendix-header {{
      page-break-before: always;
      break-before: page;
      text-align: center;
      margin-bottom: 6mm;
      page-break-after: avoid;
      break-after: avoid;
    }}

    .gost-appendix-header .app-code {{
      font-size: 14pt;
      font-weight: bold;
      text-transform: uppercase;
    }}

    .gost-appendix-header .app-status {{
      font-size: 13pt;
      margin: 1mm 0 3mm 0;
    }}

    .gost-appendix-header .app-title {{
      font-size: 14pt;
      font-weight: bold;
    }}

    /* --- ИНЛАЙН-КОД И ЛИСТИНГИ --- */
    code {{
      font-family: "Consolas", "Liberation Mono", "Courier New", monospace;
      font-size: 10.5pt;
    }}

    pre:not(.mermaid) {{
      font-family: "Consolas", "Liberation Mono", "Courier New", monospace;
      font-size: 9.5pt;
      line-height: 1.25;
      border: 0.6pt solid #000000;
      padding: 2.5mm 3mm;
      margin: 2.5mm 0 4mm 0;
      white-space: pre-wrap;
      overflow-wrap: break-word;
      word-break: normal;
      background: #ffffff;
      page-break-inside: avoid;
      break-inside: avoid;
    }}

    pre:not(.mermaid) code {{
      font-size: 9.5pt;
      background: none;
      padding: 0;
    }}

    /* --- ТАБЛИЦЫ ПО ГОСТ 19.106-78 --- */
    table {{
      width: 100%;
      border-collapse: collapse;
      margin: 3.5mm 0 5mm 0;
      font-size: 10.5pt;
      line-height: 1.22;
    }}

    thead {{
      display: table-header-group;
    }}

    tr {{
      page-break-inside: avoid;
      break-inside: avoid;
    }}

    th, td {{
      border: 0.75pt solid #000000;
      padding: 1.8mm 2.2mm;
      vertical-align: top;
      text-align: left;
      overflow-wrap: break-word;
      word-break: normal;
    }}

    th {{
      font-weight: bold;
      text-align: center;
      vertical-align: middle;
      background: #ffffff;
    }}

    td p {{
      text-indent: 0 !important;
      margin: 0 !important;
      text-align: left !important;
    }}

    td code {{
      font-size: 9.5pt;
    }}

    /* --- РИСУНКИ И СХЕМЫ MERMAID --- */
    .gost-figure {{
      margin: 5mm 0 6mm 0;
      text-align: center;
      page-break-inside: avoid;
      break-inside: avoid;
    }}

    .gost-figure pre.mermaid {{
      border: none;
      margin: 0 auto 3mm auto;
      padding: 0;
      text-align: center;
      background: transparent;
    }}

    .gost-figure svg {{
      max-width: 100% !important;
      max-height: 195mm !important;
      height: auto !important;
    }}

    .gost-figure figcaption {{
      font-size: 12.5pt;
      line-height: 1.35;
      text-align: center;
      font-weight: normal;
      margin-top: 2mm;
    }}

    /* --- ТАБЛИЦА ЛРИ (ФОРМА 1 ГОСТ 19.106-78) --- */
    .gost-lri-table {{
      font-size: 9.5pt;
      line-height: 1.15;
    }}

    .gost-lri-table th {{
      font-size: 9pt;
      padding: 1.5mm 1mm;
    }}

    .gost-lri-table td {{
      padding: 1.4mm 1.2mm;
      height: 7.5mm;
      vertical-align: middle;
    }}

    .gost-lri-table td.c-center {{
      text-align: center;
    }}
    """


def compose_document_html(
    spec: DocumentSpec,
    annotation_html: str,
    body_html: str,
    toc_entries: list[TocEntry],
    page_map: dict[str, int],
    total_pages: int | str,
    lri_records: list[LriRecord],
    include_probes: bool,
) -> str:
    """Собирает полный HTML-макет документа по ГОСТ 19.104-78 и ГОСТ 19.106-78."""
    ann_probe = '<span class="pg-probe">PGMK000</span>' if include_probes else ""
    lri_probe_token = toc_entries[-1].probe_token
    lri_probe = f'<span class="pg-probe">{lri_probe_token}</span>' if include_probes else ""

    toc_items_html: list[str] = []
    for entry in toc_entries:
        pg_num = page_map.get(entry.probe_token, "00")
        lvl_class = f"level-{entry.level}"
        toc_items_html.append(
            f'<li class="gost-toc-item {lvl_class}">'
            f'<a class="gost-toc-title" href="#{entry.anchor_id}">{html.escape(entry.title)}</a>'
            f'<span class="gost-toc-leaders"></span>'
            f'<a class="gost-toc-page" href="#{entry.anchor_id}">{pg_num}</a>'
            f"</li>"
        )

    lri_table_html = render_lri_table(lri_records, total_pages)
    css = build_gost_css(spec.doc_code)

    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <title>{html.escape(spec.doc_code)} — {html.escape(spec.doc_kind)}</title>
  <style>{css}</style>
</head>
<body>
  <!-- ЛИСТ 1: ТИТУЛЬНЫЙ ЛИСТ ПО ГОСТ 19.104-78 -->
  <section class="gost-title-page">
    <div class="tp-org">
      ФИНАНСОВЫЙ УНИВЕРСИТЕТ ПРИ ПРАВИТЕЛЬСТВЕ<br>
      РОССИЙСКОЙ ФЕДЕРАЦИИ
    </div>

    <div class="tp-approvals">
      <div class="tp-col-left"></div>
      <div class="tp-col-right">
        <div class="tp-stamp-heading">УТВЕРЖДАЮ</div>
        <div>Преподаватель дисциплины<br>«Документирование программного обеспечения»</div>
        <div class="tp-sign-line">_____________ В. И. Ермилин</div>
        <div>«___» _____________ 2026 г.</div>
      </div>
    </div>

    <div class="tp-center-block">
      <div class="tp-prog-name">
        ПРОГРАММНОЕ СРЕДСТВО<br>
        «TELEGRAM-БОТ РАСПИСАНИЯ УЧЕБНЫХ ГРУПП ВУЗА»<br>
        (ПС «ФИНРАСПИСАНИЕ-БОТ»)
      </div>
      <div class="tp-doc-kind">{html.escape(spec.doc_kind)}</div>
      <div class="tp-doc-code">{html.escape(spec.doc_code)}</div>
      <div class="tp-sheet-count">Листов {total_pages}</div>
    </div>

    <div class="tp-developers">
      <div class="tp-dev-box">
        <div>Разработчик, студент гр. ТРПО23-2</div>
        <div class="tp-sign-line">_____________ И. Д. Сергеев</div>
        <div>«___» декабря 2026 г.</div>
      </div>
    </div>

    <div class="tp-year">2026</div>
  </section>

  <!-- ЛИСТ 2: АННОТАЦИЯ -->
  <section class="gost-structural-page gost-body" id="sec-annotation">
    <h2 class="gost-structural-title">АННОТАЦИЯ{ann_probe}</h2>
    {annotation_html}
  </section>

  <!-- ЛИСТ 3: СОДЕРЖАНИЕ -->
  <section class="gost-structural-page">
    <h2 class="gost-structural-title">СОДЕРЖАНИЕ</h2>
    <ul class="gost-toc-list">
      {''.join(toc_items_html)}
    </ul>
  </section>

  <!-- ОСНОВНАЯ ЧАСТЬ ДОКУМЕНТА -->
  <section class="gost-structural-page gost-body">
    {body_html}
  </section>

  <!-- ЗАВЕРШАЮЩИЙ ЛИСТ: ЛИСТ РЕГИСТРАЦИИ ИЗМЕНЕНИЙ (ФОРМА 1 ГОСТ 19.106-78) -->
  <section class="gost-structural-page" id="sec-lri">
    <h2 class="gost-structural-title">ЛИСТ РЕГИСТРАЦИИ ИЗМЕНЕНИЙ{lri_probe}</h2>
    {lri_table_html}
  </section>
</body>
</html>
"""


def render_html_to_pdf_bytes(
    browser: Browser,
    html_doc: str,
    mermaid_js_path: pathlib.Path,
) -> bytes:
    """Рендерит HTML с диаграммами Mermaid в PDF через Headless Chromium."""
    page = browser.new_page()
    try:
        page.set_content(html_doc, wait_until="load")
        if 'class="mermaid"' in html_doc:
            page.add_script_tag(path=str(mermaid_js_path))
            page.evaluate(
                """async () => {
                    mermaid.initialize({
                        startOnLoad: false,
                        theme: 'neutral',
                        securityLevel: 'loose',
                        flowchart: { htmlLabels: true, curve: 'basis' },
                        er: { fontSize: 13, layoutDirection: 'LR' },
                        sequence: { actorFontSize: 13, messageFontSize: 12, noteFontSize: 12 }
                    });
                    await mermaid.run({ querySelector: '.mermaid' });
                }"""
            )
        pdf_bytes = page.pdf(
            format="A4",
            print_background=True,
            prefer_css_page_size=True,
        )
        return pdf_bytes
    finally:
        page.close()


def extract_probe_pages(pdf_bytes: bytes, toc_entries: list[TocEntry]) -> tuple[int, dict[str, int]]:
    """Извлекает из PDF первого прохода общее число страниц и точные страницы всех заголовков."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    total_pages = len(reader.pages)
    page_map: dict[str, int] = {}

    for page_num, page in enumerate(reader.pages, start=1):
        txt = page.extract_text() or ""
        compact = re.sub(r"\s+", "", txt)
        for entry in toc_entries:
            if entry.probe_token not in page_map and entry.probe_token in compact:
                page_map[entry.probe_token] = page_num

    return total_pages, page_map


def build_single_document_pdf(
    browser: Browser,
    spec: DocumentSpec,
    mermaid_js_path: pathlib.Path,
    lri_records: list[LriRecord],
    output_dir: pathlib.Path,
) -> tuple[pathlib.Path, int]:
    """Выполняет двухпроходную сборку одного документа комплекта по ГОСТ 19."""
    raw_md = spec.source_md.read_text(encoding="utf-8")
    annotation_md, body_md = preprocess_markdown(raw_md, spec.figure_captions)

    md_converter = markdown.Markdown(
        extensions=["tables", "admonition", "pymdownx.superfences", "sane_lists"]
    )
    annotation_html = convert_admonitions_to_gost_notes(md_converter.convert(annotation_md))
    md_converter.reset()
    raw_body_html = convert_admonitions_to_gost_notes(md_converter.convert(body_md))

    # Проход 1: расстановка маркеров страниц для точного расчёта СОДЕРЖАНИЯ и «Листов N»
    probed_body_html, toc_entries = instrument_headings_and_build_toc(raw_body_html, include_probes=True)
    pass1_html = compose_document_html(
        spec=spec,
        annotation_html=annotation_html,
        body_html=probed_body_html,
        toc_entries=toc_entries,
        page_map={},
        total_pages="00",
        lri_records=lri_records,
        include_probes=True,
    )
    pass1_pdf = render_html_to_pdf_bytes(browser, pass1_html, mermaid_js_path)
    total_pages, page_map = extract_probe_pages(pass1_pdf, toc_entries)

    # Проход 2: чистовой рендер без маркеров с реальными номерами страниц
    clean_body_html, _ = instrument_headings_and_build_toc(raw_body_html, include_probes=False)
    pass2_html = compose_document_html(
        spec=spec,
        annotation_html=annotation_html,
        body_html=clean_body_html,
        toc_entries=toc_entries,
        page_map=page_map,
        total_pages=total_pages,
        lri_records=lri_records,
        include_probes=False,
    )
    final_pdf = render_html_to_pdf_bytes(browser, pass2_html, mermaid_js_path)

    # Контроль стабильности числа страниц после подстановки цифр
    final_count = len(PdfReader(io.BytesIO(final_pdf)).pages)
    if final_count != total_pages:
        pass3_html = compose_document_html(
            spec=spec,
            annotation_html=annotation_html,
            body_html=clean_body_html,
            toc_entries=toc_entries,
            page_map=page_map,
            total_pages=final_count,
            lri_records=lri_records,
            include_probes=False,
        )
        final_pdf = render_html_to_pdf_bytes(browser, pass3_html, mermaid_js_path)
        total_pages = len(PdfReader(io.BytesIO(final_pdf)).pages)

    out_path = output_dir / spec.output_filename
    out_path.write_bytes(final_pdf)
    print(f"  [OK] {spec.doc_code} -> {out_path.relative_to(ROOT)} (листов: {total_pages})", flush=True)
    return out_path, total_pages


def build_full_set_cover_pdf(
    browser: Browser,
    mermaid_js_path: pathlib.Path,
    built_docs: list[tuple[DocumentSpec, pathlib.Path, int]],
) -> bytes:
    """Рендерит обложку и ведомость полного комплекта программной документации (`RU.ТРПО.00001-01`)."""
    total_set_sheets = 1 + sum(cnt for _, _, cnt in built_docs)
    rows = []
    for idx, (spec, _, cnt) in enumerate(built_docs, start=1):
        rows.append(
            "<tr>"
            f'<td style="text-align:center;">{idx}</td>'
            f"<td>{html.escape(spec.doc_code)}</td>"
            f"<td>{html.escape(spec.doc_kind)}</td>"
            f'<td style="text-align:center;">{cnt}</td>'
            "<td>Электронный подлинник / PDF по ГОСТ 19.106-78</td>"
            "</tr>"
        )

    css = build_gost_css("RU.ТРПО.00001-01")
    cover_html = f"""<!DOCTYPE html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <title>Комплект программной документации RU.ТРПО.00001-01</title>
  <style>{css}</style>
</head>
<body>
  <section class="gost-title-page" style="page-break-after: avoid; break-after: avoid;">
    <div class="tp-org">
      ФИНАНСОВЫЙ УНИВЕРСИТЕТ ПРИ ПРАВИТЕЛЬСТВЕ<br>
      РОССИЙСКОЙ ФЕДЕРАЦИИ
    </div>

    <div class="tp-center-block" style="margin: 12mm 0 6mm 0; padding: 0;">
      <div class="tp-prog-name">
        ПРОГРАММНОЕ СРЕДСТВО<br>
        «TELEGRAM-БОТ РАСПИСАНИЯ УЧЕБНЫХ ГРУПП ВУЗА»<br>
        (ПС «ФИНРАСПИСАНИЕ-БОТ»)
      </div>
      <div class="tp-doc-kind">Комплект программной документации</div>
      <div class="tp-doc-code">RU.ТРПО.00001-01</div>
      <div class="tp-sheet-count">Всего листов в томе: {total_set_sheets}</div>
    </div>

    <div>
      <p style="text-align:center; font-weight:bold; margin: 0 0 3mm 0;">ВЕДОМОСТЬ ДОКУМЕНТОВ КОМПЛЕКТА</p>
      <table>
        <thead>
          <tr>
            <th style="width: 7%;">№</th>
            <th style="width: 26%;">Обозначение</th>
            <th style="width: 28%;">Наименование документа</th>
            <th style="width: 12%;">Кол-во листов</th>
            <th style="width: 27%;">Примечание</th>
          </tr>
        </thead>
        <tbody>
          {''.join(rows)}
        </tbody>
      </table>
    </div>

    <div class="tp-developers" style="margin-top: 8mm; margin-bottom: 4mm;">
      <div class="tp-dev-box">
        <div>Разработчик: студент гр. ТРПО23-2 И. Д. Сергеев</div>
        <div>Руководитель дисциплины: В. И. Ермилин</div>
      </div>
    </div>

    <div class="tp-year">2026</div>
  </section>
</body>
</html>
"""
    return render_html_to_pdf_bytes(browser, cover_html, mermaid_js_path)


def merge_full_set_pdf(
    cover_pdf_bytes: bytes,
    built_docs: list[tuple[DocumentSpec, pathlib.Path, int]],
    output_dir: pathlib.Path,
) -> pathlib.Path:
    """Объединяет обложку комплекта и 3 документа ЕСПД в единый PDF с интерактивными закладками."""
    writer = PdfWriter()

    cover_reader = PdfReader(io.BytesIO(cover_pdf_bytes))
    for page in cover_reader.pages:
        writer.add_page(page)
    writer.add_outline_item(title="Ведомость комплекта (RU.ТРПО.00001-01)", page_number=0)

    current_page_idx = len(cover_reader.pages)
    for spec, pdf_path, _ in built_docs:
        reader = PdfReader(str(pdf_path))
        start_idx = current_page_idx
        for page in reader.pages:
            writer.add_page(page)
        writer.add_outline_item(title=f"{spec.doc_kind} ({spec.doc_code})", page_number=start_idx)
        current_page_idx += len(reader.pages)

    full_path = output_dir / FULL_SET_FILENAME
    with full_path.open("wb") as f:
        writer.write(f)
    print(
        f"  [OK] Сводный том комплекта -> {full_path.relative_to(ROOT)} (всего листов: {current_page_idx})",
        flush=True,
    )
    return full_path


def launch_chromium(pw) -> Browser:
    """Запускает системный Chrome (Linux CI), Edge (Windows) или встроенный Chromium Playwright."""
    launch_args = ["--no-sandbox", "--disable-dev-shm-usage"]
    for channel in ("chrome", "msedge", None):
        try:
            if channel:
                return pw.chromium.launch(channel=channel, headless=True, args=launch_args)
            return pw.chromium.launch(headless=True, args=launch_args)
        except Exception:
            continue
    raise RuntimeError(
        "Не удалось запустить браузер Chromium/Chrome/Edge. "
        "Установите браузер или выполните: playwright install chromium"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Сборка PDF-комплекта документации по ГОСТ 19.104-78 / 19.106-78")
    parser.add_argument(
        "--output-dir",
        type=pathlib.Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Каталог сохранения PDF-файлов (по умолчанию docs/pdf)",
    )
    args = parser.parse_args()

    output_dir: pathlib.Path = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    mermaid_js_path = ensure_mermaid_bundle()
    lri_records = parse_changelog_records()

    print("Сборка комплекта PDF по ГОСТ 19.104-78 и ГОСТ 19.106-78...", flush=True)
    with sync_playwright() as pw:
        browser = launch_chromium(pw)
        try:
            built_docs: list[tuple[DocumentSpec, pathlib.Path, int]] = []
            for spec in DOCUMENTS:
                pdf_path, sheet_count = build_single_document_pdf(
                    browser=browser,
                    spec=spec,
                    mermaid_js_path=mermaid_js_path,
                    lri_records=lri_records,
                    output_dir=output_dir,
                )
                built_docs.append((spec, pdf_path, sheet_count))

            cover_bytes = build_full_set_cover_pdf(browser, mermaid_js_path, built_docs)
            merge_full_set_pdf(cover_bytes, built_docs, output_dir)
        finally:
            browser.close()

    print("OK: Все 4 PDF-документа по ГОСТ успешно сформированы.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
