"""Input validation and secret redaction helpers."""
from __future__ import annotations

import ipaddress
import re
import socket
from typing import Iterable, Optional
from urllib.parse import parse_qs, urlsplit

from app.errors import ValidationError

_YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_NUMERIC_HOST_RE = re.compile(r"^(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}$", re.I)
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa", ".lan")


def _host_ip(host: str) -> Optional[ipaddress._BaseAddress]:
    h = host.strip("[]")
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        pass
    if _NUMERIC_HOST_RE.match(h):
        # Legacy forms such as 2130706433 or 0x7f.1 are resolved by many clients.
        try:
            return ipaddress.ip_address(socket.inet_aton(h))
        except OSError:
            return None
    return None


def _is_internal_ip(ip: ipaddress._BaseAddress) -> bool:
    return bool(
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None and _is_internal_ip(ip.ipv4_mapped))
    )


def validate_public_url(url: str, field: str = "URL") -> str:
    """Accept only http(s) URLs pointing at public hosts (no localhost / private IP literals)."""
    if not isinstance(url, str) or not url.strip():
        raise ValidationError(f"{field} is required.")
    url = url.strip()
    if len(url) > 2048:
        raise ValidationError(f"{field} is too long.")
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValidationError(f"{field} must start with http:// or https://.")
    if parts.username or parts.password:
        raise ValidationError(f"{field} must not contain credentials.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise ValidationError(f"{field} has no host name.")
    if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES) or "." not in host and _host_ip(host) is None:
        raise ValidationError(f"{field} points at a local/internal host, which is not allowed.")
    ip = _host_ip(host)
    if ip is not None and _is_internal_ip(ip):
        raise ValidationError(f"{field} points at a private or internal network address, which is not allowed.")
    return url


def is_youtube_url(url: str) -> bool:
    host = (urlsplit(url.strip()).hostname or "").lower()
    return host in _YT_HOSTS


def youtube_video_id(url: str) -> Optional[str]:
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if host not in _YT_HOSTS:
        return None
    path = parts.path.strip("/")
    candidate: Optional[str] = None
    if host.endswith("youtu.be"):
        candidate = path.split("/")[0] if path else None
    elif path == "watch":
        candidate = (parse_qs(parts.query).get("v") or [None])[0]
    else:
        segs = path.split("/")
        if len(segs) >= 2 and segs[0] in ("shorts", "embed", "live", "v"):
            candidate = segs[1]
    return candidate if candidate and _YT_ID_RE.match(candidate) else None


def validate_source_video_url(url: str) -> str:
    """Validate a long-form source video URL for a clipping job."""
    url = validate_public_url(url, "Video URL")
    if is_youtube_url(url) and not youtube_video_id(url):
        raise ValidationError("This YouTube URL does not contain a valid video ID.")
    return url


def source_key(url: str) -> str:
    """Canonical identity of a source video used to match job URLs to campaign sources."""
    vid = youtube_video_id(url)
    if vid:
        return f"youtube:{vid}"
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return f"{host}{parts.path.rstrip('/')}".lower()


PLATFORM_HOSTS = {
    "tiktok": ("tiktok.com",),
    "instagram": ("instagram.com",),
    "youtube": ("youtube.com", "youtu.be"),
}


def validate_post_url(url: str, platform: str) -> str:
    """Validate a public social post URL and check it belongs to the expected platform."""
    url = validate_public_url(url, "Published URL")
    host = (urlsplit(url).hostname or "").lower()
    allowed = PLATFORM_HOSTS.get(platform)
    if allowed and not any(host == h or host.endswith("." + h) for h in allowed):
        raise ValidationError(f"Published URL host '{host}' does not look like a {platform} post URL.")
    return url


_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.I)
_KEY_PARAM_RE = re.compile(r"((?:api[_-]?key|key|token|access_token)=)[^&\s\"']+", re.I)


def redact(text: object, secrets: Iterable[str] = ()) -> str:
    """Remove secrets and auth headers from an error message before storing/returning it."""
    out = str(text)
    for s in secrets:
        if s and len(s) >= 6:
            out = out.replace(s, "***")
    out = _BEARER_RE.sub(r"\1***", out)
    out = _KEY_PARAM_RE.sub(r"\1***", out)
    return out[:2000]


def redact_with_config(text: object) -> str:
    from app.config import SECRET_KEYS, load_config

    cfg = load_config()
    return redact(text, [getattr(cfg, k, "") for k in SECRET_KEYS])
