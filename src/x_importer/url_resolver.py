import ipaddress
import logging
import re
import socket
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter

logger = logging.getLogger("x_importer")

_TIMEOUT = 5
_MAX_REDIRECTS = 5
_MAX_BODY_BYTES = 256 * 1024  # タイトル抽出の読み込み上限 (256 KB)
_ALLOWED_SCHEMES = {"http", "https"}
_X_DOMAINS = {"x.com", "twitter.com"}


def _is_allowed_scheme(url: str) -> bool:
    try:
        return urlparse(url).scheme.lower() in _ALLOWED_SCHEMES
    except ValueError:
        return False


def _is_x_url(url: str) -> bool:
    try:
        host = urlparse(url).hostname or ""
        return host.replace("www.", "") in _X_DOMAINS
    except ValueError:
        return False


def _is_private_host(url: str) -> bool:
    """プライベート IP / ループバックへのリクエストをブロック (SSRF 対策)"""
    try:
        hostname = urlparse(url).hostname or ""
        if not hostname:
            return True
        for info in socket.getaddrinfo(hostname, None):
            addr = ipaddress.ip_address(info[4][0])
            if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_reserved:
                return True
    except (socket.gaierror, ValueError, OSError):
        return True  # 名前解決失敗は安全側に倒す
    return False


def _create_session() -> requests.Session:
    """リダイレクト回数を制限したセッションを生成"""
    session = requests.Session()
    session.max_redirects = _MAX_REDIRECTS
    adapter = HTTPAdapter(max_retries=0)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def _read_limited_text(resp: requests.Response) -> str:
    """メモリ DoS 防止のため上限バイト数まで読み込んでデコードする"""
    if not hasattr(resp, "iter_content") or isinstance(resp.text, str) and not hasattr(resp, "raw"):
        return str(resp.text)[:_MAX_BODY_BYTES]
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_content(chunk_size=8192):
        if not chunk:
            continue
        remaining = _MAX_BODY_BYTES - total
        if remaining <= 0:
            break
        chunks.append(chunk[:remaining])
        total += len(chunks[-1])
        if total >= _MAX_BODY_BYTES:
            break
    if not chunks and isinstance(resp.text, str):
        return resp.text[:_MAX_BODY_BYTES]
    encoding = resp.encoding or "utf-8"
    return b"".join(chunks).decode(encoding, errors="replace")


def fetch_title(url: str) -> str | None:
    current_url = url
    try:
        session = _create_session()
        for _ in range(_MAX_REDIRECTS + 1):
            if not _is_allowed_scheme(current_url):
                logger.debug("非対応スキームをスキップ: %s", current_url)
                return None
            if _is_x_url(current_url):
                return None
            if _is_private_host(current_url):
                logger.debug("プライベートホストをスキップ: %s", current_url)
                return None

            resp = session.get(
                current_url,
                timeout=_TIMEOUT,
                headers={"User-Agent": "x-importer"},
                allow_redirects=False,
                stream=True,
            )
            status = getattr(resp, "status_code", 200)
            location = getattr(resp, "headers", {}).get("location") if hasattr(resp, "headers") else None
            if status in (301, 302, 303, 307, 308) and location:
                current_url = urljoin(current_url, location)
                continue

            resp.raise_for_status()
            body = _read_limited_text(resp)
            match = re.search(r"<title[^>]*>([^<]+)</title>", body, re.IGNORECASE)
            if match:
                title = match.group(1).strip()
                logger.debug("タイトル取得: %s -> %s", current_url, title)
                return title
            logger.debug("タイトルなし: %s", current_url)
            return None

        logger.debug("リダイレクト上限超過: %s", url)
    except (requests.RequestException, ValueError, OSError) as e:
        logger.debug("タイトル取得失敗: %s (%s)", current_url, e)
    return None


def resolve_titles_in_tweets(tweets: list[dict]) -> None:
    for tweet in tweets:
        _resolve_entities(tweet.get("entities", {}))


def _resolve_entities(entities: dict) -> None:
    for url_entity in entities.get("urls", []):
        if "title" in url_entity:
            continue
        expanded = url_entity.get("expanded_url", url_entity.get("url", ""))
        title = fetch_title(expanded)
        if title:
            url_entity["title"] = title
