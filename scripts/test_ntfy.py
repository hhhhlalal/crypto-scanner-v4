"""Send a single test notification through the configured ntfy topic.

Usage:
    python scripts/test_ntfy.py
"""
import asyncio
import os

import aiohttp
from dotenv import load_dotenv

load_dotenv()


async def main() -> None:
    base_url = os.getenv("NTFY_BASE_URL", "https://ntfy.sh").rstrip("/")
    topic = os.getenv("NTFY_TOPIC", "").strip()
    token = os.getenv("NTFY_ACCESS_TOKEN", "").strip()
    timeout_seconds = float(os.getenv("NTFY_TIMEOUT_SEC", "10"))

    if not topic or topic in {
        "CHANGE_ME_TO_A_LONG_RANDOM_TOPIC",
        "replace-with-your-private-random-topic",
    }:
        raise SystemExit("Lỗi: hãy cấu hình NTFY_TOPIC trong file .env trước.")

    url = f"{base_url}/{topic}"
    headers = {
        "Content-Type": "text/plain; charset=utf-8",
        "Title": "Crypto Scanner — TEST",
        "Priority": "4",
        "Tags": "white_check_mark,test_tube",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(
            url,
            data="✅ Ntfy đã kết nối thành công! Scanner có thể gửi tín hiệu.",
            headers=headers,
        ) as response:
            body = await response.text()
            if response.status < 200 or response.status >= 300:
                raise SystemExit(f"ntfy trả về HTTP {response.status}: {body[:500]}")
            print("✅ Test ntfy thành công. Hãy kiểm tra điện thoại/web app.")


if __name__ == "__main__":
    asyncio.run(main())
