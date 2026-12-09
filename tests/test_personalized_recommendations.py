import json
import sqlite3
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from src.api import app
from src import arxiv_deep_reader
from src.database import RadarDatabase
from src.models import (
    AnalysisDimension,
    Config,
    DeepReadResult,
    Paper,
    PaperAnalysis,
    PaperSource,
    SourceConfig,
)
from src.personalization import score_from_feedback
from src.relevance import calculate_academic_score, validate_dimensions
from src.semantic_analyzer import SemanticAnalyzer


def _dimensions() -> dict[str, AnalysisDimension]:
    return {
        "topic_match": AnalysisDimension(score=9, reason="Direct topic", evidence="topic"),
        "method_fit": AnalysisDimension(score=8, reason="Useful method", evidence="method"),
        "results_value": AnalysisDimension(score=7, reason="Useful result", evidence="result"),
        "novelty": AnalysisDimension(score=6, reason="Novel", evidence="new"),
        "transferability": AnalysisDimension(
            score=5, reason="Transferable", evidence="approach"
        ),
    }


def _paper(paper_id: str = "arxiv:2601.12345") -> Paper:
    return Paper(
        id=paper_id,
        title="Quantum information paper",
        authors=["A. Researcher"],
        abstract="An abstract",
        link="https://arxiv.org/abs/2601.12345",
        published=datetime(2026, 1, 1, tzinfo=timezone.utc),
        source=PaperSource.ARXIV,
        feed_name="arXiv quantum information",
        tags=["entropy"],
    )


def _analysis(paper_id: str = "arxiv:2601.12345") -> PaperAnalysis:
    return PaperAnalysis(
        paper_id=paper_id,
        relevance_score=7.6,
        dimensions=_dimensions(),
        evidence_confidence="high",
        recommendation=True,
        summary={"tldr": "Summary"},
        keywords=["entropy", "security proof"],
        direction="Quantum Information",
    )


def test_weighted_score_renormalizes_missing_evidence():
    dimensions = _dimensions()
    dimensions["novelty"] = AnalysisDimension(
        score=None, reason="Abstract has no comparison", evidence=""
    )
    score = calculate_academic_score(dimensions)
    assert score == 7.6


def test_dimensions_require_exact_schema_and_evidence():
    raw = {key: value.model_dump() for key, value in _dimensions().items()}
    assert set(validate_dimensions(raw)) == set(raw)
    with pytest.raises(ValueError, match="exactly"):
        validate_dimensions({"topic_match": raw["topic_match"]})
    raw["novelty"]["evidence"] = ""
    with pytest.raises(ValueError, match="cite evidence"):
        validate_dimensions(raw)


def test_llm_response_uses_dimensions_as_academic_score():
    analyzer = object.__new__(SemanticAnalyzer)
    dimensions = {key: value.model_dump() for key, value in _dimensions().items()}
    result = analyzer._validate_and_build(
        {
            "dimensions": dimensions,
            "evidence_confidence": "high",
            "recommendation": "no",
            "summary": {"tldr": "Summary"},
        },
        "paper-id",
    )
    assert result.relevance_score == calculate_academic_score(_dimensions())
    assert result.recommendation is True


def test_feedback_adjustment_is_personal_and_bounded():
    paper = {
        "direction": "Quantum Information",
        "keywords": ["entropy"],
        "feed_name": "arXiv quantum information",
        "source": "arxiv",
    }
    assert score_from_feedback(paper, [])[0] == 0
    liked = {**paper, "vote": 1}
    disliked = {**paper, "vote": -1}
    assert score_from_feedback(paper, [liked])[0] > 0
    assert score_from_feedback(paper, [disliked])[0] < 0
    repeated = [liked] * 100
    assert score_from_feedback(paper, repeated)[0] <= 1.5


def test_deep_read_uses_separate_threshold_and_only_arxiv(monkeypatch, tmp_path):
    config = Config(deep_read_min_score=8.0)
    config._deep_read_enabled = True
    config.output_dir = str(tmp_path)
    arxiv_paper = _paper()
    journal_paper = _paper("journal:paper-1").model_copy(
        update={"source": PaperSource.APS}
    )
    high_score = _analysis().model_copy(update={"relevance_score": 8.5})
    journal_analysis = _analysis("journal:paper-1").model_copy(
        update={"relevance_score": 9.0}
    )
    called = []

    def fake_deep_read(paper, analysis, config, llm_client, cache_dir):
        called.append(paper.id)
        return DeepReadResult(paper_id=paper.id, detailed_summary="full text")

    monkeypatch.setattr(arxiv_deep_reader, "deep_read_paper", fake_deep_read)
    result = arxiv_deep_reader.deep_read_high_score_papers(
        [(arxiv_paper, high_score), (journal_paper, journal_analysis)],
        config,
        None,
    )
    assert called == [arxiv_paper.id]
    assert result[0][1].deep_read is not None
    assert result[1][1].deep_read is None


def test_upsert_preserves_feedback_and_json_dimension_fields(tmp_path):
    database = RadarDatabase(tmp_path / "radar.db")
    paper = _paper()
    analysis = _analysis()
    sources = {"arxiv": SourceConfig(display_name="arXiv", color="#B31B1B")}

    database.save_papers([(paper, analysis)], sources, "2026-01-02T00:00:00")
    database.set_feedback(paper.id, 1)
    database.save_papers([(paper, analysis)], sources, "2026-01-03T00:00:00")

    assert database.get_feedback()[paper.id] == 1
    saved = database.get_paper_by_id(paper.id)
    assert saved is not None
    assert saved["dimension_scores"]["topic_match"]["score"] == 9


def test_database_migrates_legacy_papers_table(tmp_path):
    database_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(database_path)
    conn.execute(
        """
        CREATE TABLE papers (
            id TEXT PRIMARY KEY, title TEXT NOT NULL,
            authors TEXT NOT NULL DEFAULT '[]', abstract TEXT NOT NULL DEFAULT '',
            link TEXT NOT NULL DEFAULT '', published_date TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'other',
            source_display_name TEXT NOT NULL DEFAULT '',
            source_color TEXT NOT NULL DEFAULT '#757575',
            feed_name TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '[]',
            rss_fetch_date TEXT NOT NULL DEFAULT '',
            score REAL NOT NULL DEFAULT 0, recommended INTEGER NOT NULL DEFAULT 0,
            direction TEXT NOT NULL DEFAULT '', tldr TEXT NOT NULL DEFAULT '',
            motivation TEXT NOT NULL DEFAULT '', method TEXT NOT NULL DEFAULT '',
            result TEXT NOT NULL DEFAULT '', conclusion TEXT NOT NULL DEFAULT '',
            keywords TEXT NOT NULL DEFAULT '[]', analysis_timestamp TEXT NOT NULL DEFAULT '',
            deep_read TEXT, first_seen TEXT NOT NULL DEFAULT '',
            last_updated TEXT NOT NULL DEFAULT '', pipeline_run TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.commit()
    conn.close()

    migrated = RadarDatabase(database_path)
    conn = migrated._get_connection()
    try:
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(papers)")
        }
    finally:
        conn.close()
    assert {"dimension_scores", "evidence_confidence", "analysis_version"} <= columns
    assert migrated.get_feedback() == {}


def test_feedback_api_persists_votes_and_returns_personalized_score(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "api.db"
    monkeypatch.setenv("DATABASE_PATH", str(database_path))
    monkeypatch.setenv("API_USERNAME", "researcher")
    monkeypatch.setenv("API_PASSWORD", "long-test-password")
    database = RadarDatabase(database_path)
    paper_id = "arxiv:2601.12345"
    conn = database._get_connection()
    conn.execute(
        """
        INSERT INTO papers (id, title, source, direction, keywords, score)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            paper_id,
            "Quantum information paper",
            "arxiv",
            "Quantum Information",
            json.dumps(["entropy"]),
            8.0,
        ),
    )
    conn.commit()
    conn.close()

    with TestClient(app) as client:
        dashboard = client.get("/", follow_redirects=False)
        assert dashboard.status_code == 303
        assert dashboard.headers["location"] == "/login"
        assert "Sign in to Quantum RSS Radar" in client.get("/login").text
        assert client.get("/api/papers").status_code == 401
        login = client.post(
            "/api/login",
            json={"username": "researcher", "password": "long-test-password"},
        )
        assert login.status_code == 200
        assert client.get("/", follow_redirects=False).status_code != 303
        response = client.put(
            f"/api/papers/{paper_id}/feedback", json={"vote": 1}
        )
        assert response.status_code == 200
        assert response.json()["vote"] == 1
        assert response.json()["personalized_score"] > 8.0
        assert client.delete(f"/api/papers/{paper_id}/feedback").json()["vote"] is None
