"""DeepSeek server-side search progress and the public subset retained with a reply."""
from urllib.parse import urlsplit


MAX_CITATIONS = 16


def _valid_url(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 2048 or "\\" in value
            or any(c.isspace() or not c.isprintable() for c in value)):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme in ("http", "https") and bool(url.hostname)
                and url.username is None and url.port != 0)
    except ValueError:
        return False


def _valid_title(title):
    return (isinstance(title, str) and 0 < len(title) <= 240
            and all(c.isprintable() for c in title))


def validate_web(web):
    """The same constraints apply to freshly generated and restored citations."""
    if (not isinstance(web, dict) or set(web) != {"status", "citations"}
            or web["status"] not in ("completed", "failed")
            or not isinstance(web["citations"], list) or len(web["citations"]) > MAX_CITATIONS
            or (web["status"] == "failed" and web["citations"])):
        raise ValueError("联网搜索记录无效")
    for item in web["citations"]:
        if (not isinstance(item, dict) or set(item) != {"title", "url"}
                or not _valid_url(item["url"]) or not _valid_title(item["title"])):
            raise ValueError("联网搜索引用无效")


class WebSearch:
    """Accumulate citations across the bounded model requests of one question."""
    def __init__(self):
        self.status = None
        self.citations = {}

    def _record(self, call):
        if call.get("type") != "deepseek_web_search":
            return
        if call.get("status") == "completed":
            self.status = "completed"
        elif call.get("status") == "failed" and not self.status:
            self.status = "failed"

    def progress(self, event):
        # Chat Completions reports progress on the choice, alongside delta.
        call = event.get("call") or {}
        if call.get("type") != "deepseek_web_search":
            return None
        if event.get("type") == "call_started":
            return "正在联网搜索…"
        if event.get("type") == "call_completed":
            self._record(call)
            return "正在整理搜索结果…" if call.get("status") == "completed" else "联网搜索失败，正在继续回答…"
        return None

    def collect(self, delta):
        # Only annotations are cited pages. Search hits may contain unrelated
        # text and private queries. Never persist them or fetch URLs locally.
        for step in delta.get("server_tool_calls") or ():
            for call in step.get("calls") or ():
                self._record(call)
        for annotation in delta.get("annotations") or ():
            if len(self.citations) >= MAX_CITATIONS:
                break
            if annotation.get("type") != "url_citation":
                continue
            citation = annotation.get("url_citation") or {}
            url = citation.get("url")
            if not _valid_url(url) or url in self.citations:
                continue
            title = citation.get("title")
            title = " ".join(title.split())[:240] if isinstance(title, str) and title != url else ""
            if not _valid_title(title):
                title = urlsplit(url).hostname[:240]
            self.citations[url] = {"url": url, "title": title}
            self.status = "completed"

    def summary(self):
        if self.status:
            return {"status": self.status, "citations": list(self.citations.values())}
        return None
