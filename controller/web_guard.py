"""Public HTTPS URL and DNS SSRF safety checks, plus safe link extraction."""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

READ_INTENT = re.compile(r'(?:读取|读一?下|读读|打开|抓取|抓一?下|点开|浏览|解析|访问|查看)[^。！？!?\n]{0,12}(?:网页|链接|网址|文章|页面|正文|原文|帖子|内容|PDF|pdf)|(?:看看|看一?下)[^。！？!?\n]{0,8}(?:这个|那个|刚才|上面)?(?:网页|链接|网址|文章|页面|正文|原文|PDF|pdf)|(?:读|看)网页|网页正文|网页读取')
URL_READ_QUESTION = re.compile(r'(?:看看|看下|看一眼|瞅瞅|总结|概括|梳理|提取|分析|解释|介绍|讲讲|说说|翻译|摘要|要点|大意|读一?下|读读|打开|点开|(?:讲|说|写)(?:了|的|啥)|内容|怎么回事|里面.{0,6}(?:写|讲|说|是|有)|是啥|是什么|靠谱吗|真的吗|怎么看|怎么样|能(?:看|读|打开)吗)')
RECENT_URL_REF = re.compile(r'(?:这个|那个|这|那|上面|前面|刚才|刚刚|这篇|该|条)(?:链接|网页|文章|帖子|页面|网址|视频|卡片|小程序|分享|PDF|pdf)|(?:总结|概括|梳理|提取|分析)一下|(?:读|读取|看|看看|看下|介绍|翻译|打开|点开)一?下?(?:这个|那个|它|上面)|(?:这个|那个)(?:链接|网页|文章|帖子|页面|网址|视频|卡片|小程序|分享|内容)?(?:怎么说|怎么样|(?:讲|说|写)[了的](?:啥|什么)|靠谱吗|真的吗)|(?:讲|说|写)[了的](?:啥|什么)|里面.{0,4}(?:写|讲|说|是|有)[了的]?(?:啥|什么)')


def _is_global_ip(ip):
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(ip.is_global and not ip.is_multicast and not ip.is_unspecified)


def public_url(value, *, resolve_dns=True):
    try:
        if not isinstance(value, str) or len(value) > 500 or any(ord(c) < 32 or ord(c) == 127 for c in value):
            return False
        u = urlsplit(value)
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.port not in (None, 443):
            return False
        raw_host = u.hostname.rstrip('.').lower()
        try:
            return _is_global_ip(ipaddress.ip_address(raw_host.split('%', 1)[0]))
        except ValueError:
            pass
        host = raw_host.encode('idna').decode('ascii').rstrip('.').lower()
        if '.' not in host or host.endswith(('.local', '.localhost', '.internal')) or host == 'localhost':
            return False
        if not resolve_dns:
            return True
        try:
            infos = socket.getaddrinfo(host, u.port or 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except OSError:
            return False
        if not infos:
            return False
        for info in infos:
            sockaddr = info[4]
            if not sockaddr:
                return False
            addr = str(sockaddr[0]).split('%', 1)[0]
            if not _is_global_ip(ipaddress.ip_address(addr)):
                return False
        return True
    except (TypeError, ValueError):
        return False


def _upgrade_link(url):
    try:
        from chatlocal.web_reader import upgrade_known_https
        return upgrade_known_https(url)
    except ImportError:
        return url


def public_links(text):
    """Public https links the user typed, cut at the first non-URL character.

    A Chinese sentence often follows the link without a space, so the old
    catch-all pattern swallowed the rest of the message into the url.
    Known HTTPS-capable hosts are upgraded from http:// before validation.
    """
    found = []
    for raw in re.findall(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", text or ''):
        url = _upgrade_link(raw.rstrip('，。；,.!?！？）)]"\'<>】'))
        if public_url(url) and url not in found:
            found.append(url)
    return found


def _event_urls(ev):
    """Return deduplicated public HTTPS URLs carried on an event's cards or text."""
    card_urls = [u for u in (_upgrade_link(x) for x in (getattr(ev, 'link_urls', None) or ())) if public_url(u)]
    text_urls = public_links(getattr(ev, 'text', '') or '')
    return list(dict.fromkeys([*card_urls, *text_urls]))


def _direct_urls_for_event(ctrl, event, messages, text, *, addressed):
    """Collect public HTTPS URLs from the current message/card, quoted reply, or recent turns."""
    card_urls = [u for u in (_upgrade_link(x) for x in (getattr(event, 'link_urls', None) or ())) if public_url(u)]
    msg_urls = list(dict.fromkeys([*card_urls, *public_links(text)]))
    if msg_urls:
        return msg_urls[:2]
    if not addressed:
        return []
    cur_mid = getattr(event, 'mid', None)
    recent_events = list(getattr(event, 'context_events', None) or getattr(ctrl, 'history', {}).get(getattr(event, 'group', ''), ()) or ())
    reply_ids = {str(x) for x in (getattr(event, 'reply_ids', None) or ()) if x is not None and str(x) != ''}
    has_ref = bool(READ_INTENT.search(text) or RECENT_URL_REF.search(text))
    if reply_ids and (has_ref or URL_READ_QUESTION.search(text)):
        for ev in reversed(recent_events):
            ev_mid = getattr(ev, 'mid', None)
            if cur_mid is not None and ev_mid == cur_mid:
                continue
            if ev_mid is not None and str(ev_mid) in reply_ids:
                ev_urls = _event_urls(ev)
                if ev_urls:
                    return ev_urls[:2]
    if not has_ref:
        return []
    found = []
    for ev in reversed(recent_events[-12:]):
        if cur_mid is not None and getattr(ev, 'mid', None) == cur_mid:
            continue
        combined = _event_urls(ev)
        if combined:
            for u in combined:
                if u not in found:
                    found.append(u)
            break
    if not found:
        for m in reversed((messages or [])[1:][-12:]):
            if not isinstance(m, dict) or m.get('role') != 'user':
                continue
            urls = public_links(str(m.get('content') or ''))
            if urls:
                for u in urls:
                    if u not in found:
                        found.append(u)
                break
    return found[:2]
