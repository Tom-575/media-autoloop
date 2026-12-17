"""Bridge between Easel/film project outputs and media_op autopilot manifests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

DEFAULT_EASEL_ROOT = Path(r"E:\project\OPC\ai_media\services\easel")


def storyboard_to_manifest(project_dir: str | Path) -> dict[str, Any]:
    """Convert a film/Easel project directory (with storyboard.json + out/*.mp4) into an autopilot manifest."""
    root = Path(project_dir)
    sb_path = root / "storyboard.json"
    if not sb_path.exists():
        raise FileNotFoundError(f"storyboard.json not found in {root}")
    sb = json.loads(sb_path.read_text(encoding="utf-8"))

    out_dir = root / "out"
    videos = sorted(out_dir.glob("*.mp4")) if out_dir.exists() else []
    if not videos:
        raise FileNotFoundError(f"No .mp4 found under {out_dir}")
    video_path = videos[0]

    snap_dir = out_dir / "snap"
    covers = sorted(snap_dir.glob("*.jpg")) + sorted(snap_dir.glob("*.png")) if snap_dir.exists() else []
    cover_path = str(covers[0]) if covers else ""

    title = str(sb.get("title") or root.name).strip()
    summary = str(sb.get("summary") or "").strip()
    source_url = str(sb.get("source") or "").strip()

    douyin_title = title.split("：", 1)[-1].strip()[:30] if "：" in title else title[:30]
    x_desc = f"{summary}\n\n{source_url}".strip() if source_url else summary

    return {
        "content_id": root.name,
        "title": title,
        "summary": summary,
        "source_url": source_url,
        "media_path": str(video_path),
        "cover_path": cover_path,
        "tags": ["AI", "Agent", "智能体", "效率"],
        "platforms": {
            "douyin": {"title": douyin_title},
            "x": {"description": x_desc[:280]},
        },
    }


def check_easel_readiness(easel_root: Path = DEFAULT_EASEL_ROOT) -> dict[str, Any]:
    """Check whether Easel has .env configured and non-template profiles."""
    src_dir = easel_root / "src"
    env_exists = (src_dir / ".env").exists()
    profiles_dir = src_dir / "profiles"
    profiles = (
        [p.name for p in profiles_dir.iterdir() if p.is_dir() and not p.name.startswith("_")]
        if profiles_dir.exists()
        else []
    )
    return {
        "easel_root": str(easel_root),
        "env_configured": env_exists,
        "profiles": profiles,
        "ready": env_exists and len(profiles) > 0,
    }


def build_patrol_schtasks_command(
    python_bin: str = r"E:\project\OPC\ai_media\services\easel\.venv\Scripts\python.exe",
    repo_dir: str = r"E:\project\OPC\media_operation",
    time_hhmm: str = "09:00",
) -> str:
    """Build a non-admin Windows schtasks command for daily cookie health patrol."""
    cmd = f'cmd /c "cd /d {repo_dir} && "{python_bin}" -m media_op.autopilot patrol"'
    return f'schtasks /Create /TN "MediaAutoloopPatrol" /TR "{cmd}" /SC DAILY /ST {time_hhmm} /F'


def main() -> int:
    parser = argparse.ArgumentParser(description="Easel <-> media-autoloop bridge.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_manifest = sub.add_parser("manifest", help="Generate manifest JSON from a film/Easel project dir.")
    p_manifest.add_argument("--project-dir", required=True)

    sub.add_parser("status", help="Check Easel .env and profile readiness.")
    sub.add_parser("patrol-cmd", help="Print Windows scheduled task registration command.")

    args = parser.parse_args()
    if args.cmd == "manifest":
        print(json.dumps(storyboard_to_manifest(args.project_dir), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "status":
        print(json.dumps(check_easel_readiness(), ensure_ascii=False, indent=2))
        return 0
    print(build_patrol_schtasks_command())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
