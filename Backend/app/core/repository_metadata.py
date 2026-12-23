"""Shared GitHub repository metadata validation.

Used by repository sync and webhook lifecycle handlers so both paths enforce
the same field bounds and HTTPS URL rules before any database mutation.
"""
import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit


class InvalidRepositoryMetadataError(Exception):
    """Raised when a GitHub repository payload fails validation."""


# Git refname rules (contract §7 / P2). This is intentionally strict and pure.
_GIT_REF_FORBIDDEN_CHARS = set("~^:?*[\\")
_GIT_REF_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def validate_git_branch_name(value: object) -> str:
    """Validate a GitHub branch name used under refs/heads/.

    Returns the original string unchanged. Raises InvalidRepositoryMetadataError
    for any invalid input. No normalization, trimming, coercion, or pre-encoding.
    """

    def _invalid() -> InvalidRepositoryMetadataError:
        return InvalidRepositoryMetadataError("Invalid repository branch name.")

    if not isinstance(value, str):
        raise _invalid()
    if value == "":
        raise _invalid()
    try:
        utf8_len = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        # Reject invalid UTF-8 encoding cases such as lone surrogates.
        raise _invalid() from None
    if utf8_len > 255:
        raise _invalid()
    if value.startswith("refs/heads/"):
        raise _invalid()
    if value.startswith("/") or value.endswith("/"):
        raise _invalid()
    if "//" in value:
        raise _invalid()
    if any(ch.isspace() for ch in value):
        raise _invalid()
    if _GIT_REF_CONTROL_RE.search(value):
        raise _invalid()
    if "@{" in value or value == "@":
        raise _invalid()
    if ".." in value:
        raise _invalid()
    if any(ch in _GIT_REF_FORBIDDEN_CHARS for ch in value):
        raise _invalid()

    components = value.split("/")
    for component in components:
        if component == "":
            raise _invalid()
        if component == ".":
            raise _invalid()
        if component.startswith("."):
            raise _invalid()
        if component.endswith("."):
            raise _invalid()
        if component.lower().endswith(".lock"):
            raise _invalid()

    return value


def is_valid_repository_html_url(html_url: object) -> bool:
    """Return True when html_url is a credential-free HTTPS URL with a valid hostname."""
    if not isinstance(html_url, str) or not html_url or len(html_url) > 2048:
        return False
    if any(character.isspace() for character in html_url):
        return False

    try:
        parsed = urlsplit(html_url)
        _ = parsed.port
        hostname = parsed.hostname
    except ValueError:
        return False

    if (
        parsed.scheme.lower() != "https"
        or not parsed.netloc
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or any(character.isspace() for character in parsed.netloc)
    ):
        return False

    # Permit exactly one trailing DNS dot (FQDN notation).
    if hostname.endswith(".."):
        return False
    if hostname.endswith("."):
        hostname = hostname[:-1]

    if not hostname:
        return False

    # Valid IPv4 and IPv6 literals are accepted.
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        pass

    try:
        ascii_hostname = hostname.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False

    if not ascii_hostname or len(ascii_hostname) > 253:
        return False

    # Reject malformed dotted-numeric IP-looking hostnames.
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", ascii_hostname):
        return False

    labels = ascii_hostname.split(".")
    if any(
        not label
        or len(label) > 63
        or not re.fullmatch(
            r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?",
            label,
        )
        for label in labels
    ):
        return False

    return True


def parse_github_repository(item: object) -> dict[str, Any]:
    """Validate one GitHub repository object and return normalized fields.

    Raises InvalidRepositoryMetadataError on any malformed value. Does not
    truncate; invalid lengths and types are rejected outright.
    """
    if not isinstance(item, dict):
        raise InvalidRepositoryMetadataError()
    repo_id = item.get("id")
    name = item.get("name")
    full_name = item.get("full_name")
    html_url = item.get("html_url")
    default_branch = item.get("default_branch")
    language = item.get("language")
    if (
        isinstance(repo_id, bool)
        or not isinstance(repo_id, int)
        or repo_id <= 0
        or not isinstance(name, str)
        or not name.strip()
        or len(name) > 255
        or not isinstance(full_name, str)
        or not full_name.strip()
        or len(full_name) > 512
        or not is_valid_repository_html_url(html_url)
        or (
            default_branch is not None
            and (not isinstance(default_branch, str) or len(default_branch) > 255)
        )
        or (
            language is not None
            and (not isinstance(language, str) or len(language) > 100)
        )
    ):
        raise InvalidRepositoryMetadataError()
    assert isinstance(html_url, str)
    return {
        "id": repo_id,
        "name": name,
        "full_name": full_name,
        "html_url": html_url,
        "default_branch": default_branch,
        "language": language,
    }
