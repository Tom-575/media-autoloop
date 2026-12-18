"""End-to-end probe for Feishu/DSBOT -> media_Bot -> cli-anything-easel -> Easel.

Stages:
  base    DSBOT health, media_Bot state binding, lark-cli profile
  cli     media_Bot actually executes cli-anything-easel and reports skills_count
  feishu  media_Bot live message round trip (DSBOT_EASEL_MEDIA_OK)
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from media_op.dsbot_bridge import DSBotClient, load_config, run_output_text, verify_live  # noqa: E402
from media_op.easel_cli import EaselCliError, run_cli  # noqa: E402
from media_op.easel_login import build_text_card  # noqa: E402
from media_op.feishu_card import FeishuClient, load_env  # noqa: E402
from verify_media_bot_chain import check_lark_profile, check_state  # noqa: E402

CLI_NAME = "cli-anything-easel"
FALLBACK_CLI_PATHS = (
    Path(r"E:\project\OPC\ai_media\services\easel\.venv\Scripts\cli-anything-easel.exe"),
    Path.home() / ".local" / "bin" / "cli-anything-easel.exe",
)
CLI_LATENCY_LIMIT_SECONDS = 10.0
DSBOT_TURN_LIMIT_SECONDS = 180.0
STAGES = ("base", "cli", "feishu", "content", "m5")


def resolve_cli_command() -> list[str]:
    found = shutil.which(CLI_NAME)
    if found:
        return [found]
    for candidate in FALLBACK_CLI_PATHS:
        if candidate.is_file():
            return [str(candidate)]
    raise FileNotFoundError(CLI_NAME + " not found on PATH or fallback locations")


def run_cli_status(*, runs: int = 3, timeout: float = 30.0) -> dict[str, Any]:
    """Run cli-anything-easel system status repeatedly and return timing plus parsed JSON."""
    command = resolve_cli_command() + ["--json", "system", "status"]
    timings: list[float] = []
    payload: dict[str, Any] = {}
    for _ in range(max(1, runs)):
        started = time.perf_counter()
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        elapsed = time.perf_counter() - started
        timings.append(round(elapsed, 3))
        if proc.returncode != 0:
            raise RuntimeError(f"CLI status failed ({proc.returncode}): {(proc.stderr or proc.stdout).strip()[:500]}")
        try:
            payload = json.loads(proc.stdout)
        except ValueError as exc:
            raise RuntimeError(f"CLI status returned non-JSON: {proc.stdout[:300]}") from exc
    ordered = sorted(timings)
    median = ordered[len(ordered) // 2]
    return {
        "command": command,
        "timings_seconds": timings,
        "median_seconds": median,
        "status": payload,
        "skills_count": payload.get("skills_count"),
        "gateway": payload.get("gateway"),
    }


def parse_skill_count(text: str, expected: int) -> tuple[bool, int | None]:
    """Extract the reported skills_count and check whether it matches expected."""
    numbers = [int(value) for value in re.findall(r"(?<!\d)(\d{1,6})(?!\d)", text or "")]
    if expected in numbers:
        return True, expected
    return False, numbers[0] if numbers else None


def run_dsbot_cli_probe(env_path: str | Path, *, timeout: float = 180.0) -> dict[str, Any]:
    """Ask media_Bot to execute the CLI and report skills_count."""
    local = run_cli_status(runs=1)
    expected = local["skills_count"]
    if not isinstance(expected, int):
        raise RuntimeError("CLI status did not include an integer skills_count")
    client = DSBotClient(load_config(env_path))
    key = f"e2e-cli-probe-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    prompt = (
        f"请在你的工作目录执行命令 `{CLI_NAME} --json system status`，"
        "读取 JSON 字段 skills_count，然后只回复这一个整数，不要解释。"
    )
    started = time.perf_counter()
    run = client.notify_media_bot(
        prompt,
        idempotency_key=key,
        title="media_operation E2E CLI 探针",
        wait=True,
        timeout=timeout,
    )
    elapsed = round(time.perf_counter() - started, 3)
    output = run_output_text(run)
    matched, reported = parse_skill_count(output, expected)
    return {
        "expected_skills_count": expected,
        "reported_skills_count": reported,
        "matched": matched,
        "run_id": run.get("runId"),
        "status": run.get("status"),
        "elapsed_seconds": elapsed,
        "output_text": output,
        "ok": run.get("status") == "completed" and matched,
    }


def run_cli_probe(env_path: str | Path, *, timeout: float = 180.0) -> dict[str, Any]:
    local = run_cli_status(runs=3)
    bot = run_dsbot_cli_probe(env_path, timeout=timeout)
    ok = (
        isinstance(local.get("skills_count"), int)
        and local["median_seconds"] <= CLI_LATENCY_LIMIT_SECONDS
        and bot["ok"]
        and bot["elapsed_seconds"] <= DSBOT_TURN_LIMIT_SECONDS
    )
    return {
        "local": local,
        "dsbot": bot,
        "thresholds": {
            "cli_median_limit_seconds": CLI_LATENCY_LIMIT_SECONDS,
            "dsbot_turn_limit_seconds": DSBOT_TURN_LIMIT_SECONDS,
        },
        "ok": ok,
    }


def run_feishu_probe(env_path: str | Path, *, timeout: float = 180.0) -> dict[str, Any]:
    result = verify_live(env_path, timeout=timeout)
    return {"ok": bool(result.get("ok")), "live_run": result}


def run_base_checks(env: dict[str, str]) -> dict[str, Any]:
    config = load_config(ROOT / ".env")
    return {
        "health": DSBotClient(config).health(),
        "state": check_state(env),
        "lark_cli": check_lark_profile(),
    }


def _extract_json_object(text: str) -> dict[str, Any] | None:
    text = (text or "").strip()
    try:
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else None
    except ValueError:
        pass
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        loaded = json.loads(match.group(0))
        return loaded if isinstance(loaded, dict) else None
    except ValueError:
        return None


def _extract_create_text(result: Any) -> str:
    if isinstance(result, dict):
        inner = result.get("result")
        if isinstance(inner, dict):
            for key in ("response", "text", "content"):
                value = inner.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        for key in ("response", "text", "content"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return json.dumps(result, ensure_ascii=False)


def _extract_check_result(result: Any, fallback_text: str = "") -> dict[str, Any]:
    parsed: dict[str, Any] | None = None
    if isinstance(result, dict):
        if isinstance(result.get("passed"), bool) or isinstance(result.get("pass"), bool):
            parsed = result
        else:
            inner = result.get("result")
            if isinstance(inner, dict):
                response = inner.get("response") or inner.get("text") or ""
                if isinstance(response, str):
                    parsed = _extract_json_object(response)
        if parsed is None:
            for key in ("response", "text"):
                value = result.get(key)
                if isinstance(value, str):
                    parsed = _extract_json_object(value)
                    if parsed is not None:
                        break
    if parsed is None:
        parsed = _extract_json_object(fallback_text)
    if parsed is None:
        return {"passed": False, "issues": ["unparseable check output"], "summary": fallback_text[:500]}
    passed = parsed.get("pass", parsed.get("passed"))
    issues = parsed.get("issues") if isinstance(parsed.get("issues"), list) else []
    return {
        "passed": bool(passed) if isinstance(passed, bool) else False,
        "issues": [str(item) for item in issues],
        "summary": str(parsed.get("summary") or ""),
    }


def _item_id(result: Any) -> str:
    if isinstance(result, dict):
        return str(result.get("id") or result.get("iid") or result.get("sid") or "")
    if isinstance(result, list) and result and isinstance(result[0], dict):
        return str(result[0].get("id") or "")
    return ""


def _send_content_summary(
    env_path: str | Path,
    env: dict[str, str],
    *,
    marker: str,
    schedule: Any,
    draft_text: str,
    check_result: dict[str, Any],
) -> str:
    app_id = env.get("FEISHU_APP_ID", "")
    app_secret = env.get("FEISHU_APP_SECRET", "")
    receive_id = env.get("FEISHU_MEDIA_CHAT_ID", "") or env.get("FEISHU_RECEIVE_ID", "")
    if not (app_id and app_secret and receive_id):
        raise RuntimeError("Feishu credentials or target chat are missing")
    receive_type = "chat_id" if env.get("FEISHU_MEDIA_CHAT_ID") else env.get("FEISHU_RECEIVE_ID_TYPE", "chat_id")
    schedule_text = json.dumps(schedule, ensure_ascii=False)[:400] if not isinstance(schedule, str) else schedule
    content = (
        f"**标记**：{marker}\n"
        f"**排期**：{schedule_text}\n"
        f"**质检**：{'通过' if check_result.get('passed') else '未通过'} "
        f"{check_result.get('summary', '')}\n\n"
        f"**文案草稿**\n{draft_text[:1200]}"
    )
    client = FeishuClient(app_id, app_secret)
    card = build_text_card(f"选题与文案草稿 · {marker}", content)
    return str(client.send_card(receive_id, receive_type, card, uuid=f"mvp-p2-{marker}-{int(time.time())}"))


def run_content_flow(
    env_path: str | Path,
    *,
    env: dict[str, str],
    artifact_dir: Path,
    timeout: float = 180.0,
    notify_feishu: bool = False,
    cleanup: bool = True,
) -> dict[str, Any]:
    """Golden path: reference -> idea -> schedule -> copy draft -> quality check -> Feishu summary."""
    artifact_dir.mkdir(parents=True, exist_ok=True)
    marker = "mvp-p2-" + time.strftime("%Y%m%d-%H%M%S")
    report: dict[str, Any] = {"marker": marker, "fallbacks": [], "cleanup": []}
    reference = run_cli(["references", "add", "--text", "AI 时代普通人的野心：参考素材", "--tag", marker, "--note", marker])
    idea = run_cli([
        "ideas", "add",
        "--title", f"{marker} AI时代普通人的野心",
        "--note", marker,
        "--source", "mvp-p2",
    ])
    schedule_date = (dt.date.today() + dt.timedelta(days=2)).isoformat()
    schedule = run_cli([
        "schedule", "add",
        "--title", f"{marker} B站口播",
        "--date", schedule_date,
        "--platform", "bilibili",
        "--status", "idea",
        "--note", marker,
    ])
    item_id = _item_id(idea)
    schedule_id = _item_id(schedule)
    report.update({
        "reference": reference,
        "idea": idea,
        "schedule": schedule,
        "idea_id": item_id,
        "schedule_id": schedule_id,
    })
    schedule_list = run_cli(["schedule", "list"])
    report["schedule_listed"] = marker in json.dumps(schedule_list, ensure_ascii=False)

    brief = "为B站写一条30秒短视频口播文案，主题：AI时代普通人的野心。要求口语化、有钩子、结尾引导关注。只输出文案正文。"
    draft_text = ""
    try:
        create_result = run_cli([
            "content", "create", "--type", "copy", "--brief", brief,
            "--platform", "bilibili", "--persona", "kivi_ai", "--wait",
        ], timeout=timeout)
        draft_text = _extract_create_text(create_result)
        report["content_create"] = {"mode": "native_skill", "job": create_result.get("job") if isinstance(create_result, dict) else None}
    except EaselCliError as exc:
        if not any(token in str(exc) for token in ("API 直连模式", "409")):
            raise
        report["fallbacks"].append("content_create:api_direct_chat")
        chat = run_cli([
            "chat", "send", "--message", brief, "--persona", "kivi_ai", "--wait",
        ], timeout=timeout)
        draft_text = _extract_create_text(chat)
        report["content_create"] = {"mode": "chat_fallback", "job": chat.get("job") if isinstance(chat, dict) else None}
    if not draft_text.strip():
        raise RuntimeError("content draft is empty")
    draft_path = artifact_dir / "draft.md"
    draft_path.write_text(draft_text, encoding="utf-8")
    report["draft"] = {"path": str(draft_path), "chars": len(draft_text), "preview": draft_text[:500]}

    check_result: dict[str, Any]
    try:
        check_raw = run_cli([
            "content", "check", str(draft_path), "--kind", "quality", "--persona", "kivi_ai", "--wait",
        ], timeout=timeout)
        check_result = _extract_check_result(check_raw)
        if not check_result.get("summary") and not check_result.get("issues"):
            check_result["passed"] = bool(isinstance(check_raw, dict) and check_raw.get("job", {}).get("status") == "succeeded")
        report["content_check"] = {"mode": "native_skill", "job": check_raw.get("job") if isinstance(check_raw, dict) else None}
    except EaselCliError as exc:
        if not any(token in str(exc) for token in ("API 直连模式", "409")):
            raise
        report["fallbacks"].append("content_check:api_direct_chat")
        check_prompt = (
            "你是内容质检员。检查下面的文案是否满足：1) 与主题一致 2) 口播自然 3) 无违规承诺。"
            "只输出 JSON：{\"pass\": true 或 false, \"issues\": [\"...\"], \"summary\": \"...\"}\n\n文案：\n"
            + draft_text
        )
        check_chat = run_cli([
            "chat", "send", "--message", check_prompt, "--persona", "kivi_ai", "--wait",
        ], timeout=timeout)
        check_text = _extract_create_text(check_chat)
        check_result = _extract_check_result(check_chat, check_text)
        report["content_check"] = {"mode": "chat_fallback", "job": check_chat.get("job") if isinstance(check_chat, dict) else None}
    report["check"] = check_result
    if notify_feishu:
        message_id = _send_content_summary(
            env_path, env, marker=marker, schedule=schedule, draft_text=draft_text, check_result=check_result,
        )
        report["feishu_notify"] = {"sent": True, "message_id": message_id}
    else:
        report["feishu_notify"] = {"sent": False, "reason": "disabled"}

    if cleanup:
        for kind, target_id in (("ideas", item_id), ("schedule", schedule_id)):
            if not target_id:
                report["cleanup"].append({"kind": kind, "id": "", "ok": False, "error": "missing id"})
                continue
            try:
                if kind == "ideas":
                    run_cli(["ideas", "delete", target_id, "--yes"])
                else:
                    run_cli(["schedule", "delete", target_id, "--yes"])
                report["cleanup"].append({"kind": kind, "id": target_id, "ok": True})
            except Exception as exc:  # noqa: BLE001
                report["cleanup"].append({"kind": kind, "id": target_id, "ok": False, "error": str(exc)})
        report["cleanup"].append({"kind": "reference", "id": str(reference.get("id", "")), "ok": True, "kept": True})

    report["ok"] = (
        bool(draft_path.is_file())
        and bool(report.get("schedule_listed"))
        and bool(check_result.get("passed"))
        and (not notify_feishu or bool(report.get("feishu_notify", {}).get("sent")))
    )
    return report


def _send_m5_summary(env: dict[str, str], *, marker: str, analytics: dict[str, Any], verification: dict[str, Any], report_text: str) -> str:
    app_id = env.get("FEISHU_APP_ID", "")
    app_secret = env.get("FEISHU_APP_SECRET", "")
    receive_id = env.get("FEISHU_MEDIA_CHAT_ID", "") or env.get("FEISHU_RECEIVE_ID", "")
    if not (app_id and app_secret and receive_id):
        raise RuntimeError("Feishu credentials or target chat are missing")
    receive_type = "chat_id" if env.get("FEISHU_MEDIA_CHAT_ID") else env.get("FEISHU_RECEIVE_ID_TYPE", "chat_id")
    content = (
        f"**标记**：{marker}\n"
        f"**B站数据**：粉丝 {analytics.get('followers')}，关注 {analytics.get('following')}，作品 {analytics.get('posts')}\n"
        f"**迭代验证**：{verification.get('status')}，对比指标 {verification.get('compared_metrics')}\n\n"
        f"**复盘摘要**\n{report_text[:1500]}"
    )
    client = FeishuClient(app_id, app_secret)
    return str(client.send_card(receive_id, receive_type, build_text_card(f"复盘与迭代验证 · {marker}", content), uuid=f"mvp-m5-{marker}-{int(time.time())}"))


def run_m5_flow(
    env_path: str | Path,
    *,
    env: dict[str, str],
    artifact_dir: Path,
    timeout: float = 180.0,
    notify_feishu: bool = False,
    sleep: float = 1.1,
) -> dict[str, Any]:
    """Retrospective + iteration snapshot verification with API-direct fallback."""
    artifact_dir.mkdir(parents=True, exist_ok=True)
    marker = "mvp-m5-" + time.strftime("%Y%m%d-%H%M%S")
    report: dict[str, Any] = {"marker": marker, "fallbacks": [], "ok": False}
    platforms = run_cli(["analytics", "platforms"])
    bilibili = next((p for p in platforms if isinstance(p, dict) and p.get("platform") == "bilibili"), None) if isinstance(platforms, list) else None
    if not bilibili or not bilibili.get("loggedIn"):
        raise RuntimeError("bilibili analytics account is not logged in")
    analytics = run_cli(["analytics", "fetch", "bilibili"], timeout=timeout)
    if not isinstance(analytics, dict):
        analytics = {}
    analytics_path = artifact_dir / "analytics.json"
    analytics_path.write_text(json.dumps(analytics, ensure_ascii=False, indent=2), encoding="utf-8")
    report["analytics"] = {
        "path": str(analytics_path),
        "nickname": analytics.get("nickname"),
        "followers": analytics.get("followers"),
        "following": analytics.get("following"),
        "posts": analytics.get("posts"),
        "loggedIn": analytics.get("loggedIn"),
    }
    before = run_cli(["analytics", "snapshot", "bilibili", "--data-file", str(analytics_path)])
    before_path = str(before.get("path", "")) if isinstance(before, dict) else ""
    time.sleep(sleep)
    iteration = run_cli(["iterations", "snapshot", "--label", f"mvp-baseline-{marker}"])
    if not isinstance(iteration, dict):
        iteration = {}
    iter_id = str(iteration.get("id") or "")
    if not iter_id:
        rows = run_cli(["iterations", "list"])
        if isinstance(rows, list):
            match = next((row for row in rows if isinstance(row, dict) and row.get("label") == f"mvp-baseline-{marker}"), None)
            iter_id = str(match.get("id", "")) if match else ""
    if not iter_id:
        raise RuntimeError("iterations snapshot did not return an id")
    report["iteration"] = {"id": iter_id, "label": iteration.get("label") or f"mvp-baseline-{marker}", "file_count": len(iteration.get("files") or [])}
    time.sleep(sleep)
    after = run_cli(["analytics", "snapshot", "bilibili", "--data-file", str(analytics_path)])
    after_path = str(after.get("path", "")) if isinstance(after, dict) else ""
    if after_path and after_path == before_path:
        time.sleep(sleep + 0.2)
        after = run_cli(["analytics", "snapshot", "bilibili", "--data-file", str(analytics_path)])
        after_path = str(after.get("path", "")) if isinstance(after, dict) else ""
    verify = run_cli(["iterations", "verify", iter_id])
    if not isinstance(verify, dict):
        verify = {}
    if verify.get("status") == "insufficient_data":
        time.sleep(sleep + 0.2)
        verify = run_cli(["iterations", "verify", iter_id])
        if not isinstance(verify, dict):
            verify = {}
    report["snapshots"] = {"before": before_path, "after": after_path}
    report["verification"] = {
        "status": verify.get("status"),
        "compared_metrics": verify.get("compared_metrics"),
        "deltas_count": len(verify.get("deltas") or []),
    }
    verify_ok = verify.get("status") == "compared" and int(verify.get("compared_metrics") or 0) > 0

    summary = json.dumps(analytics, ensure_ascii=False)[:2500]
    try:
        retro_raw = run_cli(["retro", "report", "--period", "month", "--platform", "bilibili", "--wait"], timeout=timeout)
        report_text = _extract_create_text(retro_raw)
        report["retro"] = {"mode": "native_skill", "job": retro_raw.get("job") if isinstance(retro_raw, dict) else None}
    except EaselCliError as exc:
        if not any(token in str(exc) for token in ("API 直连模式", "409")):
            raise
        report["fallbacks"].append("retro_report:api_direct_chat")
        prompt = (
            "你是自媒体运营复盘助手。请根据下面的 B站账号数据生成一份中文月度复盘报告，"
            "包含数据摘要、主要问题、下一轮内容方向与流程迭代建议。\n\n账号数据：\n" + summary
        )
        chat = run_cli(["chat", "send", "--message", prompt, "--persona", "kivi_ai", "--wait"], timeout=timeout)
        report_text = _extract_create_text(chat)
        report["retro"] = {"mode": "chat_fallback", "job": chat.get("job") if isinstance(chat, dict) else None}
    if not report_text.strip():
        raise RuntimeError("retrospective report is empty")
    report_path = artifact_dir / "retro-report.md"
    report_path.write_text(report_text, encoding="utf-8")
    report["report"] = {"path": str(report_path), "chars": len(report_text), "preview": report_text[:500]}
    if notify_feishu:
        message_id = _send_m5_summary(env, marker=marker, analytics=analytics, verification=report["verification"], report_text=report_text)
        report["feishu_notify"] = {"sent": True, "message_id": message_id}
    else:
        report["feishu_notify"] = {"sent": False, "reason": "disabled"}
    report["ok"] = bool(report_text.strip()) and verify_ok and (not notify_feishu or bool(report["feishu_notify"].get("sent")))
    return report


def _default_report_dir() -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return ROOT / "test-artifacts" / "harvest" / "mvp-acceptance" / stamp


def write_report(report: dict[str, Any], report_dir: Path) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    target = report_dir / "report.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify the Feishu <-> DSBOT media_Bot <-> Easel CLI chain.")
    parser.add_argument("--env", default=str(ROOT / ".env"))
    parser.add_argument("--stage", choices=("all", *STAGES), default="all")
    parser.add_argument("--timeout", type=float, default=DSBOT_TURN_LIMIT_SECONDS)
    parser.add_argument("--report-dir", default=None, help="Directory for report.json (default under test-artifacts/harvest/mvp-acceptance).")
    parser.add_argument("--no-feishu", action="store_true", help="Skip sending the content draft summary card to Feishu.")
    args = parser.parse_args(argv)

    env = load_env(args.env)
    os.environ.setdefault("DS_BOT_API_TOKEN", env.get("DS_BOT_API_TOKEN", ""))
    os.environ.setdefault("DS_BOT_MEDIA_BOT_ID", env.get("DS_BOT_MEDIA_BOT_ID", ""))
    os.environ.setdefault("DS_BOT_API_ENDPOINT", env.get("DS_BOT_API_ENDPOINT", ""))
    selected = list(STAGES) if args.stage == "all" else [args.stage]
    report_dir = Path(args.report_dir) if args.report_dir else _default_report_dir()
    report: dict[str, Any] = {"stage": args.stage, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "ok": False}
    try:
        if any(stage in selected for stage in ("base", "cli", "feishu", "content", "m5")):
            report["base"] = run_base_checks(env)
        if "cli" in selected:
            report["cli"] = run_cli_probe(args.env, timeout=args.timeout)
        if "feishu" in selected:
            report["feishu"] = run_feishu_probe(args.env, timeout=args.timeout)
        if "content" in selected:
            report["content"] = run_content_flow(
                args.env,
                env=env,
                artifact_dir=report_dir / "content",
                timeout=args.timeout,
                notify_feishu=not args.no_feishu,
            )
        if "m5" in selected:
            report["m5"] = run_m5_flow(
                args.env,
                env=env,
                artifact_dir=report_dir / "m5",
                timeout=args.timeout,
                notify_feishu=not args.no_feishu,
            )
        checks = [True]
        if "cli" in selected:
            checks.append(bool(report["cli"]["ok"]))
        if "feishu" in selected:
            checks.append(bool(report["feishu"]["ok"]))
        if "content" in selected:
            checks.append(bool(report["content"]["ok"]))
        if "m5" in selected:
            checks.append(bool(report["m5"]["ok"]))
        report["ok"] = all(checks)
    except Exception as exc:  # noqa: BLE001
        report["error"] = str(exc)
    report["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")

    report["report_path"] = str(write_report(report, report_dir))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
