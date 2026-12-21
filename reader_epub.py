"""EPUB layout and conservative note recognition for reading and speech. Never pass book HTML or CSS to the browser."""
from collections import defaultdict, deque
import html
import re

INLINE = {"strong": "bold", "b": "bold", "em": "italic", "i": "italic", "u": "underline",
          "sup": "sup", "sub": "sub", "small": "small", "s": "strike", "del": "strike"}
BLOCK = {"blockquote": "quote", "figcaption": "caption", "li": "item",
         **{f"h{i}": "heading" for i in range(1, 7)}}
MARKER = re.compile(r"[①-⑳㉑-㉟㊱-㊿]")


COLORS = {"red": "ff0000", "green": "008000", "blue": "0000ff", "darkblue": "00008b",
          "purple": "800080", "navy": "000080", "teal": "008080", "maroon": "800000",
          "brown": "a52a2a", "orange": "ffa500", "gray": "808080", "grey": "808080",
          "gold": "ffd700", "crimson": "dc143c", "darkred": "8b0000", "darkgreen": "006400"}


def color_style(value):
    value = value.lower().strip()
    if value in COLORS:
        return "color-" + COLORS[value]
    if re.fullmatch(r"#[a-f0-9]{3}(?:[a-f0-9]{3})?", value):
        digits = value[1:]
        return "color-" + (digits if len(digits) == 6 else "".join(c * 2 for c in digits))
    match = re.fullmatch(r"rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)", value)
    if match and max(map(int, match.groups())) <= 255:
        return "color-" + "".join(f"{int(v):02x}" for v in match.groups())
    return ""


def declarations(source):
    styles = set()
    for pair in source.lower().split(";"):
        key, _, value = pair.partition(":")
        key, value = key.strip(), value.replace("!important", "").strip()
        if key == "color" and (color := color_style(value)):
            styles.add(color)
        elif key == "text-align" and value in ("center", "right", "justify"):
            styles.add(value)
        elif key == "text-indent" and value.startswith("2em"):
            styles.add("indent")
        elif key == "font-weight" and value in ("bold", "bolder", "700", "800", "900"):
            styles.add("bold")
        elif key == "font-style" and value == "italic":
            styles.add("italic")
        elif key == "vertical-align" and value in ("super", "sub"):
            styles.add("sup" if value == "super" else "sub")
        elif key == "font-family" and ("楷体" in value or "kaiti" in value):
            styles.add("quote")
    return styles


def stylesheet(source):
    rules = {}
    clean = re.sub(r"/\*.*?(?:\*/|$)", "", source, flags=re.S)
    for chunk in clean.split("}"):
        selectors, _, body = chunk.partition("{")
        styles = declarations(body)
        if not styles:
            continue
        for selector in selectors.split(","):
            match = re.fullmatch(r"(?:[a-zA-Z0-9]+)?\.([\w-]+)", selector.strip())
            if match:
                rules.setdefault(match[1], set()).update(styles)
    return rules


def element(tag, attrs, rules):
    styles = set()
    for name in attrs.get("class", "").split():
        styles.update(rules.get(name, ()))
    if tag == "font" and (color := color_style(attrs.get("color", ""))):
        styles.add(color)
    inline = declarations(attrs.get("style", ""))
    if any(name.startswith("color-") for name in inline):
        styles = {name for name in styles if not name.startswith("color-")}
    styles.update(inline)
    if tag in INLINE:
        styles.add(INLINE[tag])
    if tag in BLOCK:
        styles.add(BLOCK[tag])
    roles = (attrs.get("epub:type", "") + " " + attrs.get("role", "")).split()
    if set(roles) & {"footnote", "endnote", "doc-footnote", "doc-endnote"}:
        styles.add("note")
    if set(roles) & {"noteref", "doc-noteref"}:
        styles.update(("noteref", "sup"))
    return styles


def note_groups(blocks):
    groups = defaultdict(list)
    targets = {}
    anchors = []
    for block in blocks:
        if block["type"] == "anchor":
            anchors.append(block["id"])
            continue
        if block["type"] == "text":
            key = block["scope"] if block["scope"] is not None else block["group"]
            groups[key].append(block)
            for anchor in anchors + block["anchors"]:
                targets.setdefault(anchor, key)
        anchors.clear()
    return groups, targets


def note_text(parts):
    lines = []
    previous = None
    for part in parts:
        if previous is not None and previous != part["group"]:
            lines.append("\n")
        lines.append(part["text"])
        previous = part["group"]
    return "".join(lines)


NUMBERED = re.compile(r"(?:\[\d{1,4}\]|\(\d{1,4}\)|（\d{1,4}）|［\d{1,4}］|【\d{1,4}】)")


def pair_notes(blocks, linked_notes=None):
    """Only omit confirmed notes. A numbered list alone is ordinary prose."""
    groups, targets = note_groups(blocks)
    pending = defaultdict(deque)
    in_items = False
    texts = {}
    for key, parts in groups.items():
        first = parts[0]
        styles = first["styles"]
        if in_items and "item" not in styles:
            pending.clear()
        in_items = "item" in styles
        marker = MARKER.match(first["text"])
        if marker and ("note" in styles or (in_items and not first["ordered"])):
            queue = pending[marker.group()]
            if queue and len(first["text"]) > 1:
                queue.popleft()["note"] = note_text(parts)
                for part in parts:
                    part["styles"].add("note")
        if "note" in styles:
            continue
        for part in parts:
            for run in part["runs"]:
                label = run["text"]
                circled = MARKER.fullmatch(label)
                numbered = NUMBERED.fullmatch(label)
                if not (circled or numbered or re.fullmatch(r"\d{1,4}|[*†‡]", label)):
                    continue
                if not run["target"]:
                    if not in_items and "sup" in run["styles"] and circled:
                        pending[label].append(run)
                    continue
                if not ("sup" in run["styles"] or circled or numbered):
                    continue
                path, anchor = run["target"]
                if path:
                    if linked_notes and (run["noteref"] or "sup" in run["styles"]):
                        note = linked_notes(path).get(anchor)
                        if note:
                            run["note"] = note
                    continue
                target = targets.get(anchor)
                if target is None or target == key:
                    continue
                destination = groups[target]
                start = destination[0]
                if "heading" in start["styles"]:
                    continue
                if target not in texts:
                    texts[target] = note_text(destination)
                text = texts[target]
                if not text or text == label:
                    continue
                if "note" not in start["styles"]:
                    # Plain numeric superscripts may be exponents. Require a
                    # reciprocal link or explicit note semantics in that case.
                    back = destination[0]["runs"][0].get("target")
                    reciprocal = back and not back[0] and targets.get(back[1]) == key
                    matched = text.startswith(label) and (reciprocal or (
                        not start["ordered"] and (circled or numbered) and "sup" in run["styles"]))
                    if not matched and not run["noteref"]:
                        continue
                    for item in destination:
                        item["styles"].add("note")
                run["note"] = text


def decorate(paragraphs, blocks):
    """Project inline ranges onto existing sentences without changing their text or indices."""
    texts = [b for b in blocks if b["type"] == "text"]
    rows = [p for p in paragraphs if p.get("type") != "image"]
    if len(texts) != len(rows):
        raise ValueError("EPUB 段落数量不匹配")
    for row, block in zip(rows, texts):
        original = "".join(sentence["text"] for sentence in row["sentences"])
        if "".join(original.split()) != "".join(block["text"].split()):
            raise ValueError("EPUB 正文与排版不匹配")
    previous = None
    notes = []
    note_ids = {}
    for row, block in zip(rows, texts):
        row["layout"] = sorted(block["styles"])
        if block["group"] == previous:
            row["continued"] = True
        previous = block["group"]
        if "note" in block["styles"]:
            for sentence in row["sentences"]:
                sentence["tts_text"] = ""
        text = block["text"]
        runs = block["runs"]
        if "".join(r["text"] for r in runs) != text:
            continue
        cursor = index = offset = 0
        for sentence in row["sentences"]:
            start = text.find(sentence["text"], cursor)
            if start < 0:
                break
            cursor = start + len(sentence["text"])
            pieces = []
            while index < len(runs) and offset < cursor:
                run = runs[index]
                end = offset + len(run["text"])
                if run.get("image"):
                    pieces.append({"image": run["image"], "text": "", "styles": []})
                elif end > start:
                    piece = {"text": text[max(offset, start):min(cursor, end)], "styles": sorted(run["styles"])}
                    if "note" in run:
                        note = run["note"]
                        if note not in note_ids:
                            note_ids[note] = len(notes)
                            notes.append(note)
                        piece["note"] = note_ids[note]
                    pieces.append(piece)
                if end > cursor:
                    break
                index += 1
                offset = end
            if "tts_text" not in sentence and any("note" in p for p in pieces):
                sentence["tts_text"] = "".join(p["text"] for p in pieces if "note" not in p)
            if any(p["styles"] or "note" in p or "image" in p for p in pieces):
                sentence["runs"] = pieces
    return notes


def inherited_styles(stack):
    flags = set()
    for _, styles, *_ in reversed(stack):
        for style in styles:
            if not style.startswith("color-") or not any(name.startswith("color-") for name in flags):
                flags.add(style)
    return flags


def text_run(data, stack):
    text = html.unescape(data.strip())
    text = re.sub(r" *\n+ *", "\n\n", re.sub(r"[ \t\f\v]+", " ", text)).strip()
    flags = inherited_styles(stack)
    target = next((frame[2] for frame in reversed(stack) if frame[2]), "")
    inline = flags.intersection(INLINE.values())
    inline.update(name for name in flags if name.startswith("color-"))
    if "sup" in inline or "sub" in inline:
        inline.discard("small")
    return {"text": text, "styles": inline, "target": target, "noteref": "noteref" in flags}
