"""Đọc phiên bản từ VERSION.txt; chỉ sửa file đó khi bump release."""

from pathlib import Path


def _read_version() -> str:
    version_file = Path(__file__).resolve().with_name("VERSION.txt")
    version = version_file.read_text(encoding="utf-8").strip()
    if not version or any(character.isspace() for character in version):
        raise ValueError("VERSION.txt must contain one version string without whitespace")
    return version


APP_VERSION = _read_version()
