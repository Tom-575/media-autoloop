"""Direct stdlib adapters for WordPress REST API (long-form) and Podcast RSS verification."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .ledger import TaskStatus
from .publisher import PublishOutcome, PublishRequest


@dataclass(frozen=True)
class WordPressConfig:
    base_url: str
    username: str
    app_password: str
    default_status: str = "draft"


class WordPressAdapter:
    """Publish long-form articles directly via WordPress REST API."""

    platform = "wordpress"

    def __init__(self, config: WordPressConfig) -> None:
        self.config = config

    def build_command(self, req: PublishRequest) -> list[str]:
        return ["POST", f"{self.config.base_url.rstrip('/')}/wp-json/wp/v2/posts", req.title]

    def publish(self, req: PublishRequest) -> PublishOutcome:
        if req.dry_run:
            return PublishOutcome(TaskStatus.DRAFT, remote_id="dry-run-wp")
        if not self.config.base_url or not self.config.username or not self.config.app_password:
            return PublishOutcome(TaskStatus.MANUAL_REQUIRED, error="Missing WordPress credentials")

        token = base64.b64encode(f"{self.config.username}:{self.config.app_password}".encode("utf-8")).decode("ascii")
        url = f"{self.config.base_url.rstrip('/')}/wp-json/wp/v2/posts"
        payload = json.dumps(
            {
                "title": req.title,
                "content": req.description,
                "status": self.config.default_status,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Authorization": f"Basic {token}",
                "Content-Type": "application/json; charset=utf-8",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return PublishOutcome(TaskStatus.FAILED, error=f"WP HTTP {exc.code}")
        except Exception as exc:
            return PublishOutcome(TaskStatus.FAILED, error=str(exc))

        status = TaskStatus.PUBLISHED if data.get("status") == "publish" else TaskStatus.DRAFT
        return PublishOutcome(status, remote_id=str(data.get("id", "")), public_url=str(data.get("link", "")))


def check_podcast_rss_episode(rss_xml: str, episode_guid_or_title: str) -> bool:
    """Verify whether a podcast episode GUID or title is present in an RSS XML feed."""
    root = ET.fromstring(rss_xml)
    needle = episode_guid_or_title.strip()
    if not needle:
        return False
    for item in root.findall("./channel/item"):
        guid = (item.findtext("guid") or "").strip()
        title = (item.findtext("title") or "").strip()
        if needle == guid or needle == title:
            return True
    return False
