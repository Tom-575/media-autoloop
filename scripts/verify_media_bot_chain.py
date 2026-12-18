"""Live smoke check for Easel/media_op <-> DSbot(media_Bot) <-> Feishu(media_bot).

Verifies:
1. DSbot External API is reachable and the token is scoped to media_Bot.
2. A real message runs through media_Bot and returns the expected marker.
3. DSbot's state binds the media_bot Feishu app to media_Bot and pre-pairs TOM.
4. lark-cli has a ready media_bot profile for outbound Feishu notifications.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from media_op.dsbot_bridge import DSBotClient, load_config, verify_live  # noqa: E402
from media_op.feishu_card import load_env  # noqa: E402


def check_state(env: dict[str, str]) -> dict:
    dsh_home = Path(os.environ.get("DSH_HOME", r"E:\DEV\DSH\.dsh"))
    state_path = dsh_home / "bot" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    bot = next((b for b in state.get("bots", {}).values() if b.get("name") == "media_Bot"), None)
    if bot is None:
        raise AssertionError("state.json has no Bot named media_Bot")
    if "feishu-brief-reply" not in (bot.get("capabilities") or []):
        raise AssertionError("media_Bot does not have the feishu-brief-reply skill attached")
    if "feishu-brief-reply" not in (bot.get("instructions") or ""):
        raise AssertionError("media_Bot instructions do not reference the feishu-brief-reply skill")
    skill_item = state.get("capabilities", {}).get("items", {}).get("feishu-brief-reply")
    if not isinstance(skill_item, dict) or skill_item.get("kind") != "skill":
        raise AssertionError("state.json has no feishu-brief-reply skill capability")
    conn = next(
        (c for c in state.get("im", {}).get("connections", {}).values() if c.get("settings", {}).get("appId") == env["FEISHU_APP_ID"]),
        None,
    )
    if conn is None:
        raise AssertionError("state.json has no IM connection for the media_bot Feishu app")
    if conn.get("botId") != bot["id"]:
        raise AssertionError("media_bot IM connection is not bound to media_Bot")
    if not conn.get("enabled"):
        raise AssertionError("media_bot IM connection is disabled")
    paired_ids = {item.get("id") for item in conn.get("paired", [])}
    if env.get("FEISHU_MEDIA_USER_OPEN_ID") and env["FEISHU_MEDIA_USER_OPEN_ID"] not in paired_ids:
        raise AssertionError("TOM is not pre-paired on the media_bot IM connection")
    chat_id = env.get("FEISHU_MEDIA_CHAT_ID")
    if chat_id:
        chat = conn.get("chats", {}).get(chat_id)
        if not chat or chat.get("target", {}).get("botId") != bot["id"]:
            raise AssertionError("media_bot p2p chat is not bound to media_Bot")
    return {
        "state_path": str(state_path),
        "bot_id": bot["id"],
        "capabilities": list(bot.get("capabilities") or []),
        "feishu_brief_reply": {
            "attached": True,
            "instructions_reference": True,
            "skill_length": len(str(skill_item.get("content") or "")),
        },
        "im_connection_id": conn["id"],
        "paired": sorted(paired_ids),
        "chat_bound": bool(chat_id),
    }


def check_lark_profile() -> dict:
    proc = subprocess.run(
        ["lark-cli", "--profile", "media_bot", "whoami"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise AssertionError(f"lark-cli whoami failed: {proc.stderr.strip() or proc.stdout.strip()}")
    data = json.loads(proc.stdout)
    if data.get("tokenStatus") != "ready" or data.get("appId") != "cli_aba9e0fac1f81d0d":
        raise AssertionError(f"unexpected lark-cli media_bot profile: {data}")
    return {"profile": data.get("profile"), "appId": data.get("appId"), "tokenStatus": data.get("tokenStatus")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify the media_Bot integration chain end to end.")
    parser.add_argument("--env", default=str(ROOT / ".env"))
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--skip-live-run", action="store_true")
    args = parser.parse_args(argv)

    env = load_env(args.env)
    os.environ.setdefault("DS_BOT_API_TOKEN", env.get("DS_BOT_API_TOKEN", ""))
    os.environ.setdefault("DS_BOT_MEDIA_BOT_ID", env.get("DS_BOT_MEDIA_BOT_ID", ""))
    os.environ.setdefault("DS_BOT_API_ENDPOINT", env.get("DS_BOT_API_ENDPOINT", ""))
    report: dict = {"ok": False}
    try:
        config = load_config(args.env)
        report["health"] = DSBotClient(config).health()
        report["state"] = check_state(env)
        report["lark_cli"] = check_lark_profile()
        if args.skip_live_run:
            report["live_run"] = {"skipped": True}
        else:
            report["live_run"] = verify_live(args.env, timeout=args.timeout)
        report["ok"] = True
    except Exception as exc:  # noqa: BLE001
        report["error"] = str(exc)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
