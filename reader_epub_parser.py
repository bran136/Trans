"""EPUB archive validation, spine, chapter boundaries and display layout. No book or session state."""

import html
import posixpath
import re
import zipfile
from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

import reader_epub
from reader_text import (
    MAX_BOOK_UPLOAD_BYTES, clean_display_text, decode_text_bytes, detect_chapter_title_from_lines,
    is_noisy_title, normalize_book_text, normalize_title_text,
)


MAX_EPUB_UNCOMPRESSED_BYTES = 80 * 1024 * 1024
MAX_EPUB_ENTRY_BYTES = 12 * 1024 * 1024
MAX_EPUB_XML_BYTES = 4 * 1024 * 1024
MAX_EPUB_ENTRIES = 10_000


class XHTMLTextExtractor(HTMLParser):
    BLOCK_TAGS = {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "figcaption",
        "figure",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }

    SKIP_TAGS = {"head", "script", "style", "title", "svg", "math", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
            return
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            self.parts.append("\n\n")

    def handle_data(self, data):
        if self.skip_depth:
            return
        text = data.strip()
        if text:
            self.parts.append(text)

    def text(self):
        raw = "".join(self.parts)
        raw = html.unescape(raw)
        raw = re.sub(r"[ \t\f\v]+", " ", raw)
        raw = re.sub(r" *\n+ *", "\n\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


class XHTMLContentExtractor(HTMLParser):
    BLOCK_TAGS = XHTMLTextExtractor.BLOCK_TAGS
    SKIP_TAGS = XHTMLTextExtractor.SKIP_TAGS

    def __init__(self, base_href):
        super().__init__(convert_charrefs=True)
        self.base_href = base_href
        self.blocks = []
        self.parts = []
        self.skip_depth = 0
        self.seen_images = set()

    def flush_text(self):
        raw = "".join(self.parts)
        self.parts = []
        text = html.unescape(raw)
        text = re.sub(r"[ \t\f\v]+", " ", text)
        text = re.sub(r" *\n+ *", "\n\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if text:
            self.blocks.append({"type": "text", "text": text})

    def remember_anchor(self, attrs):
        attr_map = {key.lower(): value for key, value in attrs if value}
        anchor = attr_map.get("id") or attr_map.get("name")
        if anchor:
            self.flush_text()
            self.blocks.append({"type": "anchor", "id": unquote(anchor)})

    def image_href(self, attrs):
        attr_map = {key.lower(): value for key, value in attrs if value}
        href = attr_map.get("src") or attr_map.get("href") or attr_map.get("xlink:href")
        if not href or href.startswith("data:"):
            return ""
        path = href.split("#", 1)[0].split("?", 1)[0]
        if Path(path).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            return ""
        try:
            return zip_path_join(posixpath.dirname(self.base_href), href)
        except ValueError:
            return ""

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        self.remember_anchor(attrs)
        if tag in self.BLOCK_TAGS:
            self.flush_text()
        if tag in {"img", "image"}:
            href = self.image_href(attrs)
            if href and href not in self.seen_images:
                self.flush_text()
                self.seen_images.add(href)
                self.blocks.append({"type": "image", "href": href})

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP_TAGS and self.skip_depth:
            self.skip_depth -= 1
            return
        if not self.skip_depth and tag in self.BLOCK_TAGS:
            self.flush_text()

    def handle_data(self, data):
        if self.skip_depth:
            return
        text = data.strip()
        if text:
            self.parts.append(text)

    def content_blocks(self):
        self.flush_text()
        return self.blocks


def zip_path_join(base, href):
    target = posixpath.normpath(posixpath.join(base, unquote(href)))
    if target.startswith("../") or target == ".." or target.startswith("/"):
        raise ValueError("EPUB 文件路径不安全")
    return target


def read_zip_text(zf, name, max_bytes=MAX_EPUB_ENTRY_BYTES):
    try:
        info = zf.getinfo(name)
        if info.file_size > max_bytes:
            raise ValueError(f"EPUB 内文件过大：{name}")
        raw = zf.read(name)
    except KeyError as exc:
        raise ValueError(f"EPUB 缺少文件：{name}") from exc
    return decode_text_bytes(raw)


def parse_epub_xml(markup, label="XML"):
    raw = str(markup or "")
    if len(raw.encode("utf-8", errors="ignore")) > MAX_EPUB_XML_BYTES:
        raise ValueError(f"EPUB {label} 过大")
    if re.search(r"<!\s*ENTITY\b", raw, re.IGNORECASE):
        raise ValueError(f"EPUB {label} 包含不安全的实体声明")
    # EPUB 2 NCX commonly contains a harmless external DOCTYPE. ElementTree
    # does not need that DTD, so remove the declaration without resolving it.
    # Internal subsets remain rejected because they can declare entities.
    if re.search(r"<!\s*DOCTYPE\b[^>]*\[", raw, re.IGNORECASE | re.DOTALL):
        raise ValueError(f"EPUB {label} 包含不安全的内部 DTD")
    raw = re.sub(r"<!\s*DOCTYPE\b[^>]*>", "", raw, count=1, flags=re.IGNORECASE | re.DOTALL)
    if re.search(r"<!\s*DOCTYPE\b", raw, re.IGNORECASE):
        raise ValueError(f"EPUB {label} 的 DOCTYPE 格式无效")
    try:
        return ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise ValueError(f"EPUB {label} 格式无效") from exc


def locate_epub_container(zf):
    names = zf.namelist()
    if "META-INF/container.xml" in names:
        return "META-INF/container.xml", ""
    candidates = [
        name for name in names
        if name.lower().endswith("/meta-inf/container.xml") and not name.startswith("/")
    ]
    if not candidates:
        raise ValueError("EPUB 缺少文件：META-INF/container.xml")
    candidates.sort(key=lambda item: (item.count("/"), len(item)))
    container_path = candidates[0]
    root_prefix = container_path[: -len("META-INF/container.xml")]
    return container_path, root_prefix


def unwrap_nested_epub_zip(path):
    try:
        with zipfile.ZipFile(path) as outer:
            names = outer.namelist()
            try:
                locate_epub_container(outer)
                return False
            except ValueError:
                pass
            epub_names = [
                name for name in names
                if name.lower().endswith(".epub") and not name.endswith("/")
            ]
            if len(epub_names) != 1:
                return False
            info = outer.getinfo(epub_names[0])
            if info.file_size > MAX_BOOK_UPLOAD_BYTES:
                raise ValueError("书籍文件过大，最大 50MB")
            raw = outer.read(epub_names[0])
    except zipfile.BadZipFile:
        return False

    with zipfile.ZipFile(BytesIO(raw)) as inner:
        try:
            locate_epub_container(inner)
        except ValueError:
            return False
    path.write_bytes(raw)
    return True


def xml_find_text(root, names):
    for name in names:
        node = root.find(f".//{{*}}{name}")
        if node is not None and node.text:
            return clean_display_text(node.text, 160)
    return ""


def extract_html_text(markup):
    parser = XHTMLTextExtractor()
    parser.feed(markup)
    parser.close()
    return normalize_book_text(parser.text())


def extract_image_hrefs(markup, base_href):
    images = []
    for href in re.findall(r"""(?:src|href|xlink:href)\s*=\s*["']([^"']+)["']""", markup, re.IGNORECASE):
        clean_href = href.strip()
        if not clean_href or clean_href.startswith("data:"):
            continue
        path = clean_href.split("#", 1)[0].split("?", 1)[0]
        if Path(path).suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
            continue
        try:
            images.append(zip_path_join(posixpath.dirname(base_href), clean_href))
        except ValueError:
            continue
    seen = set()
    unique = []
    for href in images:
        if href not in seen:
            seen.add(href)
            unique.append(href)
    return unique


def extract_html_content_blocks(markup, base_href, available_names=None):
    parser = XHTMLContentExtractor(base_href)
    parser.feed(markup)
    parser.close()
    blocks = parser.content_blocks()
    if available_names is None:
        return blocks
    filtered = []
    for block in blocks:
        if block.get("type") == "image" and block.get("href") not in available_names:
            continue
        filtered.append(block)
    return filtered


def slice_content_blocks(blocks, start_fragment="", end_fragment=""):
    start_fragment = unquote(str(start_fragment or ""))
    end_fragment = unquote(str(end_fragment or ""))
    if not start_fragment and not end_fragment:
        return [block for block in blocks if block.get("type") != "anchor"]
    active = not start_fragment
    found_start = not start_fragment
    sliced = []
    for block in blocks:
        if block.get("type") == "anchor":
            anchor = block.get("id", "")
            if start_fragment and anchor == start_fragment:
                active = True
                found_start = True
                continue
            if active and end_fragment and anchor == end_fragment:
                break
            continue
        if active:
            sliced.append(block)
    if start_fragment and not found_start:
        return [block for block in blocks if block.get("type") != "anchor"]
    return sliced


def epub_href_key(href):
    base = unquote(str(href or "").split("#", 1)[0])
    return posixpath.normpath(base).lower()


def resolve_epub_href(base, href):
    href = str(href or "").strip()
    path_part, _, fragment = href.partition("#")
    source_href = zip_path_join(base, path_part)
    return source_href, unquote(fragment)


def local_xml_name(tag):
    return str(tag).rsplit("}", 1)[-1]


def flatten_text(node):
    return clean_display_text("".join(node.itertext()), 160)


def nav_entries_from_html(zf, manifest):
    entries = []
    nav_items = [
        item for item in manifest.values()
        if "nav" in str(item.get("properties", "")).split()
    ]
    for item in nav_items:
        try:
            root = parse_epub_xml(read_zip_text(zf, item["href"]), "导航文件")
        except Exception:
            continue
        nav_nodes = [
            node for node in root.iter()
            if local_xml_name(node.tag) == "nav" and "toc" in str(node.attrib.get("{http://www.idpf.org/2007/ops}type", node.attrib.get("epub:type", ""))).lower()
        ]
        if not nav_nodes:
            nav_nodes = [node for node in root.iter() if local_xml_name(node.tag) == "nav"]

        def child_nodes(node, name):
            return [child for child in list(node) if local_xml_name(child.tag) == name]

        def walk_list(list_node, level):
            for li in child_nodes(list_node, "li"):
                anchor = next((child for child in list(li) if local_xml_name(child.tag) in {"a", "span"}), None)
                nested_lists = [child for child in list(li) if local_xml_name(child.tag) in {"ol", "ul"}]
                href = anchor.attrib.get("href") if anchor is not None else ""
                title = flatten_text(anchor) if anchor is not None else ""
                if href and title:
                    try:
                        source_href, fragment = resolve_epub_href(posixpath.dirname(item["href"]), href)
                    except ValueError:
                        source_href, fragment = "", ""
                    if source_href:
                        entries.append({
                            "title": normalize_title_text(title, 120),
                            "href": source_href,
                            "fragment": fragment,
                            "level": level,
                        })
                for nested in nested_lists:
                    walk_list(nested, level + 1)

        for nav_node in nav_nodes:
            for list_node in child_nodes(nav_node, "ol") + child_nodes(nav_node, "ul"):
                walk_list(list_node, 1)
            if entries:
                return entries
    return entries


def ncx_entries(zf, manifest):
    ncx_item = next((item for item in manifest.values() if item.get("media_type") == "application/x-dtbncx+xml"), None)
    if not ncx_item:
        return []
    try:
        root = parse_epub_xml(read_zip_text(zf, ncx_item["href"]), "NCX 文件")
    except Exception:
        return []
    entries = []
    base = posixpath.dirname(ncx_item["href"])

    def walk(parent, level):
        for nav_point in parent.findall("./{*}navPoint"):
            content = nav_point.find("./{*}content")
            src = content.attrib.get("src") if content is not None else ""
            label = nav_point.find("./{*}navLabel")
            title = normalize_title_text(flatten_text(label if label is not None else nav_point), 120)
            if src and title:
                try:
                    source_href, fragment = resolve_epub_href(base, src)
                except ValueError:
                    source_href, fragment = "", ""
                if source_href:
                    entries.append({
                        "title": title,
                        "href": source_href,
                        "fragment": fragment,
                        "level": level,
                    })
            walk(nav_point, level + 1)

    nav_map = root.find(".//{*}navMap")
    walk(nav_map if nav_map is not None else root, 1)
    return entries


def nav_titles_by_href(zf, manifest):
    titles = {}
    nav_items = [
        item for item in manifest.values()
        if "nav" in str(item.get("properties", "")).split()
    ]
    for item in nav_items:
        try:
            root = parse_epub_xml(read_zip_text(zf, item["href"]), "导航文件")
        except Exception:
            continue
        for anchor in root.findall(".//{*}a"):
            href = anchor.attrib.get("href")
            title = flatten_text(anchor)
            if href and title:
                titles[epub_href_key(zip_path_join(posixpath.dirname(item["href"]), href))] = title
    return titles


def ncx_titles_by_href(zf, manifest):
    ncx_item = next((item for item in manifest.values() if item.get("media_type") == "application/x-dtbncx+xml"), None)
    if not ncx_item:
        return {}
    try:
        root = parse_epub_xml(read_zip_text(zf, ncx_item["href"]), "NCX 文件")
    except Exception:
        return {}
    titles = {}
    base = posixpath.dirname(ncx_item["href"])
    for nav_point in root.findall(".//{*}navPoint"):
        content = nav_point.find(".//{*}content")
        src = content.attrib.get("src") if content is not None else ""
        label = nav_point.find(".//{*}navLabel")
        title = flatten_text(label if label is not None else nav_point)
        if src and title:
            titles[epub_href_key(zip_path_join(base, src))] = title
    return titles


def epub_document_kind(href, text, image_count):
    basename = posixpath.basename(str(href or "")).lower()
    compact = normalize_title_text(text[:300], 300).lower()
    if "cover" in basename or ("titlepage" in basename and image_count):
        return "cover"
    if "copyright" in basename or "版权" in compact or "isbn" in compact:
        return "copyright"
    if "toc" in basename or compact in {"目录", "contents", "table of contents"}:
        return "toc"
    if not text.strip() and image_count:
        return "image"
    return "chapter"


def analyze_epub_spine_item(zf, href, nav_title, index):
    markup = read_zip_text(zf, href)
    text = extract_html_text(markup)
    images = [image for image in extract_image_hrefs(markup, href) if image in zf.namelist()]
    kind = epub_document_kind(href, text, len(images))
    lines = text.splitlines()
    detected = detect_chapter_title_from_lines(lines, "", href)
    title = ""
    nav_title = normalize_title_text(nav_title, 100)
    if nav_title and not is_noisy_title(nav_title):
        title = nav_title
    if detected and not is_noisy_title(detected):
        if not title or kind in {"chapter", "image"}:
            title = detected
    if not title:
        if kind == "cover":
            title = "封面"
        elif kind == "copyright":
            title = "版权信息"
        elif kind == "toc":
            title = "目录"
        elif kind == "image":
            title = f"插图页 {index + 1}"
        else:
            title = f"第 {index + 1} 章"
    return {
        "title": normalize_title_text(title, 100),
        "kind": kind,
        "char_count": len(text),
        "image_count": len(images),
    }


def epub_cover_item(opf, manifest):
    for item in manifest.values():
        if "cover-image" in str(item.get("properties", "")).split() and item.get("media_type", "").startswith("image/"):
            return item
    for meta in opf.findall(".//{*}metadata/{*}meta"):
        if meta.attrib.get("name", "").lower() == "cover":
            item = manifest.get(meta.attrib.get("content", ""))
            if item and item.get("media_type", "").startswith("image/"):
                return item
    candidates = [
        item for item in manifest.values()
        if item.get("media_type", "").startswith("image/") and "cover" in posixpath.basename(item.get("href", "")).lower()
    ]
    return candidates[0] if candidates else None


def epub_document_chapters(entries, blocks):
    """Resolve navigation targets to distinct readable positions in spine order."""
    content, anchors = [], {}
    for block in blocks:
        if block["type"] == "anchor":
            anchors.setdefault(block["id"], len(content))
        else:
            content.append(block)
    if not content:
        return []
    starts = {}
    for entry in entries:
        fragment = entry.get("fragment", "")
        offset = anchors.get(fragment) if fragment else 0
        if offset is not None and offset < len(content):
            starts.setdefault(offset, entry)
    # Broken links and a TOC starting after the preamble must not lose text.
    if not starts:
        starts[0] = {**entries[0], "fragment": ""}
    positions = sorted(starts)
    if positions[0] > 0:
        starts[0] = {**starts.pop(positions[0]), "fragment": ""}
        positions[0] = 0
    chapters = []
    for start, end in zip(positions, positions[1:] + [len(content)]):
        section = content[start:end]
        text = "\n\n".join(b["text"] for b in section if b["type"] == "text")
        chapters.append({**starts[start], "end_fragment": starts.get(end, {}).get("fragment", ""),
                         "char_count": len(normalize_book_text(text)),
                         "image_count": sum(b["type"] == "image" for b in section)})
    return chapters


def parse_epub_spine(path, fallback_title):
    with zipfile.ZipFile(path) as zf:
        infos = zf.infolist()
        if len(infos) > MAX_EPUB_ENTRIES:
            raise ValueError("EPUB 内文件数量过多")
        total_size = sum(info.file_size for info in infos)
        if total_size > MAX_EPUB_UNCOMPRESSED_BYTES:
            raise ValueError("EPUB 解压后内容过大")
        container_path, root_prefix = locate_epub_container(zf)
        container = parse_epub_xml(read_zip_text(zf, container_path), "container.xml")
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.attrib.get("full-path"):
            raise ValueError("EPUB 目录文件无效")
        opf_path = zip_path_join(root_prefix, rootfile.attrib["full-path"])
        opf_base = posixpath.dirname(opf_path)
        opf = parse_epub_xml(read_zip_text(zf, opf_path), "OPF 文件")
        book_title = xml_find_text(opf, ["title"]) or fallback_title
        author = xml_find_text(opf, ["creator"])
        manifest = {}
        for item in opf.findall(".//{*}manifest/{*}item"):
            item_id = item.attrib.get("id")
            href = item.attrib.get("href")
            if item_id and href:
                manifest[item_id] = {
                    "href": zip_path_join(opf_base, href),
                    "media_type": item.attrib.get("media-type", ""),
                    "properties": item.attrib.get("properties", ""),
                }
        cover = epub_cover_item(opf, manifest)
        nav_entries = nav_entries_from_html(zf, manifest)
        if len(nav_entries) < 2:
            nav_entries = ncx_entries(zf, manifest)
        spine_docs = []
        spine_by_key = {}
        for itemref in opf.findall(".//{*}spine/{*}itemref"):
            item = manifest.get(itemref.attrib.get("idref"))
            if not item:
                continue
            media_type = item["media_type"]
            if media_type not in {"application/xhtml+xml", "text/html"}:
                continue
            analysis = analyze_epub_spine_item(
                zf,
                item["href"],
                "",
                len(spine_docs),
            )
            doc = {"item": item, "analysis": analysis}
            spine_docs.append(doc)
            spine_by_key[epub_href_key(item["href"])] = doc

        chapters = []
        used_sources = set()
        legacy_title = book_title
        if nav_entries:
            for entry in nav_entries:
                doc = spine_by_key.get(epub_href_key(entry["href"]))
                if not doc:
                    continue
                analysis = doc["analysis"]
                if analysis["kind"] in {"cover", "image", "toc"}:
                    continue
                title = normalize_title_text(entry.get("title") or analysis["title"], 120)
                legacy_title = title
                chapters.append({
                    "title": title,
                    "kind": analysis["kind"],
                    "level": max(1, min(int(entry.get("level") or 1), 4)),
                    "href": doc["item"]["href"],
                    "fragment": entry.get("fragment", ""),
                    "end_fragment": "",
                    "media_type": doc["item"].get("media_type", ""),
                    "char_count": analysis["char_count"],
                    "image_count": analysis["image_count"],
                    "cached": False,
                })
                used_sources.add(epub_href_key(doc["item"]["href"]))

        for doc in spine_docs:
            item = doc["item"]
            analysis = doc["analysis"]
            key = epub_href_key(item["href"])
            if key in used_sources or analysis["kind"] in {"cover", "image", "toc"}:
                continue
            chapters.append({
                "title": analysis["title"],
                "kind": analysis["kind"],
                "level": 1,
                "href": item["href"],
                "fragment": "",
                "end_fragment": "",
                "media_type": item.get("media_type", ""),
                "char_count": analysis["char_count"],
                "image_count": analysis["image_count"],
                "cached": False,
            })
        if not chapters:
            raise ValueError("EPUB 中没有识别到可阅读章节")
        # The spine defines reading order. Documents omitted from the TOC still
        # belong in their original position, not after the final TOC entry.
        spine_order = {epub_href_key(doc["item"]["href"]): index for index, doc in enumerate(spine_docs)}
        chapters.sort(key=lambda chapter: spine_order[epub_href_key(chapter["href"])])
        by_document = {}
        for chapter in chapters:
            by_document.setdefault(chapter["href"], []).append(chapter)
        chapters = []
        archive_names = set(zf.namelist())
        for href, entries in by_document.items():
            if len(entries) == 1 and not entries[0]["fragment"]:
                chapters.extend(entries)
                continue
            blocks = extract_html_content_blocks(read_zip_text(zf, href), href, archive_names)
            chapters.extend(epub_document_chapters(entries, blocks))
            del blocks
        return {"title": book_title, "legacy_title": legacy_title, "author": author, "chapters": chapters, "lazy": True, "cover": cover}


def parse_epub_chapter_content(path, href, fragment="", end_fragment=""):
    with zipfile.ZipFile(path) as zf:
        info = zf.getinfo(href)
        if info.file_size > MAX_EPUB_ENTRY_BYTES:
            raise ValueError("EPUB 章节内容过大")
        markup = read_zip_text(zf, href)
        all_blocks = extract_html_content_blocks(markup, href, set(zf.namelist()))
        blocks = slice_content_blocks(all_blocks, fragment, end_fragment)
        text_blocks = [block["text"] for block in blocks if block.get("type") == "text" and block.get("text")]
        images = [block["href"] for block in blocks if block.get("type") == "image" and block.get("href")]
        text = normalize_book_text("\n\n".join(text_blocks))
        # Older tables of contents can point at a trailing page break. Keep
        # that index empty so search and narration can continue to the next one.
        if not text and not images and not fragment and not end_fragment:
            raise ValueError("本章没有识别到可阅读内容")
        return {"text": text, "images": images, "blocks": blocks}


class EpubDisplayExtractor(XHTMLContentExtractor):
    """Replay the same block boundaries, retaining only safe presentation hints."""

    def __init__(self, href, archive):
        super().__init__(href)
        self.archive = archive
        self.rules = {}
        self.stack = []
        self.runs = []
        self.group = 0
        self.css_budget = 512 * 1024
        self.loaded_styles = set()
        self.inline_css = None
        self.remaining_runs = 60000
        self.in_svg = False

    def handle_starttag(self, tag, attrs):
        values = {k: v for k, v in attrs if v}
        if tag == "style":
            self.inline_css = []
        if tag == "link" and "stylesheet" in values.get("rel", "").lower() and self.css_budget:
            try:
                path = zip_path_join(posixpath.dirname(self.base_href), values.get("href", ""))
                if path.endswith(".css") and path in self.archive.NameToInfo and path not in self.loaded_styles:
                    self.loaded_styles.add(path)
                    css = read_zip_text(self.archive, path, self.css_budget)
                    self.css_budget -= self.archive.getinfo(path).file_size
                    self.rules.update(reader_epub.stylesheet(css))
            except ValueError:
                pass
        if tag == "svg" and not self.skip_depth:
            self.in_svg = True
        if tag in {"img", "image"} and (not self.skip_depth or (self.in_svg and self.skip_depth == 1)):
            # The text extractor skips SVG wrappers and repeated illustrations.
            # Keep embedded bitmap references only, never the SVG markup itself.
            path = self.image_href(attrs)
            if path in self.archive.NameToInfo and (self.in_svg or path in self.seen_images):
                if self.runs:
                    self.runs.append({"image": path, "text": ""})
                else:
                    self.blocks.append({"type": "extra_image", "href": path})
        super().handle_starttag(tag, attrs)
        if self.skip_depth:
            return
        if tag in self.BLOCK_TAGS or tag in {"img", "image"}:
            self.group += 1
        if tag in {"br", "hr", "img", "image", "meta", "link", "input", "wbr", "source"}:
            return
        if len(self.stack) >= 80:
            raise ValueError("EPUB 排版层级过深")
        path, _, anchor = values.get("href", "").partition("#")
        target = None
        if anchor and ":" not in path:
            try:
                linked = zip_path_join(posixpath.dirname(self.base_href), path) if path else self.base_href
                target = ("" if linked == self.base_href else linked, unquote(anchor))
            except ValueError:
                pass
        styles = reader_epub.element(tag, values, self.rules)
        scope = self.group if "note" in styles and tag in {"aside", "section", "div", "li", "p"} else None
        self.stack.append((tag, styles, target, unquote(values.get("id") or values.get("name", "")), scope))

    def handle_endtag(self, tag):
        if tag == "svg":
            self.in_svg = False
        if tag == "style" and self.inline_css is not None:
            self.rules.update(reader_epub.stylesheet("".join(self.inline_css)))
            self.inline_css = None
        super().handle_endtag(tag)
        if not self.skip_depth:
            if tag in self.BLOCK_TAGS:
                self.group += 1
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    del self.stack[i:]
                    break

    def handle_data(self, data):
        if self.inline_css is not None and len(data) <= self.css_budget:
            self.inline_css.append(data)
            self.css_budget -= len(data)
        if not self.skip_depth and data.strip():
            self.remaining_runs -= 1
            if self.remaining_runs < 0:
                raise ValueError("EPUB 排版片段过多")
            if not self.runs:
                self.styles = reader_epub.inherited_styles(
                    [frame for frame in self.stack if frame[0] in self.BLOCK_TAGS or frame[0] == "body"])
                self.styles = {style for style in self.styles if not style.startswith("color-")}
                self.anchors = [frame[3] for frame in self.stack if frame[3]]
                self.scope = next((frame[4] for frame in reversed(self.stack) if frame[4] is not None), None)
                self.ordered = any(frame[0] == "ol" for frame in self.stack)
            self.runs.append(reader_epub.text_run(data, self.stack))
        super().handle_data(data)

    def flush_text(self):
        count = len(self.blocks)
        super().flush_text()
        if len(self.blocks) > count:
            self.blocks[-1].update(styles=self.styles, anchors=self.anchors, runs=self.runs, group=self.group,
                                   scope=self.scope, ordered=self.ordered)
            trailing = []
            while self.runs and "image" in self.runs[-1]:
                trailing.append(self.runs.pop()["image"])
            self.blocks.extend({"type": "extra_image", "href": path} for path in reversed(trailing))
        self.runs = []


def epub_picture_pages(zf, book, index):
    # Image-only spine entries have no chapter/sentence index. Keep them adjacent
    # to their text without adding chapters or shifting saved reading positions.
    chapters = book["chapters"]
    href = chapters[index]["href"]
    first = not index or chapters[index - 1]["href"] != href
    last = index == len(chapters) - 1
    if not first and not last:
        return [], []
    container, prefix = locate_epub_container(zf)
    root = parse_epub_xml(read_zip_text(zf, container), "container.xml").find(".//{*}rootfile")
    if root is None:
        return [], []
    opf_path = zip_path_join(prefix, root.attrib["full-path"])
    opf = parse_epub_xml(read_zip_text(zf, opf_path), "OPF")
    paths = {item.get("id"): zip_path_join(posixpath.dirname(opf_path), item.get("href", ""))
             for item in opf.findall(".//{*}manifest/{*}item")
             if item.get("media-type") in {"application/xhtml+xml", "text/html"}}
    spine = [paths[item.get("idref")] for item in opf.findall(".//{*}spine/{*}itemref") if item.get("idref") in paths]
    position = spine.index(href)
    known = {chapter["href"] for chapter in chapters}
    start = position
    while start and spine[start - 1] not in known:
        start -= 1

    def pictures(pages):
        result = []
        budget = 1024 * 1024
        for page in pages[:24]:
            if page not in zf.NameToInfo or zf.getinfo(page).file_size > budget:
                continue
            budget -= zf.getinfo(page).file_size
            markup = read_zip_text(zf, page)
            if extract_html_text(markup):
                continue
            for image in extract_image_hrefs(markup, page):
                if image in zf.NameToInfo:
                    result.append({"type": "image", "href": image})
                    if len(result) >= 32:
                        return result
        return result

    return pictures(spine[start:position]) if first else [], pictures(spine[position + 1:]) if last else []


def parse_epub_layout(zf, book, index, paragraphs):
    chapter = book["chapters"][index]
    parser = EpubDisplayExtractor(chapter["href"], zf)
    parser.feed(read_zip_text(zf, chapter["href"]))
    parser.close()
    blocks = parser.content_blocks()
    # Follow one hop to explicitly marked notes inside the same archive.
    # Never load external resources or recursively traverse other chapters.
    linked = {}
    remaining = 2 * 1024 * 1024

    def linked_notes(path):
        nonlocal remaining
        if path in linked:
            return linked[path]
        if (len(linked) >= 4 or path not in zf.NameToInfo
                or Path(path).suffix.lower() not in {".htm", ".html", ".xhtml"}
                or zf.getinfo(path).file_size > remaining):
            return {}
        linked[path] = {}
        remaining -= zf.getinfo(path).file_size
        try:
            other = EpubDisplayExtractor(path, zf)
            other.feed(read_zip_text(zf, path))
            other.close()
            groups, targets = reader_epub.note_groups(other.content_blocks())
            texts = {key: reader_epub.note_text(parts) for key, parts in groups.items()
                     if "note" in parts[0]["styles"]}
            linked[path] = {name: texts[key] for name, key in targets.items() if key in texts}
        except (ValueError, zipfile.BadZipFile):
            pass
        return linked[path]

    reader_epub.pair_notes(blocks, linked_notes)
    sliced = slice_content_blocks(blocks, chapter.get("fragment"), chapter.get("end_fragment"))
    rows = [row for row in paragraphs if row.get("type") != "image"]
    notes = reader_epub.decorate(rows, sliced)
    displayed = []
    position = 0
    for block in sliced:
        if block["type"] == "text":
            if position >= len(rows):
                raise ValueError("EPUB 正文与排版不匹配")
            displayed.append(rows[position])
            position += 1
        elif block.get("href") in zf.NameToInfo:
            displayed.append({"type": "image", "href": block["href"]})
    if position != len(rows):
        raise ValueError("EPUB 正文与排版不匹配")
    try:
        before, after = epub_picture_pages(zf, book, index)
    except (KeyError, ValueError):
        before, after = [], []
    return {"paragraphs": before + displayed + after, "notes": notes}
