"""Read bounded public HTTPS pages without sharing provider credentials.

Resolve and validate each destination, then connect to the validated IP while
keeping the original hostname for TLS verification. Redirects repeat the same
checks. A configured loopback proxy may tunnel to the validated public IP;
fake-IP DNS is resolved through a pinned public HTTPS resolver. No cookies,
provider credentials, JavaScript or authenticated browsing.
"""
import codecs
import concurrent.futures
from html.parser import HTMLParser
import http.client
import io
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from urllib.request import getproxies
import zlib

try:
    import brotli as _BROTLI_MOD  # noqa: F401
    _HAS_BROTLI = True
except ImportError:
    _HAS_BROTLI = False

try:
    import zstandard as _ZSTD_MOD  # noqa: F401
    _HAS_ZSTD = True
except ImportError:
    _HAS_ZSTD = False


def _build_accept_encoding() -> str:
    encodings = ['gzip', 'deflate']
    if _HAS_BROTLI:
        encodings.append('br')
    if _HAS_ZSTD:
        encodings.append('zstd')
    return ', '.join(encodings)


ACCEPT_ENCODING = _build_accept_encoding()


KNOWN_HTTPS_HOSTS = frozenset((
    'b23.tv', 'bilibili.com', 'www.bilibili.com', 'm.bilibili.com',
    'github.com', 'www.github.com', 'gist.github.com', 'raw.githubusercontent.com',
    'zhihu.com', 'www.zhihu.com', 'zhuanlan.zhihu.com',
    'mp.weixin.qq.com', 'weixin.qq.com',
    'juejin.cn', 'www.juejin.cn',
    'csdn.net', 'www.csdn.net', 'blog.csdn.net',
    'cnblogs.com', 'www.cnblogs.com',
    'jianshu.com', 'www.jianshu.com',
    'sspai.com', 'www.sspai.com',
    'v2ex.com', 'www.v2ex.com',
    'gitee.com', 'www.gitee.com',
    'tieba.baidu.com', 'baike.baidu.com',
    'news.163.com', 'ithome.com', 'www.ithome.com',
    '36kr.com', 'www.36kr.com',
    'ruanyifeng.com', 'www.ruanyifeng.com',
    'segmentfault.com', 'www.segmentfault.com',
    'oschina.net', 'www.oschina.net',
    'infoq.cn', 'www.infoq.cn',
    'wikipedia.org', 'zh.wikipedia.org', 'en.wikipedia.org',
    'arxiv.org', 'docs.python.org',
))

DEFAULT_USER_AGENT = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36 Fabula/1.0'
)

_CHARSET_ALIASES = {
    'utf8': 'utf-8',
    'unicode-1-1-utf-8': 'utf-8',
    'gb2312': 'gb18030',
    'gbk': 'gb18030',
    'csgb2312': 'gb18030',
    'x-gbk': 'gb18030',
    'latin1': 'iso-8859-1',
    'latin-1': 'iso-8859-1',
}

_META_CHARSET_RE = re.compile(
    br'<meta[^>]+charset\s*=\s*["\']?\s*([A-Za-z0-9._-]+)',
    re.I,
)
_META_CONTENT_CHARSET_RE = re.compile(
    br'<meta[^>]+http-equiv\s*=\s*["\']?content-type["\']?[^>]*content\s*=\s*["\'][^"\']*charset\s*=\s*([A-Za-z0-9._-]+)',
    re.I,
)
_NOISE_ID_CLASS_RE = re.compile(
    r'(?:^|[\s_-])(nav|menu|sidebar|side-bar|aside|footer|header|topbar|navbar|'
    r'breadcrumb|comment|comments|reply-list|recommend|related|share|toolbar|'
    r'copyright-notice|widget|advert|ad-slot|ad-box|banner|popup|modal|cookie|toc)(?:$|[\s_-])',
    re.I,
)
_CONTENT_ID_CLASS_RE = re.compile(
    r'(?:^|[\s_-])(article|articlebody|article-body|article-content|post-content|'
    r'entry-content|markdown-body|rich_media_content|js_content|richtext|post-richtext|'
    r'story|main-content|content-body|doc-content)(?:$|[\s_-])',
    re.I,
)
_JS_SHELL_MARKER_RE = re.compile(
    r'(?:id=["\'](?:app|root|__next|__nuxt)["\']|__INITIAL_STATE__|__NUXT__|'
    r'enable\s+javascript|javascript\s+is\s+(?:required|disabled)|请开启\s*javascript|需要启用\s*javascript)',
    re.I,
)
_JS_ONLY_TEXT_RE = re.compile(
    r'^(?:you\s+need\s+to\s+enable\s+javascript|please\s+enable\s+javascript|'
    r'请(?:开启|启用)\s*javascript|浏览器不支持\s*javascript)[\s\S]{0,120}$',
    re.I,
)
_SENTENCE_PUNCT_RE = re.compile(r'[。！？.!?;；，,]')


def upgrade_known_https(url: str) -> str:
    """Upgrade known HTTPS-supporting public domains from http:// to https://."""
    value = str(url or '').strip().rstrip('.,;:!?)]}）】"\'<>')
    parts = urlsplit(value)
    host = (parts.hostname or '').lower()
    if parts.scheme == 'http' and host in KNOWN_HTTPS_HOSTS:
        return urlunsplit(('https', parts.netloc, parts.path, parts.query, ''))
    return value


def _normalize_charset(name: str | None) -> str:
    cleaned = str(name or '').strip().strip('"\'').lower()
    return _CHARSET_ALIASES.get(cleaned, cleaned)


def _sniff_html_charset(raw: bytes) -> str:
    head = raw[:8192]
    m = _META_CHARSET_RE.search(head) or _META_CONTENT_CHARSET_RE.search(head)
    return _normalize_charset(m.group(1).decode('ascii', errors='ignore')) if m else ''


def decode_text_bytes(raw: bytes, header_charset: str | None = None, *, is_html: bool = True) -> str:
    """Decode HTML or plain text bytes cleanly without ISO-8859-1 mojibake."""
    if not raw:
        return ''
    for bom, enc in (
        (codecs.BOM_UTF8, 'utf-8-sig'),
        (codecs.BOM_UTF16_LE, 'utf-16'),
        (codecs.BOM_UTF16_BE, 'utf-16'),
        (codecs.BOM_UTF32_LE, 'utf-32'),
        (codecs.BOM_UTF32_BE, 'utf-32'),
    ):
        if raw.startswith(bom):
            try:
                return raw.decode(enc)
            except UnicodeError:
                break

    hdr = _normalize_charset(header_charset)
    meta = _sniff_html_charset(raw) if is_html else ''
    has_non_ascii = any(b >= 0x80 for b in raw[:65536])

    candidates: list[str] = []
    if hdr in ('iso-8859-1', 'us-ascii', 'ascii'):
        if meta:
            candidates.append(meta)
        if has_non_ascii:
            candidates.append('utf-8')
    else:
        if hdr:
            candidates.append(hdr)
        if meta and meta not in candidates:
            candidates.append(meta)
        if 'utf-8' not in candidates:
            candidates.append('utf-8')

    for enc in candidates:
        if enc in ('iso-8859-1', 'us-ascii', 'ascii') and has_non_ascii:
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeError):
            pass

    if has_non_ascii:
        try:
            from charset_normalizer import from_bytes
            best = from_bytes(raw[:65536]).best()
            if best is not None and best.encoding:
                detected = _normalize_charset(best.encoding)
                if detected not in ('iso-8859-1', 'ascii', 'cp1252'):
                    try:
                        return raw.decode(detected)
                    except (LookupError, UnicodeError):
                        pass
        except Exception:
            pass
        for fallback in ('gb18030', 'big5'):
            try:
                return raw.decode(fallback)
            except UnicodeError:
                pass

    if hdr:
        try:
            return raw.decode(hdr, errors='replace')
        except LookupError:
            pass
    return raw.decode('utf-8', errors='replace')


def _decompress_zlib(raw: bytes, wbits: int, max_output_bytes: int) -> bytes:
    dec = zlib.decompressobj(wbits)
    out, total = [], 0
    for start in range(0, len(raw), 16384):
        chunk = raw[start:start + 16384]
        while chunk:
            remaining = (max_output_bytes + 1) - total
            piece = dec.decompress(chunk, remaining)
            out.append(piece)
            total += len(piece)
            if total > max_output_bytes:
                raise ValueError('response_too_large')
            chunk = dec.unconsumed_tail
    tail = dec.flush((max_output_bytes + 1) - total)
    total += len(tail)
    if total > max_output_bytes:
        raise ValueError('response_too_large')
    out.append(tail)
    return b''.join(out)


def _decompress_brotli(raw: bytes, max_output_bytes: int) -> bytes:
    try:
        import brotli
    except ImportError:
        raise ValueError('unsupported_content_encoding') from None
    dec = brotli.Decompressor()
    out, total = [], 0
    try:
        for start in range(0, len(raw), 16384):
            chunk = raw[start:start + 16384]
            piece = dec.process(chunk, output_buffer_limit=max_output_bytes + 1 - total)
            if piece:
                out.append(piece)
                total += len(piece)
                if total > max_output_bytes:
                    raise ValueError('response_too_large')
            while not dec.can_accept_more_data():
                extra = dec.process(b'', output_buffer_limit=max_output_bytes + 1 - total)
                if not extra:
                    break
                out.append(extra)
                total += len(extra)
                if total > max_output_bytes:
                    raise ValueError('response_too_large')
        while not dec.is_finished():
            extra = dec.process(b'', output_buffer_limit=max_output_bytes + 1 - total)
            if not extra:
                break
            out.append(extra)
            total += len(extra)
            if total > max_output_bytes:
                raise ValueError('response_too_large')
    except brotli.error:
        raise ValueError('invalid_content_encoding') from None
    return b''.join(out)


def _decompress_zstd(raw: bytes, max_output_bytes: int) -> bytes:
    try:
        import zstandard
    except ImportError:
        raise ValueError('unsupported_content_encoding') from None
    zd = zstandard.ZstdDecompressor()
    out, total = [], 0
    try:
        with zd.stream_reader(io.BytesIO(raw), read_size=16384) as reader:
            while True:
                piece = reader.read(min(16384, max_output_bytes + 1 - total))
                if not piece:
                    break
                out.append(piece)
                total += len(piece)
                if total > max_output_bytes:
                    raise ValueError('response_too_large')
    except zstandard.ZstdError:
        raise ValueError('invalid_content_encoding') from None
    return b''.join(out)


def decompress_body(raw: bytes, encoding_header: str = '', *, max_output_bytes: int = 4 * 1024 * 1024) -> bytes:
    """Decompress HTTP Content-Encoding safely with strict zip-bomb output limits."""
    tokens = [t.strip().lower() for t in (encoding_header or '').split(',') if t.strip()]
    if not tokens:
        if len(raw) > max_output_bytes:
            raise ValueError('response_too_large')
        return raw
    if len(tokens) > 2:
        raise ValueError('unsupported_content_encoding')
    data = raw
    for enc in reversed(tokens):
        if enc in ('identity', ''):
            continue
        if enc in ('gzip', 'x-gzip'):
            try:
                data = _decompress_zlib(data, 16 + zlib.MAX_WBITS, max_output_bytes)
            except zlib.error:
                raise ValueError('invalid_content_encoding') from None
        elif enc == 'deflate':
            try:
                data = _decompress_zlib(data, zlib.MAX_WBITS, max_output_bytes)
            except zlib.error:
                try:
                    data = _decompress_zlib(data, -zlib.MAX_WBITS, max_output_bytes)
                except zlib.error:
                    raise ValueError('invalid_content_encoding') from None
        elif enc == 'br':
            data = _decompress_brotli(data, max_output_bytes)
        elif enc == 'zstd':
            data = _decompress_zstd(data, max_output_bytes)
        else:
            raise ValueError('unsupported_content_encoding')
    if len(data) > max_output_bytes:
        raise ValueError('response_too_large')
    return data


class PageText(HTMLParser):
    SKIP = frozenset(('script', 'style', 'nav', 'footer', 'aside', 'form',
                      'noscript', 'svg', 'template', 'iframe'))
    BLOCK = frozenset(('p', 'div', 'section', 'article', 'main', 'br', 'li', 'tr',
                       'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'pre', 'blockquote'))

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ignored = []
        self.in_title = False
        self.main_depth = 0
        self.title = []
        self.body = []
        self.main = []

    def handle_starttag(self, tag, attrs):
        if tag == 'title':
            self.in_title = True
        if tag in self.SKIP:
            self.ignored.append(tag)
        if self.ignored:
            return
        if tag in ('main', 'article'):
            self.main_depth += 1
        if tag in self.BLOCK:
            self.handle_data('\n')

    def handle_endtag(self, tag):
        if tag == 'title':
            self.in_title = False
        if self.ignored:
            if tag in self.ignored:
                self.ignored = self.ignored[:self.ignored.index(tag)]
            return
        if tag in self.BLOCK:
            self.handle_data('\n')
        if tag in ('main', 'article'):
            self.main_depth = max(0, self.main_depth - 1)

    def handle_data(self, text):
        if self.in_title:
            self.title.append(text)
        elif not self.ignored:
            self.body.append(text)
            if self.main_depth:
                self.main.append(text)

    def result(self):
        main_text = ''.join(self.main).strip()
        body_text = ''.join(self.body).strip()
        if main_text and (
            len(main_text) >= 200
            or (len(main_text) >= 80 and len(body_text) <= len(main_text) * 2.5)
            or len(body_text) <= max(40, len(main_text) * 3)
        ):
            text = main_text
        else:
            text = body_text or main_text
        text = re.sub(r'[^\S\n]+', ' ', text)
        text = re.sub(r'\n\s*\n+', '\n\n', text).strip()
        return ' '.join(''.join(self.title).split())[:200], text


def _clean_inline(text: str) -> str:
    return ' '.join(str(text or '').split()).strip()


def _extract_jsonld_info(doc) -> dict:
    best_body = ''
    best_title = ''
    best_desc = ''
    best_pub = ''

    def walk(node):
        nonlocal best_body, best_title, best_desc, best_pub
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        body = node.get('articleBody') or node.get('text')
        if isinstance(body, str) and len(body.strip()) > len(best_body):
            best_body = body.strip()
        title = node.get('headline') or node.get('name')
        if isinstance(title, str) and len(_clean_inline(title)) > len(best_title):
            best_title = _clean_inline(title)[:200]
        desc = node.get('description')
        if isinstance(desc, str) and len(_clean_inline(desc)) > len(best_desc):
            best_desc = _clean_inline(desc)[:400]
        pub = node.get('datePublished') or node.get('dateModified')
        if isinstance(pub, str) and not best_pub:
            best_pub = _clean_inline(pub)[:60]
        if '@graph' in node:
            walk(node['@graph'])

    for script in doc.xpath('.//script[@type="application/ld+json"]'):
        raw = (script.text or '').strip()
        if not raw or len(raw) > 250000:
            continue
        try:
            walk(json.loads(raw))
        except ValueError:
            continue
    return {
        'articleBody': best_body,
        'title': best_title,
        'description': best_desc,
        'published': best_pub,
    }


def _extract_meta_info(doc) -> dict:
    def first_attr(xpaths):
        for xp in xpaths:
            vals = doc.xpath(xp)
            for v in vals:
                cleaned = _clean_inline(v)
                if cleaned:
                    return cleaned
        return ''

    og_title = first_attr((
        './/meta[@property="og:title"]/@content',
        './/meta[@name="twitter:title"]/@content',
    ))
    raw_title = first_attr(('.//title/text()',))
    h1_title = first_attr(('.//h1/text()', './/h1//text()'))
    title = og_title if len(og_title) >= 4 else (raw_title or og_title or h1_title)
    meta_desc = first_attr((
        './/meta[@property="og:description"]/@content',
        './/meta[@name="description"]/@content',
        './/meta[@name="twitter:description"]/@content',
    ))
    published = first_attr((
        './/meta[@property="article:published_time"]/@content',
        './/meta[@name="publishdate"]/@content',
        './/meta[@name="pubdate"]/@content',
        './/time/@datetime',
    ))
    return {
        'title': title[:200],
        'meta_description': meta_desc[:400],
        'published': published[:60],
    }


def _node_stats(el) -> tuple[int, int, int, int]:
    all_text = _clean_inline(el.text_content() or '')
    chars = len(all_text)
    if not chars:
        return 0, 0, 0, 0
    link_chars = sum(len(_clean_inline(a.text_content() or '')) for a in el.xpath('.//a'))
    para_count = sum(
        1 for p in el.xpath('.//p | .//li | .//pre | .//blockquote')
        if len(_clean_inline(p.text_content() or '')) >= 15
    )
    punct = len(_SENTENCE_PUNCT_RE.findall(all_text))
    return chars, link_chars, para_count, punct


def _contains_known_content(el) -> bool:
    for node in el.iter():
        if not isinstance(node.tag, str):
            continue
        ident = (node.attrib.get('id', '') + ' ' + node.attrib.get('class', '')).strip()
        itemprop = node.attrib.get('itemprop', '')
        if itemprop.lower() == 'articlebody' or (ident and _CONTENT_ID_CLASS_RE.search(ident)):
            if len(_clean_inline(node.text_content() or '')) >= 120:
                return True
    return False


def _prune_boilerplate(root) -> None:
    unconditional = {'script', 'style', 'noscript', 'svg', 'template', 'iframe',
                     'canvas', 'form', 'button', 'input', 'select', 'textarea'}
    chrome = {'header', 'footer', 'nav', 'aside'}
    to_remove = []
    for node in root.iter():
        tag = node.tag.lower() if isinstance(node.tag, str) else ''
        if not tag or tag in ('html', 'body', 'main'):
            continue
        if tag in unconditional:
            to_remove.append(node)
            continue
        ident = (node.attrib.get('id', '') + ' ' + node.attrib.get('class', '')).strip()
        if ident and _CONTENT_ID_CLASS_RE.search(ident):
            continue
        if tag in chrome:
            if not _contains_known_content(node):
                to_remove.append(node)
            continue
        if ident and _NOISE_ID_CLASS_RE.search(ident):
            if _contains_known_content(node):
                continue
            chars, _, _, _ = _node_stats(node)
            if chars < 1500:
                to_remove.append(node)
    for node in to_remove:
        parent = node.getparent()
        if parent is not None:
            node.drop_tree()


def _pick_best_container(root):
    known_xpaths = (
        './/*[@id="js_content"]',
        './/*[@itemprop="articleBody"]',
        './/*[contains(concat(" ", normalize-space(@class), " "), " rich_media_content ")]',
        './/*[contains(concat(" ", normalize-space(@class), " "), " markdown-body ")]',
        './/*[contains(concat(" ", normalize-space(@class), " "), " article-content ")]',
        './/*[contains(concat(" ", normalize-space(@class), " "), " post-content ")]',
        './/*[contains(concat(" ", normalize-space(@class), " "), " entry-content ")]',
        './/*[contains(concat(" ", normalize-space(@class), " "), " article-body ")]',
        './/*[@id="article_content"]',
    )
    best_known, best_known_chars = None, 0
    for xp in known_xpaths:
        for el in root.xpath(xp):
            chars, link_chars, _, _ = _node_stats(el)
            non_link = max(0, chars - link_chars)
            if non_link >= 80 and link_chars / max(1, chars) < 0.65 and non_link > best_known_chars:
                best_known, best_known_chars = el, non_link
    if best_known is not None:
        return best_known

    candidates = root.xpath('.//article | .//main | .//section | .//div | .//td | .//body')
    best_el, best_score = root, -1.0
    for el in candidates:
        tag = el.tag.lower() if isinstance(el.tag, str) else ''
        chars, link_chars, para_count, punct = _node_stats(el)
        if chars < 20:
            continue
        link_density = link_chars / max(1, chars)
        score = chars * (1.0 - min(0.88, link_density)) + para_count * 35.0 + punct * 8.0
        ident = (el.attrib.get('id', '') + ' ' + el.attrib.get('class', '')).strip()
        # Only reward semantic/content tags when container actually holds real copy.
        if chars >= 120:
            if tag in ('article', 'main'):
                score *= 1.15
            if ident and _CONTENT_ID_CLASS_RE.search(ident):
                score *= 1.25
        if ident and _NOISE_ID_CLASS_RE.search(ident):
            score *= 0.35
        if link_density > 0.65 and chars - link_chars < 120:
            score *= 0.25
        if score > best_score:
            best_el, best_score = el, score
    return best_el


_BLOCK_TAGS = frozenset((
    'p', 'div', 'section', 'article', 'main', 'blockquote',
    'ul', 'ol', 'table', 'dl', 'dd', 'dt', 'figure', 'figcaption',
))
_HEADING_TAGS = {'h1': '# ', 'h2': '## ', 'h3': '### ', 'h4': '#### ', 'h5': '##### ', 'h6': '###### '}


def _serialize_node(node, out: list[str], *, in_pre: bool = False) -> None:
    tag = node.tag.lower() if isinstance(node.tag, str) else ''
    if not tag:
        if node.tail:
            out.append(node.tail)
        return
    if tag == 'br':
        out.append('\n')
        if node.tail:
            out.append(node.tail)
        return
    if tag == 'pre':
        raw_pre = (node.text_content() or '').strip('\n')
        if raw_pre.strip():
            out.append('\n\n' + raw_pre + '\n\n')
        if node.tail:
            out.append(node.tail)
        return
    is_block = tag in _BLOCK_TAGS or tag in _HEADING_TAGS
    if tag in _HEADING_TAGS:
        out.append('\n\n' + _HEADING_TAGS[tag])
    elif tag == 'li':
        out.append('\n- ')
    elif tag == 'tr':
        out.append('\n')
    elif is_block:
        out.append('\n\n')

    if node.text:
        out.append(node.text if in_pre else re.sub(r'[ \t\r\f\v]+', ' ', node.text))
    for i, child in enumerate(node):
        if tag == 'tr' and i > 0 and isinstance(child.tag, str) and child.tag.lower() in ('td', 'th'):
            out.append(' | ')
        _serialize_node(child, out, in_pre=in_pre)

    if is_block or tag in ('li', 'tr'):
        out.append('\n\n' if tag in _HEADING_TAGS or is_block else '\n')
    if node.tail:
        out.append(node.tail if in_pre else re.sub(r'[ \t\r\f\v]+', ' ', node.tail))


def _normalize_article_text(raw_text: str) -> str:
    lines = []
    for line in raw_text.splitlines():
        cleaned = re.sub(r'[^\S\n]+', ' ', line).strip()
        lines.append(cleaned)
    joined = '\n'.join(lines)
    joined = re.sub(r'\n{3,}', '\n\n', joined).strip()
    return joined


def extract_html_article(html: str, url: str = '') -> dict:
    """Extract main readable article text + metadata from HTML with LXML density scoring."""
    raw_html = str(html or '').replace('\x00', '')
    if not raw_html.strip():
        return {'title': '', 'text': '', 'meta_description': '', 'published': '',
                'js_rendered_empty': False, 'extractor': 'empty'}
    # lxml.html rejects unicode XML declarations with encoding hints.
    cleaned_html = re.sub(r'^\s*<\?xml[^>]*\?>', '', raw_html, count=1, flags=re.I)
    try:
        import lxml.html
        doc = lxml.html.fromstring(cleaned_html)
    except Exception:
        parser = PageText()
        parser.feed(raw_html)
        parser.close()
        title, text = parser.result()
        js_empty = len(text) < 120 and (bool(_JS_ONLY_TEXT_RE.match(text)) or (len(text) < 40 and bool(_JS_SHELL_MARKER_RE.search(raw_html))))
        return {'title': title, 'text': '' if js_empty else text, 'meta_description': '',
                'published': '', 'js_rendered_empty': js_empty, 'extractor': 'fallback'}

    meta = _extract_meta_info(doc)
    jsonld = _extract_jsonld_info(doc)
    title = meta['title'] or jsonld['title']
    meta_desc = meta['meta_description'] or jsonld['description']
    published = meta['published'] or jsonld['published']

    body_nodes = doc.xpath('.//body')
    work_root = body_nodes[0] if body_nodes else doc
    _prune_boilerplate(work_root)
    container = _pick_best_container(work_root)

    chunks: list[str] = []
    _serialize_node(container, chunks)
    text = _normalize_article_text(''.join(chunks))

    extractor = 'lxml'
    if len(text) < 120 and len(jsonld['articleBody']) >= max(80, len(text) + 40):
        text = _normalize_article_text(jsonld['articleBody'])
        extractor = 'jsonld'

    js_empty = False
    if len(text) < 120:
        if _JS_ONLY_TEXT_RE.match(text) or (len(text) < 40 and _JS_SHELL_MARKER_RE.search(raw_html)):
            js_empty = True
            text = ''

    return {
        'title': title[:200],
        'text': text,
        'meta_description': meta_desc[:400],
        'published': published[:60],
        'js_rendered_empty': js_empty,
        'extractor': extractor,
    }


def extract_pdf_text(raw: bytes, *, max_chars: int = 12000, max_pages: int = 30) -> tuple[str, str]:
    """Extract bounded text and optional title from a public PDF document."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(raw))
    except Exception:
        raise ValueError('pdf_unreadable') from None

    if getattr(reader, 'is_encrypted', False):
        try:
            if not reader.decrypt(''):
                raise ValueError('encrypted_pdf')
        except Exception:
            raise ValueError('encrypted_pdf') from None

    title = ''
    try:
        meta = reader.metadata
        if meta and getattr(meta, 'title', None):
            title = _clean_inline(str(meta.title))[:200]
    except Exception:
        title = ''

    parts, total = [], 0
    for page in reader.pages[:max_pages]:
        try:
            txt = (page.extract_text() or '').strip()
        except Exception:
            continue
        if not txt:
            continue
        txt = re.sub(r'[ \t]+\n', '\n', txt)
        parts.append(txt)
        total += len(txt)
        if total >= int(max_chars * 1.25):
            break
    joined = re.sub(r'\n{3,}', '\n\n', '\n\n'.join(parts)).strip()
    return title, joined


_DNS_POOL_WORKERS = 16
_DNS_ROTATE_THRESHOLD = 8
_DNS_MAX_STUCK = 32
_DNS_LOCK = threading.Lock()
_DNS_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=_DNS_POOL_WORKERS, thread_name_prefix='web-dns'
)
_DNS_POOL_STUCK = 0
_DNS_TOTAL_STUCK = 0


def _get_dns_executor():
    global _DNS_EXECUTOR, _DNS_POOL_STUCK
    with _DNS_LOCK:
        if _DNS_TOTAL_STUCK >= _DNS_MAX_STUCK:
            raise TimeoutError('dns_timeout')
        if _DNS_POOL_STUCK >= _DNS_ROTATE_THRESHOLD:
            old = _DNS_EXECUTOR
            _DNS_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
                max_workers=_DNS_POOL_WORKERS, thread_name_prefix='web-dns'
            )
            _DNS_POOL_STUCK = 0
            old.shutdown(wait=False)
        return _DNS_EXECUTOR


def _resolve_host(host, timeout):
    global _DNS_POOL_STUCK, _DNS_TOTAL_STUCK
    budget = max(0.1, float(timeout))
    pool = _get_dns_executor()
    future = pool.submit(lambda: socket.getaddrinfo(host, 443, socket.AF_UNSPEC, socket.SOCK_STREAM))
    try:
        infos = future.result(timeout=budget)
    except concurrent.futures.TimeoutError:
        if not future.cancel():
            with _DNS_LOCK:
                _DNS_TOTAL_STUCK += 1
                if pool is _DNS_EXECUTOR:
                    _DNS_POOL_STUCK += 1

            def _on_stuck_done(_fut, _pool=pool):
                global _DNS_POOL_STUCK, _DNS_TOTAL_STUCK
                with _DNS_LOCK:
                    _DNS_TOTAL_STUCK = max(0, _DNS_TOTAL_STUCK - 1)
                    if _pool is _DNS_EXECUTOR:
                        _DNS_POOL_STUCK = max(0, _DNS_POOL_STUCK - 1)

            future.add_done_callback(_on_stuck_done)
        raise TimeoutError('dns_timeout') from None
    return list(dict.fromkeys(x[4][0] for x in infos))


def public_destination(url, timeout=10):
    if (not isinstance(url, str) or len(url) > 2048
            or any(ord(c) < 32 or ord(c) == 127 for c in url)):
        raise ValueError('invalid_url')
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
            or parsed.password or parsed.port not in (None, 443)):
        raise ValueError('public_https_required')
    host = parsed.hostname.encode('idna').decode('ascii').lower().rstrip('.')
    if host.endswith(('.localhost', '.local', '.internal')) or host == 'localhost':
        raise ValueError('private_destination')
    addresses = _resolve_host(host, timeout)
    # Clash/Mihomo fake-IP is not a routable public destination. Obtain actual
    # public A records instead of permitting connections to the fake range.
    if (addresses and '.' in host and not host.replace('.', '').isdigit()
            and all(ipaddress.ip_address(x) in ipaddress.ip_network('198.18.0.0/15')
                    for x in addresses)):
        addresses = public_dns(host, timeout)
    if not addresses:
        raise ValueError('dns_unavailable')
    for address in addresses:
        ip = ipaddress.ip_address(str(address).split('%', 1)[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast or ip.is_unspecified:
            raise ValueError('private_destination')
    netloc = '[' + host + ']' if ':' in host else host
    target = urlunsplit(('https', netloc, quote(parsed.path or '/', safe='/%:@!$&\'()*+,;=-._~'),
                        quote(parsed.query, safe='/%?:@!$&\'()*+,;=-._~'), ''))
    return target, host, addresses


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, address, timeout):
        context = ssl.create_default_context()
        # The portable Python has a small Windows root store; reuse the CA
        # bundle already shipped with the application, retaining OS trust too.
        try:
            import certifi
            context.load_verify_locations(certifi.where())
        except (ImportError, OSError):
            pass
        super().__init__(host, 443, timeout=timeout, context=context)
        self.address = address

    def connect(self):
        proxy = urlsplit(getproxies().get('https', ''))
        if (proxy.scheme == 'http' and proxy.hostname in ('127.0.0.1', '::1', 'localhost')
                and not proxy.username and not proxy.password and proxy.port):
            tunnel = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=self.timeout)
            try:
                tunnel.set_tunnel(self.address, 443)
                tunnel.connect()
                raw = tunnel.sock
                tunnel.sock = None
            finally:
                tunnel.close()
        else:
            raw = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def public_dns(host, timeout):
    """Resolve only the fake-IP case; the resolver itself is IP/TLS pinned."""
    conn = PinnedHTTPS('cloudflare-dns.com', '1.1.1.1', max(.1, min(10, timeout)))
    try:
        conn.request('GET', '/dns-query?name=' + quote(host, safe='') + '&type=A',
                     headers={'Accept': 'application/dns-json', 'Accept-Encoding': 'identity',
                              'Connection': 'close'})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('public_dns_unavailable')
        raw = response.read(16385)
        if len(raw) > 16384:
            raise ValueError('public_dns_invalid')
        answer = json.loads(raw)
        if answer.get('Status') != 0:
            raise ValueError('public_dns_unavailable')
        addresses = list(dict.fromkeys(x['data'] for x in answer.get('Answer', [])
                                       if x.get('type') == 1 and isinstance(x.get('data'), str)))
        if not addresses:
            raise ValueError('public_dns_unavailable')
        return addresses
    finally:
        conn.close()


def read_public_page(url, limits):
    """A successful result is actual page text, never a search snippet."""
    deadline = time.monotonic() + min(30, max(1, float(limits.get('timeout_seconds', 20))))
    max_bytes = min(4 * 1024 * 1024, max(1024, int(limits.get('max_response_bytes', 2 * 1024 * 1024))))
    max_decomp_bytes = min(6 * 1024 * 1024, max(max_bytes, max_bytes * 2))
    max_chars = max(1, int(limits.get('max_content_chars', 12000)))
    current = url
    try:
        for hop in range(4):
            current, host, addresses = public_destination(current, max(.1, deadline - time.monotonic()))
            parsed = urlsplit(current)
            path = parsed.path + ('?' + parsed.query if parsed.query else '')
            headers = {
                'User-Agent': DEFAULT_USER_AGENT,
                'Accept': 'text/html,application/xhtml+xml,application/pdf;q=0.9,text/plain;q=0.9,text/markdown;q=0.8',
                'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
                'Accept-Encoding': ACCEPT_ENCODING,
                'Connection': 'close',
            }
            candidates = list(addresses)[:6]
            if not candidates:
                raise ValueError('dns_unavailable')
            conn = None
            last_error = None
            for idx, addr in enumerate(candidates):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError()
                left = len(candidates) - idx
                attempt_timeout = remaining if left == 1 else min(remaining, max(1.0, remaining / left))
                candidate_conn = PinnedHTTPS(host, addr, attempt_timeout)
                try:
                    candidate_conn.request('GET', path, headers=headers)
                    if getattr(candidate_conn, 'sock', None) is not None:
                        candidate_conn.sock.settimeout(max(0.1, deadline - time.monotonic()))
                    conn = candidate_conn
                    break
                except ssl.SSLCertVerificationError:
                    candidate_conn.close()
                    raise
                except OSError as exc:
                    candidate_conn.close()
                    last_error = exc
                    if idx == len(candidates) - 1:
                        raise
            if conn is None:
                raise last_error or OSError('connect_failed')
            try:
                response = conn.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader('Location')
                    if not location or hop == 3:
                        raise ValueError('redirect_limit')
                    current = urljoin(current, location)
                    continue
                if response.status != 200:
                    raise ValueError('http_' + str(response.status))
                mime = response.getheader('Content-Type', '').split(';', 1)[0].strip().lower()
                is_pdf = mime == 'application/pdf' or (
                    mime in ('', 'application/octet-stream')
                    and parsed.path.lower().endswith('.pdf')
                )
                if not is_pdf and mime not in ('text/html', 'application/xhtml+xml', 'text/plain', 'text/markdown'):
                    raise ValueError('unsupported_content_type')
                length = response.getheader('Content-Length')
                if length:
                    try:
                        parsed_length = int(length.strip())
                    except ValueError:
                        parsed_length = None
                    if parsed_length is not None and parsed_length > max_bytes:
                        raise ValueError('response_too_large')
                chunks, size = [], 0
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError()
                    if conn.sock is not None:
                        conn.sock.settimeout(remaining)
                    chunk = response.read(min(65536, max_bytes + 1 - size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > max_bytes:
                        raise ValueError('response_too_large')
                raw = decompress_body(
                    b''.join(chunks),
                    response.getheader('Content-Encoding', ''),
                    max_output_bytes=max_decomp_bytes,
                )
                if is_pdf:
                    title, text = extract_pdf_text(raw, max_chars=max_chars)
                    text = text.strip()
                    return dict(
                        ok=bool(text),
                        content=text[:max_chars],
                        title=title,
                        url=current,
                        truncated=len(text) > max_chars,
                        evidence_type='pdf_text',
                        meta_description='',
                        published='',
                        error='' if text else 'empty_page',
                    )
                is_html = mime in ('text/html', 'application/xhtml+xml')
                text = decode_text_bytes(raw, response.headers.get_content_charset(), is_html=is_html)
                title, meta_desc, published = '', '', ''
                if is_html:
                    extracted = extract_html_article(text, current)
                    title = extracted['title']
                    meta_desc = extracted['meta_description']
                    published = extracted['published']
                    text = extracted['text']
                    if extracted['js_rendered_empty']:
                        return dict(
                            ok=False,
                            content='',
                            title=title,
                            url=current,
                            truncated=False,
                            evidence_type='page_text',
                            meta_description=meta_desc,
                            published=published,
                            error='js_rendered_empty',
                        )
                text = text.strip()
                return dict(
                    ok=bool(text),
                    content=text[:max_chars],
                    title=title,
                    url=current,
                    truncated=len(text) > max_chars,
                    evidence_type='page_text',
                    meta_description=meta_desc,
                    published=published,
                    error='' if text else 'empty_page',
                )
            finally:
                conn.close()
    except (OSError, ValueError, ImportError, http.client.HTTPException) as exc:
        if isinstance(exc, (TimeoutError, socket.timeout)):
            code = 'timeout'
        elif isinstance(exc, ImportError):
            code = 'unsupported_content_encoding'
        elif isinstance(exc, ValueError):
            raw_code = str(exc)
            code = raw_code if re.fullmatch(r'[a-z0-9_]+', raw_code) else 'fetch_failed'
        else:
            code = 'page_unavailable'
        return dict(ok=False, content='', title='', error=code)
