"""
Discord push sender for Quantum RSS Radar.

Mirrors the feed-digest email engine (``src/digest_engine.py``): feeds sharing
an ``update_frequency`` are merged into ONE Discord message; each recommended
paper becomes one rich embed card.

Discord API limits enforced here:

  * one message  -> at most 10 embeds
  * one message  -> at most 6000 characters across all embeds
  * embed title  -> at most 256 characters
  * embed desc   -> at most 4096 characters
  * webhook      -> 30 requests / minute  (we sleep between messages)

Fail-soft by design: any network/HTTP error is logged and returned as ``False``.
The pipeline must never abort because Discord is unreachable.

Dry run (no webhook needed, prints the exact JSON Discord would receive):

    python -m src.push_sender --dry-run --demo

Copyright (c) 2026 Yizheng Zhen
Licensed under the MIT License
"""

from __future__ import annotations

import argparse
import http.client
import json
import logging
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from typing import Any

from . import history
from .digest_engine import (
    _FREQUENCY_LABEL,
    DEFAULT_PUBLIC_WEBSITE_URL,
    feed_is_due,
    select_feed_records,
)
from .email_sender import _resolve_feed_config
from .models import Config, FeedConfig, SourceConfig, UpdateFrequency

logger = logging.getLogger(__name__)

# ── Discord limits (keep in sync with the docs) ─────────────
MAX_EMBEDS_PER_MESSAGE = 10
MAX_EMBED_CHARS = 6000  # sum of title + description + fields + footer
MAX_CONTENT_CHARS = 2000  # the plain `content` string
MAX_TITLE_CHARS = 256
MAX_AUTHOR_CHARS = 256
MAX_DESC_CHARS = 380  # keeps ~10 cards inside the 6000-char budget
MAX_FOOTER_CHARS = 128
POST_INTERVAL_SECONDS = 1.5  # 30 req/min budget -> stay far below it

_FALLBACK_COLOR = 0x757575


# ── Small helpers ───────────────────────────────────────────


def _truncate(text: str, limit: int) -> str:
    """Hard-truncate `text` to `limit` characters, appending an ellipsis."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _hex_to_int(color: str | None) -> int:
    """'#4A90E2' -> 0x4A90E2 ; falls back to grey on anything unexpected."""
    if not color:
        return _FALLBACK_COLOR
    try:
        return int(str(color).lstrip("#"), 16) & 0xFFFFFF
    except (TypeError, ValueError):
        return _FALLBACK_COLOR


def _embed_chars(embed: dict[str, Any]) -> int:
    """Characters this embed counts toward the 6000-char message budget."""
    total = len(embed.get("title", "")) + len(embed.get("description", ""))
    total += len((embed.get("author") or {}).get("name", ""))
    total += len((embed.get("footer") or {}).get("text", ""))
    for field in embed.get("fields") or []:
        total += len(field.get("name", "")) + len(field.get("value", ""))
    return total


def _chunk_embeds(embeds: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split embeds into messages respecting the 10-embed / 6000-char limits."""
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_chars = 0

    for embed in embeds:
        size = _embed_chars(embed)
        if current and (
            len(current) >= MAX_EMBEDS_PER_MESSAGE
            or current_chars + size > MAX_EMBED_CHARS
        ):
            groups.append(current)
            current, current_chars = [], 0
        current.append(embed)
        current_chars += size

    if current:
        groups.append(current)
    return groups


# ── Card rendering ──────────────────────────────────────────


def _paper_embed(
    paper: Any,
    analysis: Any,
    rank: int,
    sources: dict[str, SourceConfig] | None = None,
    feed_configs: dict[str, FeedConfig] | None = None,
) -> dict[str, Any]:
    """One paper -> one Discord embed card."""
    src_display, src_color = _resolve_feed_config(
        paper, sources or {}, feed_configs or {}
    )

    authors = ", ".join(paper.authors[:3])
    if len(paper.authors) > 3:
        authors += " et al."

    tldr = analysis.tldr or (paper.abstract or "")
    description = _truncate(tldr, MAX_DESC_CHARS)
    if authors:
        description += f"\n\n_{_truncate(authors, 160)}_"

    direction = analysis.direction or "General / Other"

    return {
        "title": _truncate(f"{rank}. {paper.title}", MAX_TITLE_CHARS),
        "url": paper.link,
        "color": _hex_to_int(src_color),
        "author": {"name": _truncate(f"{src_display} · {direction}", MAX_AUTHOR_CHARS)},
        "description": description,
        "footer": {
            "text": _truncate(
                f"Score {analysis.relevance_score:.1f}/10", MAX_FOOTER_CHARS
            )
        },
    }


def build_feed_pushes(
    group_label: str,
    sections: list[tuple[FeedConfig, list[tuple]]],
    sources: dict[str, SourceConfig] | None = None,
    feed_configs: dict[str, FeedConfig] | None = None,
    today: date | None = None,
    website: str = "",
) -> list[dict[str, Any]]:
    """Render one digest group into ready-to-POST Discord payloads."""
    today = today or datetime.now().date()

    embeds: list[dict[str, Any]] = []
    total = 0
    for _feed, pairs in sections:
        for i, (paper, analysis) in enumerate(pairs, 1):
            embeds.append(_paper_embed(paper, analysis, i, sources, feed_configs))
            total += 1

    if not embeds:
        return []

    header = (
        f"🔬 **Quantum RSS Radar — {group_label} Digest** · "
        f"{today:%Y-%m-%d} · {total} papers"
    )

    payloads: list[dict[str, Any]] = []
    chunks = _chunk_embeds(embeds)
    for idx, chunk in enumerate(chunks, 1):
        content = header
        if len(chunks) > 1:
            content += f" · part {idx}/{len(chunks)}"
        if website:
            content += f"\n{website}"

        payloads.append(
            {
                "content": _truncate(content, MAX_CONTENT_CHARS),
                "embeds": chunk,
                # Paper titles come from RSS and are untrusted: never let a
                # title trigger @everyone / role pings.
                "allowed_mentions": {"parse": []},
            }
        )

    return payloads


# ── Transport ───────────────────────────────────────────────


def _retry_after(exc: urllib.error.HTTPError) -> float:
    """Seconds to wait from a Discord 429 response body."""
    try:
        body = exc.read().decode("utf-8", "replace")
        return float(json.loads(body).get("retry_after", 2.0))
    except (ValueError, TypeError, AttributeError, OSError):
        return 2.0


def _post(
    webhook_url: str,
    payload: dict[str, Any],
    timeout: int = 20,
    dry_run: bool = False,
) -> bool:
    """POST one payload to the webhook. Never raises."""
    if dry_run:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return True

    if not webhook_url:
        logger.error("Discord webhook URL is empty — set DISCORD_WEBHOOK_URL")
        return False
    if not webhook_url.startswith(("https://", "http://")):
        logger.error("DISCORD_WEBHOOK_URL must be an http(s) URL")
        return False

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        webhook_url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": (
                "QuantumRSSRadar/1.0 "
                "(+https://github.com/YizhengZhen/quantum-rss-radar)"
            ),
        },
    )

    for attempt in (1, 2):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                status = getattr(response, "status", 204)
                if 200 <= status < 300:
                    logger.info(f"Discord push OK (HTTP {status})")
                    return True
                logger.error(f"Discord push unexpected HTTP {status}")
                return False
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt == 1:
                delay = _retry_after(exc)
                logger.warning(f"Discord rate-limited — retrying in {delay:.1f}s")
                time.sleep(delay)
                continue
            logger.error(f"Discord push failed: HTTP {exc.code}")
            return False
        except (OSError, ValueError, http.client.HTTPException) as exc:
            # URLError, DNS failure, TLS error, timeout, protocol error …
            logger.error(f"Discord push failed: {type(exc).__name__}: {exc}")
            return False

    return False


# ── Orchestrated sending ────────────────────────────────────


def push_feed_digests(
    config_dir: str = "config",
    config: Config | None = None,
    sources: dict[str, SourceConfig] | None = None,
    feed_configs: dict[str, FeedConfig] | None = None,
    archive_dir: str | None = None,
    today: date | None = None,
    dry_run: bool = False,
) -> dict[str, bool]:
    """Push one Discord digest per frequency group due today.

    Returns:
        {update_frequency_value: pushed_ok}
    """
    if config is None:
        from .config_loader import load_config

        config = load_config()

    # Dry run is allowed even when the channel is switched off, so the payload
    # can be inspected locally before PUSH_ENABLED is turned on in CI.
    if not getattr(config, "_push_enabled", False) and not dry_run:
        logger.info("Discord push disabled — skipping feed pushes")
        return {}

    webhook_url = getattr(config, "_discord_webhook_url", "") or ""

    feeds = list((feed_configs or {}).values())
    if not feeds:
        from .config_loader import load_feeds

        feeds = load_feeds(config_dir)

    groups: dict[UpdateFrequency, list[FeedConfig]] = {}
    for feed in feeds:
        groups.setdefault(feed.update_frequency, []).append(feed)

    archive_dir = archive_dir or config.archive_dir
    records = history.load_jsonl_archive(archive_dir)
    today = today or datetime.now().date()

    results: dict[str, bool] = {}

    for freq, group_feeds in groups.items():
        if not feed_is_due(group_feeds[0], today):
            logger.info(f"[{freq.value}] not scheduled for {today} — skipping")
            continue

        sections: list[tuple[FeedConfig, list[tuple]]] = []
        for feed in group_feeds:
            selected = select_feed_records(records, feed, today)
            pairs = history.records_to_pairs(selected)
            if pairs:
                sections.append((feed, pairs))

        if not sections:
            logger.warning(f"[{freq.value}] due but no papers matched — skipping")
            results[freq.value] = False
            continue

        label = _FREQUENCY_LABEL[freq]
        payloads = build_feed_pushes(
            label,
            sections,
            sources or {},
            feed_configs or {},
            today,
            getattr(config, "_public_website_url", "") or DEFAULT_PUBLIC_WEBSITE_URL,
        )

        ok = True
        for idx, payload in enumerate(payloads):
            if idx:
                time.sleep(POST_INTERVAL_SECONDS)
            ok = _post(webhook_url, payload, dry_run=dry_run) and ok

        papers = sum(len(pairs) for _feed, pairs in sections)
        logger.info(
            f"[{freq.value}] Discord '{label} Digest' ok={ok} "
            f"({papers} papers, {len(payloads)} message(s))"
        )
        results[freq.value] = ok

    return results


# ── CLI ─────────────────────────────────────────────────────


def _demo_sections(today: date, count: int = 3) -> list[tuple[FeedConfig, list[tuple]]]:
    """Fabricated papers so `--dry-run --demo` always renders something."""
    from .models import Paper, PaperAnalysis, PaperSource

    def make(idx: int, title: str, score: float, direction: str) -> tuple:
        paper = Paper(
            id=f"demo-{idx}",
            title=title,
            authors=["A. Author", "B. Author", "C. Author", "D. Author"],
            abstract="Synthetic abstract used only by the dry-run demo.",
            link=f"https://arxiv.org/abs/0000.0000{idx}",
            published=datetime.now(),
            source=PaperSource.ARXIV,
            feed_name="arXiv Physics",
        )
        analysis = PaperAnalysis(
            paper_id=paper.id,
            relevance_score=score,
            recommendation=True,
            summary={"tldr": "Demonstration of the Discord card layout."},
            keywords=["demo"],
            direction=direction,
        )
        return (paper, analysis)

    feed = FeedConfig(
        name="arXiv Physics",
        url="https://export.arxiv.org/rss/physics",
        source=PaperSource.ARXIV,
        display_name="arXiv",
        color="#B31B1B",
        max_items=5,
        min_score=6.0,
        update_frequency=UpdateFrequency.WEEKDAY,
    )
    titles = [
        ("Quantum error mitigation on a 1000-qubit processor", 9.2, "量子计算"),
        (
            "Entanglement distribution over deployed fibre at metro scale",
            8.4,
            "量子网络",
        ),
        ("A tabletop bound on exotic spin-dependent interactions", 7.1, "精密测量"),
    ]
    pairs = []
    for i in range(count):
        title, score, direction = titles[i % len(titles)]
        pairs.append(make(i + 1, f"{title} (sample {i + 1})", score, direction))
    return [(feed, pairs)]


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
    )
    try:  # Windows consoles default to cp936; emoji would crash the dry run
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError) as exc:
        logger.debug(f"Could not switch stdout to UTF-8: {exc}")

    parser = argparse.ArgumentParser(
        description="Discord push sender (dry-run friendly)"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print payloads, send nothing"
    )
    parser.add_argument(
        "--demo", action="store_true", help="use fabricated sample papers"
    )
    parser.add_argument(
        "--demo-count", type=int, default=3, help="how many sample papers (with --demo)"
    )
    parser.add_argument(
        "--group", default="", help="only render this frequency (e.g. weekday)"
    )
    parser.add_argument("--config-dir", default="config")
    parser.add_argument("--archive-dir", default=None)
    args = parser.parse_args(argv)

    today = datetime.now().date()

    if args.demo:
        sections = _demo_sections(today, max(1, args.demo_count))
        feed_map = {feed.name: feed for feed, _pairs in sections}
        payloads = build_feed_pushes(
            "Weekday",
            sections,
            {},
            feed_map,
            today,
            "https://yizhengzhen.github.io/qradar/",
        )
        for payload in payloads:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        print(
            f"\n— {len(payloads)} payload(s), "
            f"{sum(len(p['embeds']) for p in payloads)} embed(s)"
        )
        return 0

    from .config_loader import load_config, load_feeds, load_sources

    config = load_config()
    if not getattr(config, "_push_enabled", False) and not args.dry_run:
        print("PUSH_ENABLED is not true (and --dry-run not given) — nothing to do.")
        return 0

    feeds = {f.name: f for f in load_feeds(args.config_dir)}
    if args.group:
        feeds = {
            name: feed
            for name, feed in feeds.items()
            if feed.update_frequency.value == args.group
        }

    results = push_feed_digests(
        config_dir=args.config_dir,
        config=config,
        sources=load_sources(args.config_dir),
        feed_configs=feeds,
        archive_dir=args.archive_dir,
        today=today,
        dry_run=args.dry_run,
    )
    print(f"results: {results}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
