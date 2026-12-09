"""HTTP API for the single-researcher paper dashboard."""

import base64
import hashlib
import hmac
import ipaddress
import os
import time
from pathlib import Path
from typing import Literal

import dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.staticfiles import StaticFiles

from .database import RadarDatabase
from .personalization import score_from_feedback

dotenv.load_dotenv()

app = FastAPI(title="Quantum RSS Radar", version="1.0")
PROFILE_ID = "default"


class VoteRequest(BaseModel):
    vote: Literal[-1, 1]


class VoteResponse(BaseModel):
    paper_id: str
    vote: int | None
    academic_score: float
    personalized_score: float
    feedback_adjustment: float


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)


def _database() -> RadarDatabase:
    return RadarDatabase(Path(os.getenv("DATABASE_PATH") or "data/radar.db"))


def _session_is_valid(request: Request) -> bool:
    username = os.getenv("API_USERNAME")
    password = os.getenv("API_PASSWORD")
    if not username or not password:
        return False
    try:
        expires, signature = request.cookies.get("qrss_session", "").split(":", 1)
        expected = hmac.new(
            password.encode(),
            f"{username}:{expires}".encode(),
            hashlib.sha256,
        ).hexdigest()
        return (
            int(expires) > int(time.time())
            and hmac.compare_digest(signature, expected)
        )
    except (ValueError, TypeError):
        return False


def _basic_auth_is_valid(request: Request, username: str, password: str) -> bool:
    authorization = request.headers.get("authorization", "")
    if not authorization.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(authorization[6:], validate=True).decode()
        supplied_user, supplied_password = decoded.split(":", 1)
        return hmac.compare_digest(supplied_user, username) and hmac.compare_digest(
            supplied_password, password
        )
    except (ValueError, UnicodeDecodeError):
        return False


def _is_loopback_request(request: Request) -> bool:
    client_host = request.client.host if request.client else ""
    try:
        return ipaddress.ip_address(client_host).is_loopback
    except ValueError:
        return client_host == "testclient"


@app.middleware("http")
async def protect_server_dashboard(request: Request, call_next):
    username = os.getenv("API_USERNAME")
    password = os.getenv("API_PASSWORD")
    exempt_paths = {
        "/api/login",
        "/api/health",
        "/login",
    }
    if request.url.path not in exempt_paths:
        if bool(username) != bool(password):
            return JSONResponse(
                {"detail": "Both API credentials must be configured"},
                status_code=500,
            )
        if not username and not _is_loopback_request(request):
            return JSONResponse(
                {"detail": "Configure API_USERNAME and API_PASSWORD before remote access"},
                status_code=403,
            )
    if username and password and request.url.path not in exempt_paths:
        if not _session_is_valid(request) and not _basic_auth_is_valid(
            request, username, password
        ):
            if request.url.path.startswith("/api/"):
                return JSONResponse(
                    {"detail": "Authentication required"}, status_code=401
                )
            return RedirectResponse("/login", status_code=303)
    return await call_next(request)


def _authorized_user(
    request: Request,
) -> str:
    expected_user = os.getenv("API_USERNAME")
    expected_password = os.getenv("API_PASSWORD")
    if bool(expected_user) != bool(expected_password):
        raise HTTPException(status_code=500, detail="Both API credentials must be configured")
    if expected_user and expected_password:
        if _session_is_valid(request) or _basic_auth_is_valid(
            request, expected_user, expected_password
        ):
            return PROFILE_ID
        raise HTTPException(status_code=401, detail="Authentication required")

    if not _is_loopback_request(request):
        raise HTTPException(
            status_code=403,
            detail="Configure API_USERNAME and API_PASSWORD before remote access",
        )
    return PROFILE_ID


def _paper_view(
    row: dict,
    vote: int | None,
    feedback_rows: list[dict],
) -> dict:
    adjustment, reasons = score_from_feedback(row, feedback_rows)
    dimensions = row.get("dimension_scores") or {}
    return {
        "id": row["id"],
        "title": row["title"],
        "authors": row["authors"],
        "abstract": row["abstract"],
        "link": row["link"],
        "doi": row["doi"],
        "alternate_link": row["alternate_link"],
        "date": row["published_date"],
        "published_date": row["published_date"][:10],
        "source": row["source"],
        "source_display_name": row["source_display_name"],
        "source_color": row["source_color"],
        "direction": row["direction"],
        "feed_name": row["feed_name"],
        "tags": row["tags"],
        "score": row["score"],
        "academic_score": row["score"],
        "feedback_adjustment": adjustment,
        "personalized_score": round(max(0.0, min(10.0, row["score"] + adjustment)), 1),
        "feedback_reasons": reasons,
        "feedback_vote": vote,
        "recommended": bool(row["recommended"]),
        "analysis": {
            "tldr": row["tldr"],
            "motivation": row["motivation"],
            "method": row["method"],
            "result": row["result"],
            "conclusion": row["conclusion"],
            "keywords": row["keywords"],
            "direction": row["direction"],
            "dimensions": dimensions,
            "evidence_confidence": row["evidence_confidence"],
            "processing_time": row["analysis_timestamp"],
        },
        "dimensions": dimensions,
        "evidence_confidence": row["evidence_confidence"],
        "deep_read": row["deep_read"],
        "deep_read_status": row.get("deep_read_status", "unknown"),
    }


@app.get("/api/papers")
def list_papers(
    sort: Literal["personalized", "academic"] = "personalized",
    limit: int = Query(default=500, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    direction: str | None = None,
    recommended_only: bool = False,
    _: str = Depends(_authorized_user),
) -> dict:
    database = _database()
    rows = database.get_papers(limit=limit, offset=offset)
    votes = database.get_feedback(PROFILE_ID)
    feedback_rows = database.get_feedback_features(PROFILE_ID)
    papers = [
        _paper_view(row, votes.get(row["id"]), feedback_rows) for row in rows
    ]
    if direction:
        papers = [paper for paper in papers if paper["direction"] == direction]
    if recommended_only:
        papers = [paper for paper in papers if paper["recommended"]]
    score_key = "personalized_score" if sort == "personalized" else "academic_score"
    papers.sort(key=lambda paper: (paper[score_key], paper["published_date"]), reverse=True)

    sources: dict[str, dict] = {}
    directions: dict[str, dict] = {}
    for paper in papers:
        source = paper["source"]
        direction_name = paper["direction"] or "General / Other"
        for grouping, key, label in (
            (sources, source, paper["source_display_name"]),
            (directions, direction_name, direction_name),
        ):
            record = grouping.setdefault(
                key, {"name": label, "color": paper["source_color"], "count": 0}
            )
            record["count"] += 1

    return {
        "papers": papers,
        "sources": sources,
        "directions": directions,
        "dates": sorted(
            {paper["published_date"] for paper in papers if paper["published_date"]},
            reverse=True,
        ),
        "stats": {"total_papers": len(papers), "recommended_papers": sum(p["recommended"] for p in papers)},
    }


@app.post("/api/login")
def login(body: LoginRequest, request: Request):
    username = os.getenv("API_USERNAME")
    password = os.getenv("API_PASSWORD")
    if not username or not password:
        raise HTTPException(status_code=400, detail="Server login is not configured")
    if not hmac.compare_digest(body.username, username) or not hmac.compare_digest(
        body.password, password
    ):
        raise HTTPException(status_code=401, detail="Invalid username or password")
    expires = int(time.time()) + 86400
    payload = f"{username}:{expires}".encode()
    signature = hmac.new(password.encode(), payload, hashlib.sha256).hexdigest()
    result = JSONResponse({"authenticated": True})
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    result.set_cookie(
        "qrss_session",
        f"{expires}:{signature}",
        httponly=True,
        secure=request.url.scheme == "https" or forwarded_proto == "https",
        samesite="strict",
        max_age=86400,
        path="/",
    )
    return result


@app.get("/login", response_class=HTMLResponse)
def login_page() -> str:
    return """<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Sign in - Quantum RSS Radar</title>
<body>
<main>
  <h1>Sign in to Quantum RSS Radar</h1>
  <form id="login">
    <label>Username <input name="username" autocomplete="username" required></label>
    <label>Password <input name="password" type="password" autocomplete="current-password" required></label>
    <button type="submit">Sign in</button>
    <p id="error" role="alert"></p>
  </form>
</main>
<script>
document.getElementById('login').addEventListener('submit', async event => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  try {
    const response = await fetch('/api/login', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({username: form.get('username'), password: form.get('password')})
    });
    if (response.ok) location.assign('/');
    else document.getElementById('error').textContent = 'Sign-in failed. Check credentials and try again.';
  } catch {
    document.getElementById('error').textContent = 'Unable to reach the server. Try again.';
  }
});
</script>
</body></html>"""


@app.get("/api/papers/{paper_id}")
def get_paper(
    paper_id: str,
    _: str = Depends(_authorized_user),
) -> dict:
    database = _database()
    row = database.get_paper_by_id(paper_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    rows = database.get_feedback_features(PROFILE_ID)
    return _paper_view(row, database.get_feedback(PROFILE_ID).get(paper_id), rows)


def _feedback_response(database: RadarDatabase, paper_id: str, vote: int | None) -> VoteResponse:
    row = database.get_paper_by_id(paper_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Paper not found")
    adjustment, _ = score_from_feedback(row, database.get_feedback_features(PROFILE_ID))
    academic_score = row["score"]
    return VoteResponse(
        paper_id=paper_id,
        vote=vote,
        academic_score=academic_score,
        personalized_score=round(max(0.0, min(10.0, academic_score + adjustment)), 1),
        feedback_adjustment=adjustment,
    )


@app.put("/api/papers/{paper_id}/feedback", response_model=VoteResponse)
def set_paper_feedback(
    paper_id: str,
    body: VoteRequest,
    _: str = Depends(_authorized_user),
) -> VoteResponse:
    database = _database()
    try:
        database.set_feedback(paper_id, body.vote, PROFILE_ID)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="Paper not found") from error
    return _feedback_response(database, paper_id, body.vote)


@app.delete("/api/papers/{paper_id}/feedback", response_model=VoteResponse)
def delete_paper_feedback(
    paper_id: str,
    _: str = Depends(_authorized_user),
) -> VoteResponse:
    database = _database()
    database.delete_feedback(paper_id, PROFILE_ID)
    return _feedback_response(database, paper_id, None)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


site_dir = Path(os.getenv("JEKYLL_SITE_DIR") or "jekyll_site/_site")
if site_dir.is_dir():
    app.mount("/", StaticFiles(directory=site_dir, html=True), name="site")
