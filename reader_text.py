"""Text normalization, TXT chapter detection and sentence boundaries shared by book formats."""

import posixpath
import re


MAX_BOOK_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_BOOK_TEXT_CHARS = 3_000_000


def clean_display_text(value, max_length=120):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_length]


def normalize_title_text(value, max_length=120):
    text = clean_display_text(value, max_length)
    text = re.sub(r"\s*([·、，,。；;：:])\s*", r"\1", text)
    def fix_cjk_space(match):
        before, after = match.group(1), match.group(2)
        if before in "章节回部篇集卷":
            return f"{before} {after}"
        return before + after
    text = re.sub(r"([\u4e00-\u9fff])\s+([\u4e00-\u9fff])", fix_cjk_space, text)
    return text


def decode_text_bytes(raw):
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def infer_txt_author(text, filename_title=""):
    sources = [str(text or "")[:20_000], str(filename_title or "")]
    pattern = re.compile(r"(?:作者|著者|作\s*者)\s*[:：]\s*([^\r\n|｜]{1,80})", re.IGNORECASE)
    for source in sources:
        match = pattern.search(source)
        if not match:
            continue
        author = re.split(r"\s{2,}|[【\[]", match.group(1), maxsplit=1)[0]
        author = re.sub(r"\.(?:txt|text)$", "", author, flags=re.IGNORECASE)
        author = clean_display_text(author.strip(" \t　·•-_—=《》〈〉【】[]（）()"), 120)
        if author:
            return author
    return ""


def normalize_book_text(text, max_chars=MAX_BOOK_TEXT_CHARS):
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    text = text.strip()
    if max_chars and len(text) > max_chars:
        text = text[:max_chars]
    return text


NOISY_CHAPTER_TITLES = {"", "未知", "cover", "contents", "目录", "table of contents"}
CHAPTER_NUM_CHARS = "一二三四五六七八九十百千万零〇两0123456789０１２３４５６７８９"
CHAPTER_TITLE_PATTERNS = [
    re.compile(r"^(第[一二三四五六七八九十百千万零〇两\d]{1,8}[章节回部篇集卷]\s*[^，。]{0,60})$"),
    re.compile(r"^([上中下前后][卷部篇集]\s*[^，。]{0,60})$"),
    re.compile(r"^((?:序章|楔子|引子|前言|后记|尾声|终章|番外|外传|附录|版权信息)\s*[^，。]{0,60})$"),
    re.compile(r"^([0-9０-９]{1,4}\s*[.．、]\s*[^，。]{1,70})$"),
    re.compile(r"^(Chapter\s+[0-9IVXLCDM]+[\s:：.-]*.{0,70})$", re.IGNORECASE),
]
PLAIN_CHAPTER_TITLE_PATTERNS = [
    re.compile(rf"^第[{CHAPTER_NUM_CHARS}]{{1,18}}[章节回部篇集卷]\s*[^。]{{0,90}}$", re.IGNORECASE),
    re.compile(rf"^第[{CHAPTER_NUM_CHARS}]{{1,18}}卷[^。]{{0,50}}第[{CHAPTER_NUM_CHARS}]{{1,18}}章[^。]{{0,90}}$", re.IGNORECASE),
    re.compile(r"^[上中下前后][卷部篇集]\s*[^。]{0,80}$", re.IGNORECASE),
    re.compile(r"^(?:序章|楔子|引子|前言|后记|尾声|终章|番外|外传|附录|版权信息)\s*[^。]{0,80}$", re.IGNORECASE),
    re.compile(r"^(?:[（(]\s*\d+\s*鲜币\s*[）)]\s*)?[0-9０-９]{1,5}\s*[.．、]\s*[^，。]{1,90}$", re.IGNORECASE),
    re.compile(r"^Chapter\s+[0-9IVXLCDM]+[\s:：.-]*.{0,90}$", re.IGNORECASE),
]


def is_noisy_title(value):
    title = normalize_title_text(value, 120)
    lower = title.strip().lower()
    if lower in NOISY_CHAPTER_TITLES:
        return True
    if re.fullmatch(r"\d{1,5}\.(?:gif|jpe?g|png|webp|bmp|svg)", lower):
        return True
    if re.fullmatch(r"(?:image|img|pic|figure)[-_]?\d{0,5}\.(?:gif|jpe?g|png|webp|bmp|svg)", lower):
        return True
    return False


def is_structural_title(value):
    title = normalize_title_text(value, 100)
    return any(pattern.fullmatch(title) for pattern in CHAPTER_TITLE_PATTERNS)


def normalize_plain_chapter_title(value):
    text = normalize_title_text(value, 120)

    def collapse_number(match):
        number = re.sub(r"\s+", "", match.group(1))
        return f"第{number}{match.group(2)}"

    text = re.sub(
        rf"^第\s*([{CHAPTER_NUM_CHARS}\s]{{1,18}})\s*([章节回部篇集卷])",
        collapse_number,
        text,
    )
    text = re.sub(r"^([上中下前后])\s*([卷部篇集])", r"\1\2", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def could_be_plain_chapter_title(value):
    text = str(value or "").strip()
    if not text or len(text) > 140:
        return False
    lower = text.lower()
    if re.fullmatch(r"\d{1,5}\.(?:gif|jpe?g|png|webp|bmp|svg)", lower):
        return False
    if re.search(r"(?:https?://|www\.|\.com|\.net|\.org|下载|书包网|更多精彩|点击|最新网址)", text, re.IGNORECASE):
        return False
    if re.match(r"^(?:[（(]\s*\d+\s*鲜币\s*[）)]\s*)?[0-9０-９]{1,5}\s*[.．、]\s*\S+", text):
        return True
    if re.match(r"^第\s*[" + CHAPTER_NUM_CHARS + r"\s]{1,22}\s*[章节回部篇集卷]", text):
        return True
    if re.match(r"^[上中下前后]\s*[卷部篇集]", text):
        return True
    if re.match(r"^(?:序章|楔子|引子|前言|后记|尾声|终章|番外|外传|附录|版权信息)", text):
        return True
    if re.match(r"^Chapter\s+[0-9IVXLCDM]+", text, re.IGNORECASE):
        return True
    return False


def is_plain_chapter_title(value):
    if not could_be_plain_chapter_title(value):
        return False
    title = normalize_plain_chapter_title(value)
    if not title or is_noisy_title(title):
        return False
    if len(title) > 120:
        return False
    if re.search(r"(?:https?://|www\.|\.com|\.net|\.org|下载|书包网|更多精彩|点击|最新网址)", title, re.IGNORECASE):
        return False
    # Parenthetical updates such as “（第二更）” are part of a
    # heading, not prose. Keep the display title, relax only enclosed commas.
    matching_title = re.sub(
        r"（[^（）\r\n]*）|\([^()\r\n]*\)",
        lambda match: match.group(0).replace("，", " ").replace(",", " "),
        title,
    )
    if matching_title.count("。") + matching_title.count("，") + matching_title.count(",") >= 2:
        return False
    if re.fullmatch(r"\d{1,5}\.[A-Za-z0-9_ -]{1,12}", title):
        return False
    return any(pattern.fullmatch(matching_title) for pattern in PLAIN_CHAPTER_TITLE_PATTERNS)


def infer_plain_prefix_title(text):
    lines = [normalize_plain_chapter_title(line.strip()) for line in text.splitlines()]
    lines = [line for line in lines if line and not is_noisy_title(line)]
    for line in lines[:24]:
        if re.fullmatch(r"(?:编者前言|前言|序言|序|自序|引言|声明|作者声明|内容简介|作者简介)", line):
            return line
    for line in lines[:4]:
        if re.search(r"(?:https?://|www\.|书包|下载|更多精彩)", line, re.IGNORECASE):
            continue
        if len(line) <= 40 and not re.search(r"[。！？!?]$", line):
            return line
    return "正文前内容"


def compact_epub_heading(title, next_line=""):
    title = normalize_title_text(title, 100)
    next_line = normalize_title_text(next_line, 60)
    if not title:
        return ""
    if re.fullmatch(r"第[一二三四五六七八九十百千万零〇两\d]{1,8}[章节回部篇集卷]", title) and 1 < len(next_line) <= 40:
        return f"{title} {next_line}"
    if re.fullmatch(r"[上中下前后][卷部篇集]", title) and 1 < len(next_line) <= 40:
        return f"{title} {next_line}"
    return title


def detect_chapter_title_from_lines(lines, fallback="", href=""):
    cleaned = [normalize_title_text(line, 100) for line in lines]
    cleaned = [line for line in cleaned if line and not is_noisy_title(line)]
    basename = posixpath.basename(str(href or "")).lower()
    if "cover" in basename and not cleaned:
        return "封面"
    for index, line in enumerate(cleaned[:12]):
        if is_structural_title(line):
            return compact_epub_heading(line, cleaned[index + 1] if index + 1 < len(cleaned) else "")
    if cleaned:
        first = cleaned[0]
        if len(first) <= 45 and not re.search(r"[。！？!?]$", first):
            return compact_epub_heading(first, cleaned[1] if len(cleaned) > 1 else "")
    return normalize_title_text(fallback, 100)


def chapter_title_from_text(text, fallback, href=""):
    title = detect_chapter_title_from_lines(text.splitlines(), fallback, href)
    if is_noisy_title(title):
        return "封面" if "cover" in posixpath.basename(str(href or "")).lower() else normalize_title_text(fallback, 100)
    return title or normalize_title_text(fallback, 100)


def split_plain_chapters(text):
    text = normalize_book_text(text, max_chars=None)
    if not text:
        raise ValueError("没有识别到可阅读文本")
    matches = []
    cursor = 0
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        title = normalize_plain_chapter_title(stripped)
        if stripped and is_plain_chapter_title(title):
            matches.append({"start": cursor, "title": title, "numeric_only": False})
        elif re.fullmatch(r"[0-9０-９]{1,5}[.．][0-9０-９]{1,5}", stripped):
            matches.append({"start": cursor, "title": title, "numeric_only": True})
        cursor += len(line)
    # A number-only dotted line is ambiguous. Its leading number must be
    # bracketed by recognized headings numbered n-1 and n+1; other decimals
    # and unanchored number lists retain their original paragraph placement.
    confirmed = []
    for index, match in enumerate(matches):
        if match["numeric_only"]:
            if index == 0 or index + 1 == len(matches):
                continue
            before, after = matches[index - 1], matches[index + 1]
            if before["numeric_only"] or after["numeric_only"]:
                continue
            previous_number = re.match(r"^([0-9０-９]{1,5})[.．、]", before["title"])
            next_number = re.match(r"^([0-9０-９]{1,5})[.．、]", after["title"])
            number = int(re.split(r"[.．]", match["title"], maxsplit=1)[0])
            if not previous_number or not next_number:
                continue
            if int(previous_number.group(1)) != number - 1 or int(next_number.group(1)) != number + 1:
                continue
        confirmed.append(match)
    matches = confirmed
    chapters = []
    if matches:
        prefix = text[:matches[0]["start"]].strip()
        if len(prefix) > 20:
            chapters.append({"title": infer_plain_prefix_title(prefix), "text": prefix})
        for index, match in enumerate(matches):
            start = match["start"]
            end = matches[index + 1]["start"] if index + 1 < len(matches) else len(text)
            body = text[start:end].strip()
            if body:
                chapters.append({"title": match["title"], "text": body})
    else:
        paragraphs = text.split("\n\n")
        current = []
        current_len = 0
        part = 1
        for paragraph in paragraphs:
            addition = len(paragraph)
            if current and current_len + addition > 12000:
                body = "\n\n".join(current).strip()
                chapters.append({"title": f"第 {part} 部分", "text": body})
                current = []
                current_len = 0
                part += 1
            current.append(paragraph)
            current_len += addition
        if current:
            body = "\n\n".join(current).strip()
            chapters.append({"title": f"第 {part} 部分", "text": body})
    return chapters


def parse_txt_book(path, title):
    text = decode_text_bytes(path.read_bytes())
    chapters = split_plain_chapters(text)
    return {"title": title, "author": infer_txt_author(text, title), "chapters": chapters}


def split_long_sentence(text, max_chars=220):
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []

    def split_by_pattern(value, pattern):
        pieces = []
        current = ""
        for chunk in re.split(pattern, value):
            if not chunk:
                continue
            candidate = f"{current}{chunk}"
            if current and len(candidate) > max_chars:
                pieces.append(current.strip())
                current = chunk
            else:
                current = candidate
        if current.strip():
            pieces.append(current.strip())
        return pieces

    def normalize_oversized(parts, pattern=None):
        normalized = []
        for part in parts:
            if len(part) <= max_chars:
                normalized.append(part)
            elif pattern:
                normalized.extend(normalize_oversized(split_by_pattern(part, pattern)))
            else:
                for start in range(0, len(part), max_chars):
                    piece = part[start:start + max_chars].strip()
                    if piece:
                        normalized.append(piece)
        return normalized

    punctuation_parts = split_by_pattern(text, r"([，,、：:])")
    space_parts = normalize_oversized(punctuation_parts, r"(\s+)")
    return normalize_oversized(space_parts)


def split_sentences(paragraph):
    chunks = re.split(r"(?<=[。！？!?；;])\s*|(?<=[.!?])\s+", paragraph.strip())
    sentences = []
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk:
            continue
        sentences.extend(split_long_sentence(chunk))
    return sentences


def plain_text_display_paragraphs(text):
    lines = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if line:
            lines.append(line)
    return lines


def fallback_display_paragraphs(book, text):
    if book.get("format") == "txt":
        return plain_text_display_paragraphs(text)
    return [paragraph.strip() for paragraph in re.split(r"\n{2,}", str(text or "")) if paragraph.strip()]
