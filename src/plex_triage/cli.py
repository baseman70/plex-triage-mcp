"""CLI wrapper around plex_triage: triage lists, run `init`, `doctor`, or print `mcp-config`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from plex_triage.config import DEFAULT_CONFIG_DIR, load_config
from plex_triage.engine import TriageEngine, parse_input_entries, render_markdown
from plex_triage.media_picker import (
    parse_release_entries,
    rank_media_releases,
    render_pick_markdown,
)
from plex_triage.models import OverseerrRequestInput
from plex_triage.setup_wizard import print_mcp_config_snippet, run_doctor, run_init_wizard
from plex_triage.sinks.reminders_macos import add_to_apple_reminders

SUBCOMMANDS = {"init", "doctor", "mcp-config", "triage", "pick"}


async def _run_triage(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    raw_text = args.input.read_text(encoding="utf-8") if args.input else sys.stdin.read()
    entries = parse_input_entries(raw_text, default_type=args.type)
    if not entries:
        print("No movie or TV titles provided.", file=sys.stderr)
        return 1

    async with TriageEngine(config) as engine:
        report = await engine.triage_batch(entries, country=args.country)

        action_logs: list[str] = []
        if args.add_plex_watchlist:
            if args.add_plex_watchlist == "streaming":
                targets = report.streaming
            elif args.add_plex_watchlist == "missing":
                targets = report.add_to_plex
            else:
                targets = [*report.streaming, *report.add_to_plex]

            by_key = {item.rating_key: item for item in targets if item.rating_key}
            wl_res = await engine.add_to_watchlist(list(by_key.keys()))
            for rk in wl_res.added:
                item = by_key[rk]
                yr = f" ({item.matched_year})" if item.matched_year else ""
                action_logs.append(f"✅ Plex Watchlist: **{item.matched_title}**{yr}")
            for fail in wl_res.failed:
                item = by_key.get(fail.rating_key)
                label = item.matched_title if item else fail.rating_key
                action_logs.append(f"⚠️ Plex Watchlist: **{label}** — {fail.error}")

        if args.request_overseerr:
            if not engine.overseerr_enabled:
                print(
                    "Error: --request-overseerr requires OVERSEERR_URL and OVERSEERR_API_KEY.",
                    file=sys.stderr,
                )
                return 1
            ov_targets = (
                report.add_to_plex
                if args.request_overseerr == "missing"
                else [*report.streaming, *report.add_to_plex]
            )
            req_inputs = [
                OverseerrRequestInput(
                    rating_key=item.rating_key,
                    media_type="tv" if item.media_type == "tv" else "movie",
                    is_4k=args.request_4k,
                )
                for item in ov_targets
                if item.rating_key
            ]
            by_key = {item.rating_key: item for item in ov_targets if item.rating_key}
            ov_res = await engine.request_in_overseerr(req_inputs)
            for out in ov_res.requested:
                item = by_key.get(out.identifier)
                label = item.matched_title if item else out.identifier
                action_logs.append(
                    f"✅ Overseerr: requested **{label}** (TMDB {out.tmdb_id}, request #{out.request_id})"
                )
            for out in ov_res.already_exists:
                item = by_key.get(out.identifier)
                label = item.matched_title if item else out.identifier
                action_logs.append(f"ℹ️ Overseerr: **{label}** already requested or available")
            for out in ov_res.failed:
                item = by_key.get(out.identifier)
                label = item.matched_title if item else out.identifier
                action_logs.append(f"⚠️ Overseerr: **{label}** — {out.error}")

        if args.add_reminders:
            if args.reminders_bucket == "streaming":
                targets = report.streaming
            elif args.reminders_bucket == "missing":
                targets = report.add_to_plex
            else:
                targets = [*report.streaming, *report.add_to_plex]

            for item in targets:
                yr = f" ({item.matched_year})" if item.matched_year else ""
                if item.bucket == "streaming":
                    svcs = ", ".join(s.name for s in item.subscribed_services)
                    link = next((s.url for s in item.subscribed_services if s.url), item.watch_url)
                    rem_title = f"{item.matched_title}{yr} — {svcs}"
                    rem_body = f"Watch on {svcs}\n{link}" if link else f"Watch on {svcs}"
                else:
                    rem_title = f"{item.matched_title}{yr} — Add to Plex"
                    rem_body = item.watch_url or "Not on subscribed streaming services"
                ok, msg = add_to_apple_reminders(args.add_reminders, rem_title, rem_body)
                icon = "✅" if ok else "⚠️"
                action_logs.append(
                    f"{icon} Reminders ({args.add_reminders}): **{rem_title}** ({msg})"
                )

    if args.format == "json":
        payload = report.model_dump()
        payload["actions"] = action_logs
        print(json.dumps(payload, indent=2))
    else:
        print(render_markdown(report, action_logs=action_logs))
    return 0


def _run_pick(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    raw_text = args.input.read_text(encoding="utf-8") if args.input else sys.stdin.read()
    entries = parse_release_entries(raw_text)
    if not entries:
        print("No media release entries provided.", file=sys.stderr)
        return 1

    report = rank_media_releases(
        entries,
        profile=config.hardware_profile,
        media_type=args.type,
        mode=args.mode,
        episodes=args.episodes,
        soft_max_gb=args.max_gb,
        av1_hw_decode=args.av1_hw_decode,
    )
    if args.format == "json":
        print(json.dumps(report.model_dump(), indent=2))
    else:
        print(render_pick_markdown(report))
    return 0


def _add_triage_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", "-i", type=Path, help="Input JSON or text file (defaults to stdin)")
    parser.add_argument("--config", "-c", type=Path, help="Optional YAML config path")
    parser.add_argument("--type", "-t", choices=["movie", "tv", "auto"], default="movie")
    parser.add_argument("--country", help="ISO 3166-1 country code override (e.g. US, GB, CA)")
    parser.add_argument("--format", "-f", choices=["markdown", "json"], default="markdown")
    parser.add_argument(
        "--add-plex-watchlist",
        choices=["streaming", "missing", "all"],
        help="Push matched titles to your Plex Universal Watchlist",
    )
    parser.add_argument(
        "--request-overseerr",
        choices=["missing", "all"],
        help="Submit 'Add to Plex' (or all non-owned) titles to Overseerr / Jellyseerr",
    )
    parser.add_argument(
        "--4k",
        dest="request_4k",
        action="store_true",
        help="Request 4K quality profile when using --request-overseerr",
    )
    parser.add_argument(
        "--add-reminders",
        metavar="LIST_NAME",
        help="macOS only: add matched titles to an Apple Reminders list",
    )
    parser.add_argument(
        "--reminders-bucket",
        choices=["streaming", "missing", "all"],
        default="streaming",
        help="Which bucket to export to Apple Reminders (default: streaming)",
    )


def main(argv: list[str] | None = None) -> None:
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    # Support bare piping: `cat movies.txt | plex-triage --format json`
    if not raw_argv or (raw_argv[0] not in SUBCOMMANDS and raw_argv[0] not in {"-h", "--help"}):
        raw_argv = ["triage", *raw_argv]

    parser = argparse.ArgumentParser(
        prog="plex-triage",
        description="Triage movie/TV lists against Plex & streaming subscriptions, or configure MCP clients.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_triage = sub.add_parser("triage", help="Triage titles from stdin or --input file")
    _add_triage_args(p_triage)

    p_init = sub.add_parser(
        "init",
        help="Interactive setup wizard (Plex PIN login, subscriptions, Overseerr, MCP client installer)",
    )
    p_init.add_argument(
        "--config-dir",
        type=Path,
        default=DEFAULT_CONFIG_DIR,
        help="Directory for config.yaml and plex.env (default: ~/.config/plex-triage)",
    )
    p_init.add_argument(
        "--install-client",
        choices=["claude", "cursor", "antigravity", "all"],
        help="Non-interactively install into a specific MCP client config",
    )
    p_init.add_argument(
        "--local-repo",
        type=Path,
        default=None,
        help="Use `uv run --directory <path>` in MCP client config (for local development)",
    )

    p_doctor = sub.add_parser("doctor", help="Verify config, permissions, Plex, Discover, and Overseerr")
    p_doctor.add_argument("--config", "-c", type=Path, help="Optional YAML config path")

    p_mcp = sub.add_parser("mcp-config", help="Print a copy-pasteable MCP client JSON snippet")
    p_mcp.add_argument("--config", "-c", type=Path, help="Path to config.yaml")
    p_mcp.add_argument("--local-repo", type=Path, default=None, help="Local checkout directory")

    p_pick = sub.add_parser(
        "pick",
        help="Rank video file encodes/releases against your Plex hardware profile",
    )
    p_pick.add_argument("--input", "-i", type=Path, help="Input JSON or text file (defaults to stdin)")
    p_pick.add_argument("--config", "-c", type=Path, help="Optional YAML config path")
    p_pick.add_argument("--type", "-t", choices=["auto", "movie", "tv", "episode"], default="auto")
    p_pick.add_argument(
        "--mode",
        "-m",
        choices=["home_theater", "shield", "household", "wan"],
        help="Client scoring mode (default from config: home_theater)",
    )
    p_pick.add_argument("--episodes", "-e", type=int, help="Episode count for TV season packs")
    p_pick.add_argument("--max-gb", type=float, help="Override soft storage cap in GiB")
    p_pick.add_argument(
        "--av1-hw-decode",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override whether your server/clients have hardware AV1 decode",
    )
    p_pick.add_argument("--format", "-f", choices=["markdown", "json"], default="markdown")

    args = parser.parse_args(raw_argv)

    if args.command == "init":
        raise SystemExit(
            asyncio.run(
                run_init_wizard(
                    config_dir=args.config_dir,
                    install_client=args.install_client,
                    use_local_repo=args.local_repo,
                )
            )
        )
    if args.command == "doctor":
        raise SystemExit(asyncio.run(run_doctor(args.config)))
    if args.command == "mcp-config":
        raise SystemExit(print_mcp_config_snippet(args.config, args.local_repo))
    if args.command == "pick":
        raise SystemExit(_run_pick(args))

    raise SystemExit(asyncio.run(_run_triage(args)))


if __name__ == "__main__":
    main()
