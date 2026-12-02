#!/usr/bin/env python3
"""把《科技管理研究》整期 PDF 转为按篇、可追溯的 Agent 阅读版 Markdown。"""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
PDF_DIR = ROOT / "原刊PDF"
OUT_DIR = ROOT / "按篇MD"
INDEX_FILE = ROOT / "00-语料索引.md"
CHECK_FILE = ROOT / "00-处理与校验说明.md"
USAGE_FILE = ROOT / "00-Agent使用说明.md"

DOI_RE = re.compile(
    r"^\s*doi\s*:\s*(10\.3969/j\.issn\.1000-7695\.2026\.(\d+)\.(\d+))",
    re.IGNORECASE | re.MULTILINE,
)
ARTICLE_NO_RE = re.compile(
    r"文章编号\s*[：:]\s*1000-7695\s*[（(]2026[）)]\s*(\d+)\s*[-－]\s*(\d{4})\s*[-－]\s*(\d{1,2})"
)
ISSUE_RE = re.compile(r"2026年(\d{2})期")
ABSTRACT_CN_RE = re.compile(r"^摘\s*要\s*[：:]")


@dataclass
class Article:
    issue: int
    ordinal: int
    doi: str
    title: str
    authors: str
    journal_start: int
    page_count: int
    pdf_start: int
    pdf_end: int
    source_pdf: Path
    output_md: Path | None = None

    @property
    def journal_end(self) -> int:
        return self.journal_start + self.page_count - 1


def run_text(*args: str) -> str:
    result = subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return result.stdout.decode("utf-8", errors="replace")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def pdf_pages(path: Path) -> int:
    info = run_text("pdfinfo", str(path))
    match = re.search(r"^Pages:\s*(\d+)\s*$", info, re.MULTILINE)
    if not match:
        raise RuntimeError(f"无法读取 PDF 页数：{path}")
    return int(match.group(1))


def split_and_check_pages(text: str, path: Path) -> list[str]:
    pages = text.split("\f")
    while pages and not pages[-1].strip():
        pages.pop()
    expected = pdf_pages(path)
    # Poppler may omit blank back-cover pages from stdout; restore only trailing blanks.
    if 0 < expected - len(pages) <= 4:
        pages.extend([""] * (expected - len(pages)))
    if len(pages) != expected:
        raise RuntimeError(f"分页数不一致：{path.name}，提取 {len(pages)} 页，PDF 标称 {expected} 页")
    return pages


def extract_pages(path: Path) -> tuple[list[str], list[str]]:
    raw_text = run_text("pdftotext", "-raw", "-enc", "UTF-8", str(path), "-")
    metadata_pages = split_and_check_pages(raw_text, path)
    # The text layer in issue 3 contains malformed PDF operators. MuPDF recovers the
    # missing lower half of article title pages, including abstracts and keywords.
    if "2026年03期" in path.name:
        body_text = run_text("mutool", "draw", "-F", "txt", "-o", "-", str(path))
        body_pages = split_and_check_pages(body_text, path)
    else:
        body_pages = metadata_pages
    return body_pages, metadata_pages


def compact(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def smart_join(lines: list[str]) -> str:
    result = ""
    for raw in lines:
        part = compact(raw)
        if not part:
            continue
        if result and result[-1].isascii() and result[-1].isalnum() and part[0].isascii() and part[0].isalnum():
            result += " "
        result += part
    return result


def metadata_from_first_page(page: str, pdf_name: str, physical_page: int) -> tuple[str, str, str, int, int, int]:
    lines = [line.rstrip() for line in page.replace("\u00a0", " ").splitlines()]
    doi_index = next((i for i, line in enumerate(lines) if DOI_RE.search(line)), None)
    if doi_index is None:
        raise RuntimeError(f"{pdf_name} 第 {physical_page} 页未找到 DOI")
    doi_match = DOI_RE.search(lines[doi_index])
    assert doi_match
    doi = doi_match.group(1)
    issue = int(doi_match.group(2))
    ordinal = int(doi_match.group(3))

    abstract_index = next(
        (i for i in range(doi_index + 1, len(lines)) if ABSTRACT_CN_RE.match(lines[i].strip())),
        None,
    )
    if abstract_index is None:
        raise RuntimeError(f"{pdf_name} 第 {physical_page} 页未找到中文摘要")
    affiliation_index = next(
        (
            i
            for i in range(doi_index + 1, abstract_index)
            if lines[i].strip().startswith(("（", "("))
        ),
        None,
    )
    if affiliation_index is not None:
        author_end = affiliation_index - 1
        while author_end > doi_index and not lines[author_end].strip():
            author_end -= 1
        author_index = author_end
        while author_index - 1 > doi_index:
            previous = lines[author_index - 1].strip()
            current = lines[author_index].strip()
            if not previous:
                break
            if current.startswith(("，", ",")) or re.search(r"[，,]\s*$|\d\s*[，,]?\s*$", previous):
                author_index -= 1
                continue
            break
    else:
        author_end = abstract_index - 1
        while author_end > doi_index and not lines[author_end].strip():
            author_end -= 1
        author_index = author_end
    title_lines = [line for line in lines[doi_index + 1 : author_index] if line.strip()]
    title = smart_join(title_lines)
    authors = smart_join(lines[author_index : author_end + 1])

    article_match = ARTICLE_NO_RE.search(page)
    journal_start = 0
    page_count = 0
    if article_match:
        article_issue = int(article_match.group(1))
        journal_start = int(article_match.group(2))
        page_count = int(article_match.group(3))
        if article_issue != issue:
            raise RuntimeError(f"{pdf_name} 第 {physical_page} 页 DOI 期号与文章编号不一致")
    if not title or not authors:
        raise RuntimeError(f"{pdf_name} 第 {physical_page} 页题名或作者提取为空")
    return doi, title, authors, issue, ordinal, journal_start, page_count


def discover_articles(path: Path, pages: list[str]) -> list[Article]:
    articles: list[Article] = []
    for physical_index, page in enumerate(pages, start=1):
        doi_match = DOI_RE.search(page)
        if not doi_match or doi_match.start() > 500 or not any(
            ABSTRACT_CN_RE.match(line.strip()) for line in page.splitlines()
        ):
            continue
        doi, title, authors, issue, ordinal, journal_start, page_count = metadata_from_first_page(
            page, path.name, physical_index
        )
        articles.append(
            Article(
                issue=issue,
                ordinal=ordinal,
                doi=doi,
                title=title,
                authors=authors,
                journal_start=journal_start,
                page_count=page_count,
                pdf_start=physical_index,
                pdf_end=physical_index + max(page_count, 1) - 1,
                source_pdf=path,
            )
        )
    if not articles:
        raise RuntimeError(f"未发现论文首页：{path}")
    articles.sort(key=lambda item: item.pdf_start)
    offsets = {
        article.pdf_start - article.journal_start
        for article in articles
        if article.journal_start > 0
    }
    if len(offsets) > 1:
        raise RuntimeError(f"{path.name} 原刊页码与 PDF 物理页偏移不一致：{sorted(offsets)}")
    page_offset = next(iter(offsets), articles[0].pdf_start - 1)
    last_nonempty = max(i for i, page in enumerate(pages, start=1) if page.strip())
    for index, article in enumerate(articles):
        inferred_start = article.pdf_start - page_offset
        if article.journal_start and article.journal_start != inferred_start:
            raise RuntimeError(f"{path.name} {article.doi} 原刊页码偏移异常")
        article.journal_start = inferred_start
        if index + 1 < len(articles):
            next_article = articles[index + 1]
            inferred_end = next_article.pdf_start - 1
            inferred_count = inferred_end - article.pdf_start + 1
            if article.page_count and article.page_count != inferred_count:
                raise RuntimeError(
                    f"{path.name} {article.doi} 文章编号篇幅 {article.page_count} 与物理分页 {inferred_count} 不一致"
                )
            article.page_count = inferred_count
            article.pdf_end = inferred_end
        else:
            inferred_count = article.page_count or (last_nonempty - article.pdf_start + 1)
            article.page_count = inferred_count
            article.pdf_end = article.pdf_start + inferred_count - 1
        if article.pdf_end > len(pages):
            raise RuntimeError(f"{path.name} {article.doi} 页码超出 PDF 范围")
    return articles


def remove_running_header(page_text: str, is_first_page: bool) -> list[str]:
    lines = [line.rstrip() for line in page_text.replace("\u00a0", " ").splitlines()]
    cleaned: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped == "科技管理研究":
            continue
        if "Science and Technology Management Research" in stripped and "2026" in stripped:
            continue
        if re.match(r"^2026\s*年第?\s*\d+\s*期", stripped) and "No." in stripped:
            continue
        cleaned.append(line)
    if not is_first_page:
        nonempty = [i for i, line in enumerate(cleaned) if line.strip()]

        def is_running_header(text: str) -> bool:
            text = text.strip()
            if re.match(r"^参\s*考\s*文\s*献", text) or text.startswith(("注释", "摘要", "关键词")):
                return False
            return bool(
                re.match(r"^\d+\s*[\u4e00-\u9fff· ]{1,16}(?:等)?[：:]", text)
                or re.match(r"^[\u4e00-\u9fff· ]{1,16}(?:等)[：:]", text)
            )

        drop: set[int] = set()
        if nonempty:
            first = nonempty[0]
            if is_running_header(cleaned[first]):
                drop.add(first)
            elif re.fullmatch(r"\d{1,3}", cleaned[first].strip()) and len(nonempty) > 1:
                second = nonempty[1]
                if is_running_header(cleaned[second]):
                    drop.update({first, second})
        cleaned = [line for i, line in enumerate(cleaned) if i not in drop]
    while cleaned and not cleaned[0].strip():
        cleaned.pop(0)
    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    return cleaned


def strip_english_duplicate(lines: list[str]) -> list[str]:
    article_no = next((i for i, line in enumerate(lines) if "文章编号" in line), None)
    abstract_en = next((i for i, line in enumerate(lines) if line.strip().startswith("Abstract:")), None)
    key_en = next((i for i, line in enumerate(lines) if re.match(r"^Key\s+words\s*:", line.strip(), re.I)), None)
    if article_no is None or abstract_en is None or key_en is None or not (article_no < abstract_en <= key_en):
        return lines
    end = None
    end_patterns = (
        re.compile(r"^(收稿日期|基金项目|作者简介|通信作者|引言\b)"),
        re.compile(r"^[01](?:\.\d+)*\s+\S+"),
    )
    for index in range(key_en + 1, len(lines)):
        text = lines[index].strip()
        if any(pattern.search(text) for pattern in end_patterns):
            end = index
            break
    if end is None:
        return lines
    return lines[: article_no + 1] + ["", "<!-- 已删除与中文内容重复的英文题名、摘要和关键词；完整内容见原刊 PDF。 -->", ""] + lines[end:]


def markdownize_line(line: str) -> str:
    text = line.rstrip()
    stripped = text.strip()
    if not stripped:
        return ""
    if re.match(r"^参\s*考\s*文\s*献\s*[：:]?$", stripped):
        return "## 参考文献"
    if re.match(r"^\d+\.\d+\.\d+\s+\S+", stripped):
        return f"#### {stripped}"
    if re.match(r"^\d+\.\d+\s+\S+", stripped):
        return f"### {stripped}"
    section = re.match(r"^(\d+)\s+(.+)$", stripped)
    if section:
        number = int(section.group(1))
        heading = section.group(2)
        heading_words = "引言|理论|研究|实证|结果|结论|建议|分析|方法|模型|机制|设计|数据|变量|文献|假设|检验|讨论|框架|背景|测度|概述|路径|启示|对策"
        if len(stripped) <= 50 and not re.match(r"^[个年月日%％]", heading) and (
            number <= 5 or re.search(heading_words, heading)
        ):
            return f"## {stripped}"
    return stripped


def safe_filename(article: Article) -> str:
    first_author = re.split(r"[，,、]", article.authors)[0]
    first_author = re.sub(r"[\s\d*＊]+", "", first_author)
    title = re.sub(r"[\\/:*?\"<>|\[\]]", "-", article.title)
    title = re.sub(r"\s+", "", title)
    stem = f"第{article.issue:02d}期-{article.journal_start:03d}-{first_author}-{title}"
    while len(stem.encode("utf-8")) > 220 and title:
        title = title[:-1]
        stem = f"第{article.issue:02d}期-{article.journal_start:03d}-{first_author}-{title}"
    return stem + ".md"


def write_article(article: Article, pages: list[str]) -> None:
    issue_dir = OUT_DIR / f"第{article.issue:02d}期"
    issue_dir.mkdir(parents=True, exist_ok=True)
    output = issue_dir / safe_filename(article)
    article.output_md = output

    page_blocks: list[list[str]] = []
    for physical_page in range(article.pdf_start, article.pdf_end + 1):
        lines = remove_running_header(pages[physical_page - 1], physical_page == article.pdf_start)
        page_blocks.append(lines)
    combined: list[str] = []
    for block_index, block in enumerate(page_blocks):
        journal_page = article.journal_start + block_index
        physical_page = article.pdf_start + block_index
        combined.extend(["", f"<!-- 原刊页 {journal_page}；源 PDF 物理页 {physical_page} -->", ""])
        combined.extend(block)
    first_abstract = next((i for i, line in enumerate(combined) if ABSTRACT_CN_RE.match(line.strip())), None)
    if first_abstract is not None:
        body = combined[first_abstract:]
    else:
        body = combined
    markdown_body = "\n".join(markdownize_line(line) for line in body)
    markdown_body = re.sub(r"\n{3,}", "\n\n", markdown_body).strip()
    if "## 参考文献" not in markdown_body:
        markdown_body = re.sub(
            r"(?m)^(［1］|\[1\])",
            r"## 参考文献\n\1",
            markdown_body,
            count=1,
        )

    relative_pdf = Path("..") / ".." / "原刊PDF" / article.source_pdf.name
    content = f"""---
journal: 科技管理研究
year: 2026
volume: 46
issue: {article.issue}
pages: {article.journal_start}-{article.journal_end}
doi: {article.doi}
source_pdf: {relative_pdf.as_posix()}
source_pdf_pages: {article.pdf_start}-{article.pdf_end}
processing: Agent阅读版；保留原文文字层，删除重复页眉页脚，按单篇拆分
---

# {article.title}

- 作者：{article.authors}
- 刊载信息：《科技管理研究》2026 年第 {article.issue} 期，第 {article.journal_start}-{article.journal_end} 页
- DOI：{article.doi}
- 原刊 PDF：[{article.source_pdf.name}]({relative_pdf.as_posix()})（物理页 {article.pdf_start}-{article.pdf_end}）

> 本文件用于 Agent 文本分析。摘要、关键词、正文、图表题注、结论和参考文献均来自原刊文字层；英文题录与摘要保留，可在中文写作分析时跳过。复杂表格、公式和图片请按上方页码回看原刊 PDF。

{markdown_body}
"""
    output.write_text(content, encoding="utf-8")


def write_index(all_articles: list[Article], source_rows: list[tuple[int, Path, str, int]]) -> None:
    lines = [
        "# 《科技管理研究》2026 年样本语料索引",
        "",
        f"- 整期样本：{len(source_rows)} 期",
        f"- 单篇论文：{len(all_articles)} 篇",
        "- 用途：分析该刊选题结构、问题意识、标题与摘要写法、理论机制、方法呈现、结论与政策启示表达。",
        "- 阅读原则：优先加载相关单篇 Markdown；需要核对图表、公式或版式时，再打开对应原刊 PDF 页码。",
        "",
    ]
    by_issue: dict[int, list[Article]] = {}
    for article in all_articles:
        by_issue.setdefault(article.issue, []).append(article)
    for issue in sorted(by_issue):
        pdf_row = next(row for row in source_rows if row[0] == issue)
        _, pdf_path, digest, page_total = pdf_row
        lines.extend(
            [
                f"## 第 {issue} 期",
                "",
                f"原刊：[{pdf_path.name}](原刊PDF/{pdf_path.name})（{page_total} 页；SHA-256 `{digest}`）",
                "",
            ]
        )
        for article in sorted(by_issue[issue], key=lambda item: item.journal_start):
            assert article.output_md
            rel_md = article.output_md.relative_to(ROOT).as_posix()
            lines.extend(
                [
                    f"- **{article.journal_start}-{article.journal_end} 页｜{article.title}**",
                    f"  - 作者：{article.authors}",
                    f"  - DOI：{article.doi}",
                    f"  - Agent 阅读版：[{article.output_md.name}]({rel_md})",
                ]
            )
        lines.append("")
    INDEX_FILE.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def write_usage(article_count: int, issues: list[int]) -> None:
    text = f"""# Agent 使用说明

这套语料用于比较《科技管理研究》的文章风格，并据此评估论文《创新药跨部门评价规则差异与协同治理》与期刊主题、栏目和论证习惯的贴合度。当前包含 2026 年第 {"、".join(str(i) for i in issues)} 期，共 {article_count} 篇论文。

## 为什么使用按篇 Markdown

- 每次只加载相关论文，避免把约 260 页的整期 PDF 全部送入上下文。
- 删除每页重复的刊名、作者短题名、页码等页眉页脚。
- 原文中英文题录与摘要均保留；分析中文写作风格时可按章节跳过英文重复内容。
- 保留原刊页码和源 PDF 物理页码，图表、公式或版式可随时回看原件。

## 推荐分析顺序

1. 先读 `00-语料索引.md`，按研究主题选择样本，不要一次加载全部论文。
2. 选取近似主题论文：科技政策、跨部门协同、科技评价、公共科技管理、医药或医保治理。
3. 分别比较标题、摘要、引言、理论机制、研究设计、结果解释、政策启示和结论。
4. 只有在需要判断图表密度、表题格式、公式或版面风格时，打开对应原刊 PDF 页码。

## 可直接交给 Agent 的任务模板

> 请读取 `00-语料索引.md`，先筛选与“跨部门政策协同、科技评价、公共科技管理、创新政策组合、生物医药或医保治理”最接近的论文。只加载筛出的单篇 Markdown，归纳《科技管理研究》在选题定位、标题结构、摘要信息密度、引言问题化、理论机制、方法表达、结果解释、政策启示和结论篇幅方面的稳定风格。随后对照我的论文提出具体适配建议；不要虚构期刊偏好，不要直接改动论文，所有判断注明样本依据。

## 完整性边界

Markdown 来自 PDF 文字层，适合语言、结构和主题分析。复杂表格的行列关系、数学公式、图片和部分脚注版式可能在纯文本中失真；遇到这些内容必须回看链接的原刊 PDF。
"""
    USAGE_FILE.write_text(text, encoding="utf-8")


def write_checks(
    source_rows: list[tuple[int, Path, str, int]],
    all_articles: list[Article],
    duplicate_note: str,
) -> None:
    lines = [
        "# 处理与校验说明",
        "",
        "## 处理规则",
        "",
        "- 原刊 PDF 原样保存，不改写、不压缩。",
        "- 按 DOI 首页识别单篇论文，按文章编号中的起始页和篇幅校验分页范围。",
        "- Markdown 保留中英文题录、摘要、关键词、正文、图表题注、结论和参考文献。",
        "- 仅删除重复页眉页脚，不删减原文的实质内容。",
        "- 每篇 Markdown 记录原刊页码、源 PDF 物理页码和 DOI，以便回溯。",
        "",
        "## 来源文件",
        "",
    ]
    for issue, path, digest, page_total in source_rows:
        count = sum(1 for article in all_articles if article.issue == issue)
        lines.append(
            f"- 第 {issue} 期：`{path.name}`；{page_total} 页；{count} 篇；SHA-256 `{digest}`"
        )
    doi_to_articles: dict[str, list[Article]] = {}
    for article in all_articles:
        doi_to_articles.setdefault(article.doi, []).append(article)
    repeated_dois = {doi: items for doi, items in doi_to_articles.items() if len(items) > 1}
    lines.extend(
        [
            "",
            "## 去重",
            "",
            f"- {duplicate_note}",
            "",
            "## 自动校验结果",
            "",
            f"- 共生成 {len(all_articles)} 篇 Markdown。",
            "- 每篇均识别到 DOI、题名、作者、原刊起止页和源 PDF 物理页范围；文章编号可提取时用于交叉校验。",
            "- 同一期内文章物理页范围连续且未超出源 PDF。",
            "- 复杂表格、公式和图片未转换为结构化对象，需按页码回看原刊 PDF。",
        ]
    )
    if repeated_dois:
        lines.extend(["", "## 原刊异常记录", ""])
        for doi, items in repeated_dois.items():
            descriptions = "；".join(
                f"第 {item.issue} 期 {item.journal_start} 页《{item.title}》" for item in items
            )
            lines.append(
                f"- 原刊重复印载 DOI `{doi}`：{descriptions}。Markdown 按原件逐字保留，未擅自更正。"
            )
    lines.append(
        "- 第 3 期 PDF 的论文首页含损坏的绘制指令，常规渲染会出现页面下半部空白；"
        "本语料使用 MuPDF 恢复其完整文字层，题名、摘要、关键词和正文均已纳入 Markdown。"
    )
    CHECK_FILE.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def validate_outputs(all_articles: list[Article]) -> None:
    required_patterns = (
        re.compile(r"^摘\s*要\s*[：:]", re.MULTILINE),
        re.compile(r"关\s*键\s*词\s*[：:]"),
        re.compile(r"^## \d+\s+", re.MULTILINE),
        re.compile(r"^## 参考文献", re.MULTILINE),
    )
    failures: list[str] = []
    for article in all_articles:
        if not article.output_md or not article.output_md.is_file():
            failures.append(f"缺少输出：{article.title}")
            continue
        text = article.output_md.read_text(encoding="utf-8")
        if article.title not in text or article.doi not in text:
            failures.append(f"题录不完整：{article.output_md}")
        if not all(pattern.search(text) for pattern in required_patterns):
            failures.append(f"正文结构不完整：{article.output_md}")
        if not article.source_pdf.is_file():
            failures.append(f"源 PDF 不存在：{article.source_pdf}")
    if failures:
        raise RuntimeError("\n".join(failures))


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pdfs = sorted(PDF_DIR.glob("*.pdf"))
    if not pdfs:
        raise SystemExit(f"未找到 PDF：{PDF_DIR}")

    seen_hashes: dict[str, Path] = {}
    unique_pdfs: list[tuple[int, Path, str]] = []
    duplicates: list[tuple[Path, Path]] = []
    for path in pdfs:
        digest = sha256(path)
        if digest in seen_hashes:
            duplicates.append((path, seen_hashes[digest]))
            continue
        seen_hashes[digest] = path
        issue_match = ISSUE_RE.search(path.name)
        if not issue_match:
            raise RuntimeError(f"文件名未包含期号：{path.name}")
        unique_pdfs.append((int(issue_match.group(1)), path, digest))
    unique_pdfs.sort(key=lambda row: row[0])

    all_articles: list[Article] = []
    source_rows: list[tuple[int, Path, str, int]] = []
    for issue_from_name, path, digest in unique_pdfs:
        pages, metadata_pages = extract_pages(path)
        articles = discover_articles(path, metadata_pages)
        if any(article.issue != issue_from_name for article in articles):
            raise RuntimeError(f"文件名期号与正文 DOI 期号不一致：{path.name}")
        for article in articles:
            write_article(article, pages)
        all_articles.extend(articles)
        source_rows.append((issue_from_name, path, digest, len(pages)))
        print(f"第 {issue_from_name:02d} 期：{len(articles)} 篇，{len(pages)} 页")

    duplicate_note = "原始下载目录中的两个第 2 期文件 SHA-256 完全相同，语料库仅保留标准文件名版本。"
    if duplicates:
        duplicate_note = "；".join(f"`{a.name}` 与 `{b.name}` 完全相同，未重复处理" for a, b in duplicates)
    write_index(all_articles, source_rows)
    write_usage(len(all_articles), [row[0] for row in source_rows])
    write_checks(source_rows, all_articles, duplicate_note)
    validate_outputs(all_articles)
    print(f"合计：{len(source_rows)} 期，{len(all_articles)} 篇")
    print(f"校验：{len(all_articles)} 篇均含摘要、关键词、正文分节和参考文献，并可回溯至源 PDF")


if __name__ == "__main__":
    main()
