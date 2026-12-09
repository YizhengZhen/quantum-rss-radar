"""
SQLite database module for the Quantum RSS Radar system.

Provides persistent storage for:
  - Papers & their AI analysis results (historical queries, cross-day stats)
  - Pipeline run metadata

Data is stored in data/radar.db (or as configured via .env).
JSONL export is preserved as the primary data source for the Jekyll website.

Copyright (c) 2026 Yizheng Zhen
Licensed under the MIT License
"""

import json
import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import FeedConfig, Paper, PaperAnalysis, SourceConfig

logger = logging.getLogger(__name__)

# Default database path (relative to project root)
DEFAULT_DB_PATH = Path("data") / "radar.db"


class RadarDatabase:
    """SQLite database for Quantum RSS Radar persistent storage."""

    def __init__(self, db_path: Path | None = None):
        """
        Initialize database connection and ensure schema exists.

        Args:
            db_path: Path to SQLite database file. Defaults to data/radar.db.
        """
        self.db_path = db_path or DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    # ── Schema ──────────────────────────────────────────────

    def _get_connection(self) -> sqlite3.Connection:
        """Get a new database connection."""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")  # Better concurrent performance
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self):
        """Create tables if they don't exist."""
        conn = self._get_connection()
        try:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS papers (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    authors TEXT NOT NULL DEFAULT '[]',
                    abstract TEXT NOT NULL DEFAULT '',
                    link TEXT NOT NULL DEFAULT '',
                    published_date TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'other',
                    source_display_name TEXT NOT NULL DEFAULT '',
                    source_color TEXT NOT NULL DEFAULT '#757575',
                    feed_name TEXT NOT NULL DEFAULT '',
                    tags TEXT NOT NULL DEFAULT '[]',
                    rss_fetch_date TEXT NOT NULL DEFAULT '',

                    -- AI analysis
                    score REAL NOT NULL DEFAULT 0.0,
                    dimension_scores TEXT NOT NULL DEFAULT '{}',
                    evidence_confidence TEXT NOT NULL DEFAULT 'low',
                    analysis_version INTEGER NOT NULL DEFAULT 1,
                    recommended INTEGER NOT NULL DEFAULT 0,
                    direction TEXT NOT NULL DEFAULT '',
                    tldr TEXT NOT NULL DEFAULT '',
                    motivation TEXT NOT NULL DEFAULT '',
                    method TEXT NOT NULL DEFAULT '',
                    result TEXT NOT NULL DEFAULT '',
                    conclusion TEXT NOT NULL DEFAULT '',
                    keywords TEXT NOT NULL DEFAULT '[]',
                    analysis_timestamp TEXT NOT NULL DEFAULT '',

                    -- Deep reading (optional)
                    deep_read TEXT,
                    deep_read_status TEXT NOT NULL DEFAULT 'unknown',

                    -- Pipeline metadata
                    first_seen TEXT NOT NULL DEFAULT (datetime('now')),
                    last_updated TEXT NOT NULL DEFAULT (datetime('now')),
                    pipeline_run TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_papers_score ON papers(score DESC);
                CREATE INDEX IF NOT EXISTS idx_papers_direction ON papers(direction);
                CREATE INDEX IF NOT EXISTS idx_papers_source ON papers(source);
                CREATE INDEX IF NOT EXISTS idx_papers_date ON papers(published_date);
                CREATE INDEX IF NOT EXISTS idx_papers_last_updated ON papers(last_updated);

                CREATE TABLE IF NOT EXISTS pipeline_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_timestamp TEXT NOT NULL,
                    total_papers INTEGER NOT NULL DEFAULT 0,
                    analyzed_papers INTEGER NOT NULL DEFAULT 0,
                    deep_read_papers INTEGER NOT NULL DEFAULT 0,
                    duration_seconds REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'completed'
                );

                CREATE TABLE IF NOT EXISTS paper_feedback (
                    profile_id TEXT NOT NULL,
                    paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
                    vote INTEGER NOT NULL CHECK (vote IN (-1, 1)),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (profile_id, paper_id)
                );
                CREATE INDEX IF NOT EXISTS idx_paper_feedback_profile_vote
                    ON paper_feedback(profile_id, vote);
            """)
            self._ensure_columns(conn)
            conn.commit()
            logger.debug(f"Database schema initialized at {self.db_path}")
        except Exception as e:
            logger.error(f"Failed to initialize database schema: {e}")
            raise
        finally:
            conn.close()

    def _ensure_columns(self, conn: sqlite3.Connection):
        """Idempotently add columns added after the original schema (migrations)."""
        cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(papers)").fetchall()
        }
        migrations = {
            "doi": "ALTER TABLE papers ADD COLUMN doi TEXT NOT NULL DEFAULT ''",
            "alternate_link": "ALTER TABLE papers ADD COLUMN alternate_link TEXT NOT NULL DEFAULT ''",
            "dimension_scores": "ALTER TABLE papers ADD COLUMN dimension_scores TEXT NOT NULL DEFAULT '{}'",
            "evidence_confidence": "ALTER TABLE papers ADD COLUMN evidence_confidence TEXT NOT NULL DEFAULT 'low'",
            "analysis_version": "ALTER TABLE papers ADD COLUMN analysis_version INTEGER NOT NULL DEFAULT 1",
            "deep_read_status": "ALTER TABLE papers ADD COLUMN deep_read_status TEXT NOT NULL DEFAULT 'unknown'",
        }
        for column, statement in migrations.items():
            if column not in cols:
                conn.execute(statement)

    # ── Paper CRUD ──────────────────────────────────────────

    def save_papers(
        self,
        papers_with_analyses: list[tuple[Paper, PaperAnalysis]],
        sources: dict[str, SourceConfig],
        pipeline_run_timestamp: str,
        feed_configs: dict[str, FeedConfig] | None = None,
    ) -> int:
        """
        Insert or update papers in the database.

        Uses an UPDATE-on-conflict upsert so related feedback rows are preserved.

        Args:
            papers_with_analyses: List of (paper, analysis) tuples
            sources: Source configs (for display name + colour)
            pipeline_run_timestamp: ISO timestamp of this pipeline run
            feed_configs: Feed-level configs (for per-journal display name + colour)

        Returns:
            Number of papers saved
        """
        conn = self._get_connection()
        saved = 0
        try:
            for paper, analysis in papers_with_analyses:
                # Resolve display name and colour: feed-level first, then source-level
                feed_cfg = feed_configs.get(paper.feed_name) if feed_configs else None
                if feed_cfg and feed_cfg.display_name and feed_cfg.color:
                    src_display = feed_cfg.display_name
                    src_color = feed_cfg.color
                else:
                    src_cfg = sources.get(paper.source.value)
                    src_display = (
                        src_cfg.display_name if src_cfg else paper.source.value
                    )
                    src_color = src_cfg.color if src_cfg else "#757575"

                deep_read_json = None
                if analysis.deep_read:
                    deep_read_json = json.dumps(
                        analysis.deep_read.model_dump(), ensure_ascii=False
                    )

                conn.execute(
                    """
                    INSERT INTO papers (
                        id, title, authors, abstract, link, doi, alternate_link,
                        published_date, source, source_display_name, source_color,
                        feed_name, tags, rss_fetch_date,
                        score, dimension_scores, evidence_confidence, analysis_version,
                        recommended, direction,
                        tldr, motivation, method, result, conclusion,
                        keywords, analysis_timestamp, deep_read,
                        deep_read_status,
                        last_updated, pipeline_run
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?,
                        ?, ?, ?, ?,
                        ?, ?, ?,
                        ?, ?, ?, ?, ?,
                        ?, ?, ?, ?, ?, ?,
                        ?, ?, ?,
                        ?, datetime('now'), ?
                    )
                    ON CONFLICT(id) DO UPDATE SET
                        title=excluded.title,
                        authors=excluded.authors,
                        abstract=excluded.abstract,
                        link=excluded.link,
                        doi=excluded.doi,
                        alternate_link=excluded.alternate_link,
                        published_date=excluded.published_date,
                        source=excluded.source,
                        source_display_name=excluded.source_display_name,
                        source_color=excluded.source_color,
                        feed_name=excluded.feed_name,
                        tags=excluded.tags,
                        rss_fetch_date=excluded.rss_fetch_date,
                        score=excluded.score,
                        dimension_scores=excluded.dimension_scores,
                        evidence_confidence=excluded.evidence_confidence,
                        analysis_version=excluded.analysis_version,
                        recommended=excluded.recommended,
                        direction=excluded.direction,
                        tldr=excluded.tldr,
                        motivation=excluded.motivation,
                        method=excluded.method,
                        result=excluded.result,
                        conclusion=excluded.conclusion,
                        keywords=excluded.keywords,
                        analysis_timestamp=excluded.analysis_timestamp,
                        deep_read=COALESCE(excluded.deep_read, papers.deep_read),
                        deep_read_status=CASE
                            WHEN excluded.deep_read IS NULL AND papers.deep_read IS NOT NULL
                            THEN 'completed'
                            ELSE excluded.deep_read_status
                        END,
                        last_updated=datetime('now'),
                        pipeline_run=excluded.pipeline_run
                """,
                    (
                        paper.id,
                        paper.title,
                        json.dumps(paper.authors, ensure_ascii=False),
                        paper.abstract,
                        paper.link,
                        getattr(paper, "doi", "") or "",
                        getattr(paper, "alternate_link", "") or "",
                        paper.published.isoformat() if paper.published else "",
                        paper.source.value,
                        src_display,
                        src_color,
                        paper.feed_name,
                        json.dumps(paper.tags, ensure_ascii=False),
                        paper.rss_fetch_date.isoformat(),
                        analysis.relevance_score,
                        json.dumps(
                            {
                                name: dimension.model_dump()
                                for name, dimension in analysis.dimensions.items()
                            },
                            ensure_ascii=False,
                        ),
                        analysis.evidence_confidence,
                        analysis.analysis_version,
                        1 if analysis.recommendation else 0,
                        analysis.direction or "",
                        analysis.tldr or "",
                        analysis.motivation or "",
                        analysis.method or "",
                        analysis.result or "",
                        analysis.conclusion or "",
                        json.dumps(analysis.keywords, ensure_ascii=False),
                        analysis.processing_time.isoformat(),
                        deep_read_json,
                        analysis.deep_read_status,
                        pipeline_run_timestamp,
                    ),
                )
                saved += 1

            conn.commit()
            logger.info(f"Saved {saved} papers to SQLite database")
        except Exception as e:
            logger.error(f"Failed to save papers to database: {e}")
            conn.rollback()
        finally:
            conn.close()

        return saved

    def set_feedback(self, paper_id: str, vote: int, profile_id: str = "default") -> dict:
        """Create or replace one profile's explicit paper vote."""
        if vote not in (-1, 1):
            raise ValueError("vote must be -1 or 1")
        now = datetime.now(timezone.utc).isoformat()
        conn = self._get_connection()
        try:
            if not conn.execute(
                "SELECT 1 FROM papers WHERE id = ?", (paper_id,)
            ).fetchone():
                raise KeyError(paper_id)
            conn.execute(
                """
                INSERT INTO paper_feedback (profile_id, paper_id, vote, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, paper_id) DO UPDATE SET
                    vote=excluded.vote, updated_at=excluded.updated_at
                """,
                (profile_id, paper_id, vote, now, now),
            )
            conn.commit()
            return {"profile_id": profile_id, "paper_id": paper_id, "vote": vote}
        finally:
            conn.close()

    def delete_feedback(self, paper_id: str, profile_id: str = "default") -> None:
        """Remove one profile's vote; safe to call repeatedly."""
        conn = self._get_connection()
        try:
            conn.execute(
                "DELETE FROM paper_feedback WHERE profile_id = ? AND paper_id = ?",
                (profile_id, paper_id),
            )
            conn.commit()
        finally:
            conn.close()

    def get_feedback(self, profile_id: str = "default") -> dict[str, int]:
        """Return explicit paper votes for a profile."""
        conn = self._get_connection()
        try:
            rows = conn.execute(
                "SELECT paper_id, vote FROM paper_feedback WHERE profile_id = ?",
                (profile_id,),
            ).fetchall()
            return {row["paper_id"]: row["vote"] for row in rows}
        finally:
            conn.close()

    def get_feedback_features(self, profile_id: str = "default") -> list[dict]:
        """Return paper features paired with explicit votes for personalization."""
        conn = self._get_connection()
        try:
            rows = conn.execute(
                """
                SELECT p.id, p.direction, p.keywords, p.tags, p.feed_name, p.source,
                       f.vote
                FROM paper_feedback f
                JOIN papers p ON p.id = f.paper_id
                WHERE f.profile_id = ?
                """,
                (profile_id,),
            ).fetchall()
            result = []
            for row in rows:
                item = dict(row)
                for field in ("keywords", "tags"):
                    try:
                        item[field] = json.loads(item[field] or "[]")
                    except json.JSONDecodeError:
                        item[field] = []
                result.append(item)
            return result
        finally:
            conn.close()

    def get_papers(self, limit: int = 500, offset: int = 0) -> list[dict[str, Any]]:
        """Return papers ordered by academic score for the read API."""
        conn = self._get_connection()
        try:
            rows = conn.execute(
                """
                SELECT * FROM papers
                ORDER BY published_date DESC, score DESC
                LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
            papers = []
            for row in rows:
                paper = dict(row)
                for field, fallback in (
                    ("authors", []),
                    ("tags", []),
                    ("keywords", []),
                    ("dimension_scores", {}),
                    ("deep_read", None),
                ):
                    try:
                        paper[field] = json.loads(paper[field]) if paper[field] else fallback
                    except json.JSONDecodeError:
                        paper[field] = fallback
                papers.append(paper)
            return papers
        finally:
            conn.close()

    def get_paper_by_id(self, paper_id: str) -> dict[str, Any] | None:
        """Get a single paper by its ID."""
        conn = self._get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM papers WHERE id = ?", (paper_id,)
            ).fetchone()
            if row:
                paper = dict(row)
                for field, fallback in (
                    ("authors", []),
                    ("tags", []),
                    ("keywords", []),
                    ("dimension_scores", {}),
                    ("deep_read", None),
                ):
                    try:
                        paper[field] = (
                            json.loads(paper[field]) if paper[field] else fallback
                        )
                    except json.JSONDecodeError:
                        paper[field] = fallback
                return paper
            return None
        finally:
            conn.close()

    def get_latest_papers(self, limit: int = 100) -> list[dict[str, Any]]:
        """
        Get the most recently updated papers.

        Args:
            limit: Maximum number of papers to return

        Returns:
            List of paper dicts, sorted by last_updated DESC
        """
        conn = self._get_connection()
        try:
            rows = conn.execute(
                """
                SELECT * FROM papers
                ORDER BY last_updated DESC, score DESC
                LIMIT ?
            """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_papers_by_date(self, date_str: str) -> list[dict[str, Any]]:
        """
        Get papers from a specific pipeline run date.

        Args:
            date_str: Date string in format 'YYYY-MM-DD'

        Returns:
            List of paper dicts from that pipeline run
        """
        conn = self._get_connection()
        try:
            rows = conn.execute(
                """
                SELECT * FROM papers
                WHERE pipeline_run LIKE ?
                ORDER BY score DESC
            """,
                (f"{date_str}%",),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_papers_by_direction(
        self, direction: str, limit: int = 50
    ) -> list[dict[str, Any]]:
        """Get papers in a specific research direction."""
        conn = self._get_connection()
        try:
            rows = conn.execute(
                """
                SELECT * FROM papers
                WHERE direction = ?
                ORDER BY score DESC
                LIMIT ?
            """,
                (direction, limit),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_direction_stats(self) -> list[dict[str, Any]]:
        """Get statistics per research direction across all time."""
        conn = self._get_connection()
        try:
            rows = conn.execute("""
                SELECT
                    direction,
                    COUNT(*) as total_papers,
                    SUM(recommended) as recommended_papers,
                    ROUND(AVG(score), 2) as avg_score
                FROM papers
                WHERE direction != ''
                GROUP BY direction
                ORDER BY total_papers DESC
            """).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    # ── Pipeline Run Tracking ───────────────────────────────

    def save_pipeline_run(
        self,
        run_timestamp: str,
        total_papers: int,
        analyzed_papers: int,
        deep_read_papers: int,
        duration_seconds: float,
        status: str = "completed",
    ):
        """Record a pipeline run."""
        conn = self._get_connection()
        try:
            conn.execute(
                """
                INSERT INTO pipeline_runs (
                    run_timestamp, total_papers, analyzed_papers,
                    deep_read_papers, duration_seconds, status
                ) VALUES (?, ?, ?, ?, ?, ?)
            """,
                (
                    run_timestamp,
                    total_papers,
                    analyzed_papers,
                    deep_read_papers,
                    duration_seconds,
                    status,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def get_latest_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        """Get the most recent pipeline runs."""
        conn = self._get_connection()
        try:
            rows = conn.execute(
                """
                SELECT * FROM pipeline_runs
                ORDER BY run_timestamp DESC
                LIMIT ?
            """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    # ── History and Statistics ───────────────────────────────

    def get_paper_history(self, paper_title: str) -> list[dict[str, Any]]:
        """
        Search for papers by title (for checking if a paper was
        previously analyzed, even from a different source).

        Uses LIKE for fuzzy matching.
        """
        conn = self._get_connection()
        try:
            rows = conn.execute(
                """
                SELECT * FROM papers
                WHERE title LIKE ?
                ORDER BY last_updated DESC
                LIMIT 20
            """,
                (f"%{paper_title[:80]}%",),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def get_overall_stats(self) -> dict[str, Any]:
        """Get overall database statistics."""
        conn = self._get_connection()
        try:
            total = conn.execute("SELECT COUNT(*) as c FROM papers").fetchone()["c"]
            recommended = conn.execute(
                "SELECT COUNT(*) as c FROM papers WHERE recommended = 1"
            ).fetchone()["c"]
            unique_directions = conn.execute(
                "SELECT COUNT(DISTINCT direction) as c FROM papers WHERE direction != ''"
            ).fetchone()["c"]
            unique_sources = conn.execute(
                "SELECT COUNT(DISTINCT source) as c FROM papers"
            ).fetchone()["c"]
            first_paper = conn.execute(
                "SELECT MIN(first_seen) as d FROM papers"
            ).fetchone()["d"]
            latest_run = conn.execute(
                "SELECT MAX(run_timestamp) as d FROM pipeline_runs"
            ).fetchone()["d"]

            return {
                "total_papers": total,
                "recommended_papers": recommended,
                "unique_directions": unique_directions,
                "unique_sources": unique_sources,
                "first_paper_date": first_paper,
                "latest_pipeline_run": latest_run,
            }
        finally:
            conn.close()
