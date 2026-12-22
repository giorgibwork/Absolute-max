"""Leaf HTML/PDF extraction & anti-bot gate detector (DAG leaf — zero imports from omni/research/stealth)."""
from __future__ import annotations

import html.parser
import re
import urllib.parse

from omega_core.errors import swallow as _omega_swallow

MD_MIRROR_HOSTS = ("antigravity.google/docs/", "aistudio.google.com/docs/")
MAX_PAGE_BYTES = 196608
BLOCKED_SIGNATURES = (
    "cf-browser-verification",
    "just a moment...",
    "attention required! | cloudflare",
    "verify you are human",
    "g-recaptcha",
    "hcaptcha",
)


class _SimpleHTML(html.parser.HTMLParser):
    SKIP = frozenset({"script", "style", "noscript", "svg", "nav", "footer", "aside"})

    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self._skip = 0
        self._in_title = False
        self.title = ""
        self.chunks: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP:
            self._skip += 1
        elif t == "title":
            self._in_title = True
        elif t == "a":
            for k, v in attrs:
                if k == "href" and v and not v.startswith(("#", "javascript:", "mailto:")):
                    u = urllib.parse.urljoin(self.base_url, v).split("#")[0]
                    if u.startswith(("http://", "https://")):
                        self.links.append(u)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP and self._skip > 0:
            self._skip -= 1
        elif t == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._skip > 0:
            return
        s = data.strip()
        if not s:
            return
        if self._in_title and not self.title:
            self.title = s[:200]
        else:
            self.chunks.append(s)


def _is_gated(html_txt: str) -> bool:
    if not html_txt or len(html_txt) > 45000:
        return False
    low = html_txt[:3500].lower()
    return any(sig in low for sig in BLOCKED_SIGNATURES)


def extract_clean_text(html_txt: str, url: str = "") -> tuple[str, str, list[str]]:
    """Extract (title, clean_markdown_or_text, links) using best installed parser."""
    if not html_txt:
        return "", "", []
    # Always extract links + title cleanly via lightweight stdlib parser
    p = _SimpleHTML(url)
    try:
        p.feed(html_txt)
    except Exception as _exc:
        _omega_swallow("omni", _exc)
    title = p.title
    links = list(dict.fromkeys(p.links))[:40]

    # 1. Trafilatura (highest quality article -> Markdown) + Scrapling code-block rescue
    try:
        import trafilatura  # type: ignore

        md = trafilatura.extract(html_txt, url=url or None, output_format="markdown", include_links=False)
        if md and len(md.strip()) > 80:
            md_clean = md.strip()
            if "```" not in md_clean and "<pre" in html_txt.lower():
                try:
                    from scrapling.parser import Selector  # type: ignore

                    sel = Selector(html_txt)
                    codes = [c.strip() for c in sel.css("pre code::text, pre::text").getall() if len(c.strip()) >= 20]
                    if codes:
                        md_clean += "\n\n## Code Snippets\n```\n" + "\n---\n".join(codes[:4])[:2500] + "\n```"
                except ImportError:
                    pass
                except Exception as _exc:
                    _omega_swallow("omni", _exc)
            return title, md_clean, links
    except ImportError:
        pass
    except Exception as _exc:
        _omega_swallow("omni", _exc)

    # 2. Scrapling 0.5.2 Selector (adaptive CSS/DOM extraction for articles, tables, code & CN sites)
    try:
        from scrapling.parser import Selector  # type: ignore

        sel = Selector(html_txt)
        if not title:
            stitle = (sel.css("title::text, h1::text").get() or "").strip()
            if stitle:
                title = stitle[:200]
        parts = [
            t.strip()
            for t in sel.css("article h1::text, article h2::text, article h3::text, article p::text, article pre::text, main p::text, main pre::text, main table td::text, p::text").getall()
            if t and t.strip()
        ]
        body_txt = re.sub(r"\s+", " ", " ".join(parts)).strip()
        if len(body_txt) > 100:
            return title, body_txt, links
    except ImportError:
        pass
    except Exception as _exc:
        _omega_swallow("omni", _exc)

    # 3. BeautifulSoup4 + html2text (clean Crawl4AI-style Markdown, zero C/Rust deps)
    try:
        from bs4 import BeautifulSoup  # type: ignore

        soup = BeautifulSoup(html_txt, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "aside"]):
            tag.decompose()
        if not title and soup.title and soup.title.string:
            title = soup.title.string.strip()[:200]
        main_el = soup.find("article") or soup.find("main") or soup.body or soup
        try:
            import html2text  # type: ignore

            h2t = html2text.HTML2Text()
            h2t.ignore_links = True
            h2t.ignore_images = True
            h2t.body_width = 0
            md = re.sub(r"\n{3,}", "\n\n", h2t.handle(str(main_el))).strip()
            if len(md) > 80:
                return title, md, links
        except ImportError:
            pass
        except Exception as _exc:
            _omega_swallow("omni", _exc)
        txt = "\n".join(ln.strip() for ln in main_el.get_text("\n").splitlines() if ln.strip())
        if len(txt) > 60:
            return title, txt, links
    except ImportError:
        pass
    except Exception as _exc:
        _omega_swallow("omni", _exc)

    return title, re.sub(r"\s+", " ", " ".join(p.chunks)).strip(), links


def extract_publish_date(html_txt: str, url: str = "") -> str:
    """Extract ISO publication/update date (YYYY-MM-DD) using htmldate, with lightweight regex fallback."""
    if not html_txt:
        return ""
    try:
        import htmldate  # type: ignore

        found = htmldate.find_date(
            html_txt,
            url=url or None,
            outputformat="%Y-%m-%d",
            original_date=True,
            extensive_search=False,
        )
        if found:
            return str(found)[:10]
    except ImportError:
        pass
    except Exception as _exc:
        _omega_swallow("html_extract_date", _exc)
    m = re.search(
        r'(?:article:published_time|datePublished|pubdate|og:updated_time)["\']?\s*(?:content=|:)\s*["\']?(20\d{2}-\d{2}-\d{2})',
        html_txt[:16000],
        re.IGNORECASE,
    )
    return m.group(1) if m else ""


def extract_office_bytes(raw: bytes, filename_or_url: str = "") -> tuple[str, str, str]:
    """Extract (title, text, err) from .docx or .xlsx ZIP bytes using python-docx / openpyxl."""
    import io
    import zipfile

    low = (filename_or_url or "").lower()
    if not raw or not raw.startswith(b"PK"):
        return "", "", "not_office_zip"
    # Reject PK-prefixed bytes that aren't a real zip BEFORE constructing ZipFile,
    # so BadZipFile is never raised for corrupt/truncated office-looking bytes.
    if not zipfile.is_zipfile(io.BytesIO(raw)):
        return "", "", "invalid_office_zip"
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            infos = zf.infolist()
            if sum(i.file_size for i in infos) > 30 * 1024 * 1024:
                return "", "", "zip_too_large"
            names = {i.filename for i in infos}
    except Exception as _exc:
        _omega_swallow("html_extract_office_zip", _exc)
        return "", "", "invalid_office_zip"

    if "word/document.xml" in names or low.endswith(".docx"):
        try:
            import docx  # type: ignore

            doc = docx.Document(io.BytesIO(raw))
            parts: list[str] = []
            for para in doc.paragraphs:
                t = (para.text or "").strip()
                if t:
                    parts.append(t)
            for tbl in doc.tables[:12]:
                for row in tbl.rows[:40]:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text and c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
            text = "\n".join(parts).strip()[:40000]
            title = (getattr(doc.core_properties, "title", "") or "").strip() or filename_or_url
            return title, text, "" if text else "docx_empty"
        except Exception as _exc:
            _omega_swallow("html_extract_docx", _exc)
            return "", "", f"docx_parse_failed:{type(_exc).__name__}"

    if "xl/workbook.xml" in names or low.endswith(".xlsx"):
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            parts: list[str] = []
            try:
                for sheet in wb.sheetnames[:8]:
                    ws = wb[sheet]
                    parts.append(f"## Sheet: {sheet}")
                    row_n = 0
                    for row in ws.iter_rows(values_only=True):
                        vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                        if vals:
                            parts.append(" | ".join(vals[:16]))
                            row_n += 1
                            if row_n >= 80:
                                break
            finally:
                wb.close()
            text = "\n".join(parts).strip()[:40000]
            return filename_or_url, text, "" if text else "xlsx_empty"
        except Exception as _exc:
            _omega_swallow("html_extract_xlsx", _exc)
            return "", "", f"xlsx_parse_failed:{type(_exc).__name__}"

    return "", "", "unsupported_zip_binary"


def _extract_response_content(raw: bytes, final_url: str, content_type: str = "") -> tuple[str, str, list[str], str]:
    """Decode HTML, PDF, DOCX, or XLSX bytes cleanly; reject unknown binary noise and anti-bot gates."""
    ct = (content_type or "").lower()
    if raw.startswith(b"%PDF-") or "application/pdf" in ct:
        try:
            import io

            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(io.BytesIO(raw))
            chunks = []
            for page in reader.pages[:12]:
                txt = (page.extract_text() or "").strip()
                if txt:
                    chunks.append(txt)
                if sum(len(c) for c in chunks) >= 12000:
                    break
            text = "\n\n".join(chunks).strip()
            meta_title = ""
            try:
                meta_title = str((reader.metadata or {}).get("/Title") or "").strip()
            except Exception as _exc:
                _omega_swallow("omni", _exc)
            return (meta_title or final_url, text, [], "")
        except Exception as _exc:
            _omega_swallow("omni_pdf_parse", _exc, hot=True)
            return ("", "", [], "pdf_parse_failed")
    if raw.startswith(b"PK") and (
        any(ext in (final_url or "").lower() for ext in (".docx", ".xlsx"))
        or "wordprocessingml" in ct
        or "spreadsheetml" in ct
    ):
        otitle, otext, oerr = extract_office_bytes(raw, final_url)
        if not oerr and otext:
            return (otitle or final_url, otext, [], "")
    if b"\x00" in raw[:1024]:
        return ("", "", [], "binary_skipped")
    html_txt = raw.decode("utf-8", errors="replace")
    if _is_gated(html_txt):
        return ("", "", [], "gated_antibot_skipped")
    title, text, links = extract_clean_text(html_txt, url=final_url)
    return (title or final_url, text, links, "")


def maybe_markdown_mirror_url(url: str) -> str | None:
    """Return raw .md mirror URL for llms.txt-enabled Google docs (5-10x smaller than HTML)."""
    u = (url or "").strip().split("#")[0].split("?")[0].rstrip("/")
    low = u.lower()
    if any(h in low for h in MD_MIRROR_HOSTS) and not low.endswith(".md"):
        return u + ".md"
    return None

