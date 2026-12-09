"""
Semantic analyzer using LLM for paper classification and summarization.

Copyright (c) 2026 Yizheng Zhen
Licensed under the MIT License
"""

import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from openai import OpenAI

from .models import Config, Paper, PaperAnalysis
from .relevance import calculate_academic_score, validate_dimensions
from .tag_manager import get_tag_manager

logger = logging.getLogger(__name__)
ANALYSIS_CACHE_VERSION = 2

# LLM analysis cache file path
LLM_CACHE_FILE = Path("data") / "llm_cache.json"


def _strip_code_fence(text: str) -> str:
    """Remove a ```json ... ``` (or bare ```) wrapper around the payload."""
    stripped = text.strip()
    fenced = re.match(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```\s*$", stripped, re.DOTALL)
    return fenced.group(1).strip() if fenced else stripped


def _repair_truncated_json(text: str) -> Optional[dict]:
    """Best-effort parse of a JSON object cut off by max_tokens.

    The model occasionally stops mid-object (unterminated string or missing
    closing brackets), which makes ``json.loads`` fail even though most of the
    analysis is present. We close the open string/brackets and, when that still
    is not valid JSON, back off to the previous separator and try again.
    """
    start = text.find("{")
    if start < 0:
        return None

    def close(prefix: str) -> str:
        stack: list[str] = []
        in_str = False
        escape = False
        chars = list(prefix)
        for ch in chars:
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch in "{[":
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]" and stack:
                stack.pop()
        if in_str:
            if chars and chars[-1] == "\\":
                chars.pop()
            chars.append('"')
        candidate = "".join(chars).rstrip().rstrip(",")
        return candidate + "".join(reversed(stack))

    prefix = text[start:]
    for _ in range(80):
        try:
            return json.loads(close(prefix))
        except json.JSONDecodeError:
            pass
        cut = max(prefix.rfind(","), prefix.rfind("{"), prefix.rfind("["))
        if cut <= 0:
            return None
        prefix = prefix[:cut]
    return None


class LLMAnalysisCache:
    """Persistent cache for LLM analysis results to avoid redundant API calls.

    Uses paper.id (already deduplicated) as the cache key.
    This handles the case where the same paper appears in multiple feeds
    (e.g. arXiv + journal) because deduplicate.py merges them into one ID.
    """

    def __init__(self, cache_file: Path = LLM_CACHE_FILE, enabled: bool = True):
        self.cache_file = cache_file
        self.enabled = enabled
        self._cache: Dict[str, dict] = {}
        self._load()

    def _load(self):
        """Load cache from disk."""
        if not self.enabled:
            return
        try:
            if self.cache_file.exists():
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    self._cache = json.load(f)
                logger.info(
                    f"Loaded LLM cache with {len(self._cache)} entries from {self.cache_file}"
                )
        except Exception as e:
            logger.warning(f"Failed to load LLM cache: {e}")
            self._cache = {}

    def _save(self):
        """Save cache to disk."""
        if not self.enabled:
            return
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(self._cache, f, ensure_ascii=False, indent=2)
            logger.debug(f"Saved LLM cache ({len(self._cache)} entries)")
        except Exception as e:
            logger.warning(f"Failed to save LLM cache: {e}")

    def get(self, paper_id: str) -> Optional[dict]:
        """Get cached analysis for a paper ID. Returns None if not cached."""
        if not self.enabled:
            return None
        entry = self._cache.get(paper_id)
        if entry:
            logger.info(f"LLM cache HIT for paper {paper_id[:20]}...")
            return entry
        return None

    def put(
        self, paper_id: str, prompt: str, response_text: str, analysis: PaperAnalysis
    ):
        """Store an analysis result in the cache."""
        if not self.enabled:
            return
        # Only cache usable results. Two clear failure signatures must NOT be
        # cached, otherwise the score=0 gets reused forever:
        #   1. empty response (reasoning model ran out of tokens before writing JSON)
        #   2. parse-failure fallback (tldr == "Analysis failed")
        # Responses that merely need regex extraction (Layer 2) still parse and
        # carry real scores, so those ARE cached.
        if not response_text or not response_text.strip():
            logger.warning(f"Not caching empty LLM response for {paper_id[:20]}...")
            return
        if (analysis.summary or {}).get("tldr") == "Analysis failed":
            logger.warning(f"Not caching failed analysis for {paper_id[:20]}...")
            return
        self._cache[paper_id] = {
            "prompt_preview": prompt[:200],
            "response": response_text,
            "analysis": {
                "paper_id": analysis.paper_id,
                "relevance_score": analysis.relevance_score,
                "dimensions": {
                    name: dimension.model_dump()
                    for name, dimension in analysis.dimensions.items()
                },
                "evidence_confidence": analysis.evidence_confidence,
                "analysis_version": analysis.analysis_version,
                "recommendation": analysis.recommendation,
                "summary": analysis.summary,
                "keywords": analysis.keywords,
                "direction": analysis.direction,
            },
            "cached_at": datetime.now().isoformat(),
        }
        self._save()

    def clear(self):
        """Clear the entire cache."""
        self._cache = {}
        self._save()

    @property
    def size(self) -> int:
        return len(self._cache)


class SemanticAnalyzer:
    """LLM-based analyzer for research papers."""

    def __init__(self, config: Config, config_dir: str = "config"):
        """
        Initialize the semantic analyzer.

        Args:
            config: System configuration
            config_dir: Path to configuration directory (for loading prompt template)
        """
        self.config = config
        self.config_dir = config_dir
        self.llm_client = None
        self._initialize_llm_client()

        # Cache for research directions (to avoid reloading)
        self._research_directions = None

        # Few-shot calibration examples from config/curated_papers.yaml
        self._curated_papers: list = []

        # LLM analysis cache
        cache_enabled = getattr(config, "llm_cache_enabled", True)
        self._cache = LLMAnalysisCache(enabled=cache_enabled)

    def _initialize_llm_client(self):
        """Initialize the LLM client based on provider."""
        if not self.config.llm_api_key:
            raise ValueError("LLM API key not configured")

        client_kwargs = {
            "api_key": self.config.llm_api_key,
        }

        # Add base_url if provided (for custom providers)
        if self.config.llm_base_url:
            client_kwargs["base_url"] = self.config.llm_base_url

        if self.config.llm_provider == "openai":
            # Standard OpenAI API
            self.llm_client = OpenAI(**client_kwargs)
        elif self.config.llm_provider == "deepseek":
            # DeepSeek uses OpenAI-compatible API with custom base URL
            if not self.config.llm_base_url:
                client_kwargs["base_url"] = "https://api.deepseek.com"
            self.llm_client = OpenAI(**client_kwargs)
        elif self.config.llm_provider == "custom":
            # Custom OpenAI-compatible API
            if not self.config.llm_base_url:
                raise ValueError("Custom provider requires base_url configuration")
            self.llm_client = OpenAI(**client_kwargs)
        else:
            # Generic provider - try to initialize with whatever base_url is provided
            self.llm_client = OpenAI(**client_kwargs)

    def load_research_directions(self, research_directions: str):
        """Load research directions for context."""
        self._research_directions = research_directions

    def load_curated_papers(self, config_dir: str) -> int:
        """
        Load few-shot calibration examples from config/curated_papers.yaml.
        Returns the number of examples loaded.
        """
        try:
            from .reference_paper_analyzer import load_curated_papers as _load

            data = _load(config_dir)
            self._curated_papers = data.get("papers", [])
            logger.info(
                f"Loaded {len(self._curated_papers)} curated paper(s) for few-shot calibration"
            )
            return len(self._curated_papers)
        except Exception as e:
            logger.warning(f"Could not load curated papers: {e}")
            self._curated_papers = []
            return 0

    def _build_few_shot_block(self) -> str:
        """
        Build a few-shot calibration block from self._curated_papers.
        Selects up to 5 examples, prioritising coverage across tiers.
        Returns an empty string if no curated papers are loaded.
        """
        if not self._curated_papers:
            return ""

        # Pick at most 2 per tier, total ≤ 5
        by_tier: dict = {
            "core": [],
            "relevant": [],
            "not_priority": [],
            "unrelated": [],
        }
        for p in self._curated_papers:
            t = p.get("tier", "unrelated")
            if t in by_tier:
                by_tier[t].append(p)

        selected = []
        for tier in ("core", "relevant", "not_priority", "unrelated"):
            selected.extend(by_tier[tier][:2])
            if len(selected) >= 5:
                break
        selected = selected[:5]

        if not selected:
            return ""

        lines = ["\nFEW-SHOT CALIBRATION EXAMPLES (use these to anchor your scoring):"]
        for i, p in enumerate(selected, 1):
            lines.append(
                f"\n[Example {i} — tier: {p.get('tier', '?')}, score: {p.get('score', '?')}]"
                f"\nTitle: {p.get('title', '')}"
                f"\nDirection: {p.get('direction', '')}"
                f"\nAbstract: {p.get('abstract_snippet', '')[:300]}"
                f"\nWhy this score: {p.get('reason', '')}"
            )
        lines.append("\n--- End of examples ---")
        return "\n".join(lines)

    def analyze_paper(self, paper: Paper, research_directions: str) -> PaperAnalysis:
        """
        Analyze a single paper using LLM and assign tags.

        Args:
            paper: Paper to analyze
            research_directions: Research interests as string

        Returns:
            PaperAnalysis with scores and summary
        """
        logger.info(f"Analyzing paper: {paper.title[:50]}...")

        # Prepare prompt
        prompt = self._create_analysis_prompt(paper, research_directions)

        # Call LLM
        response = self._call_llm(prompt)

        # Parse response
        analysis = self._parse_llm_response(response, paper.id, prompt)

        # Assign tags to paper using tag manager
        self._assign_tags_to_paper(paper, analysis.keywords)

        logger.info(
            f"Paper analysis complete: score={analysis.relevance_score}, recommend={analysis.recommendation}, tags={paper.tags}"
        )

        return analysis

    def _assign_tags_to_paper(self, paper: Paper, llm_keywords: List[str]) -> None:
        """
        Assign tags to paper using tag manager.

        Args:
            paper: Paper to assign tags to
            llm_keywords: Keywords extracted by LLM
        """
        try:
            tag_manager = get_tag_manager()
            paper.tags = tag_manager.extract_and_assign_tags(
                paper_title=paper.title, abstract=paper.abstract, llm_tags=llm_keywords
            )
            logger.debug(f"Assigned tags to paper {paper.id}: {paper.tags}")
        except Exception as e:
            logger.error(f"Failed to assign tags to paper {paper.id}: {e}")
            # Fallback: use LLM keywords directly (normalized)
            from .tag_manager import extract_keywords_from_text

            paper.tags = extract_keywords_from_text(
                f"{paper.title} {paper.abstract}", max_keywords=5
            )[:5]

    def _create_analysis_prompt(self, paper: Paper, research_directions: str) -> str:
        """Create LLM prompt for paper analysis.

        Priority:
          1. config/analysis_prompt.md (if exists) — user-editable template
          2. Hardcoded fallback below — built-in default
        """
        few_shot_block = self._build_few_shot_block()

        # Try loading from config/analysis_prompt.md first
        prompt_template = self._load_prompt_template()
        if prompt_template:
            return self._fill_prompt_template(
                prompt_template,
                research_directions=research_directions,
                few_shot_examples=few_shot_block,
                title=paper.title,
                authors=", ".join(paper.authors) if paper.authors else "Unknown",
                abstract=paper.abstract,
                published=paper.published.strftime("%Y-%m-%d")
                if paper.published
                else "Unknown",
                source=paper.source.value,
                link=paper.link,
            )

        # Fallback: hardcoded prompt
        return f"""You are an expert research assistant specializing in quantum computing, condensed matter physics, and machine learning. Your task is to evaluate a research paper based on the user's research interests and provide a structured analysis.

RESEARCH INTERESTS:
{research_directions}
{few_shot_block}

ACADEMIC DIMENSIONS (score 0.0–10.0, use null when the abstract lacks evidence):
- topic_match (weight 0.30): research question and topic alignment
- method_fit (weight 0.20): usefulness/alignment of methods and theoretical tools
- results_value (weight 0.20): value of results for the stated research interests
- novelty (weight 0.15): novelty and strength of contribution, judged conservatively
- transferability (weight 0.15): potential to inform the researcher's work
For every scored dimension provide a concise reason and direct abstract evidence.
Set evidence_confidence to high, medium, or low. The application calculates the
weighted score over dimensions with evidence; do not calculate an overall score.

PAPER TO ANALYZE:
Title: {paper.title}
Authors: {", ".join(paper.authors) if paper.authors else "Unknown"}
Abstract: {paper.abstract}
Published: {paper.published.strftime("%Y-%m-%d") if paper.published else "Unknown"}
Source: {paper.source.value}
Link: {paper.link}

INSTRUCTIONS:
1. Direction: Identify which one of the user's research directions this paper belongs to.
   Use the exact H2 heading name from RESEARCH INTERESTS (strip "## N. " prefix).
   If it doesn't fit any, use "General / Other".
2. Score each academic dimension using the rubric above.
3. Recommendation: "yes" if the weighted academic score is ≥ 6.0, otherwise "no".
4. Structured Summary (5 fields: tldr / motivation / method / result / conclusion).
5. Keywords: 3-5 key technical terms.

OUTPUT FORMAT (JSON only, no markdown):
{{
  "direction": "<exact direction name or 'General / Other'>",
  "dimensions": {
    "topic_match": {"score": <float or null>, "reason": "<reason>", "evidence": "<abstract evidence>"},
    "method_fit": {"score": <float or null>, "reason": "<reason>", "evidence": "<abstract evidence>"},
    "results_value": {"score": <float or null>, "reason": "<reason>", "evidence": "<abstract evidence>"},
    "novelty": {"score": <float or null>, "reason": "<reason>", "evidence": "<abstract evidence>"},
    "transferability": {"score": <float or null>, "reason": "<reason>", "evidence": "<abstract evidence>"}
  },
  "evidence_confidence": "<high|medium|low>",
  "recommendation": <"yes" or "no">,
  "summary": {{
    "tldr": "<one sentence>",
    "motivation": "<1-2 sentences>",
    "method": "<1-2 sentences>",
    "result": "<1-2 sentences>",
    "conclusion": "<1-2 sentences>"
  }},
  "keywords": ["<keyword1>", "<keyword2>", ...]
}}

Your analysis:"""

    def _load_prompt_template(self) -> Optional[str]:
        """Load prompt template from config/analysis_prompt.md.

        Returns the template string if the file exists, None otherwise.
        """
        from pathlib import Path

        template_path = (
            Path(self.config_dir) / "analysis_prompt.md"
            if hasattr(self, "config_dir")
            else Path("config") / "analysis_prompt.md"
        )
        if template_path.exists():
            try:
                with template_path.open("r", encoding="utf-8") as f:
                    content = f.read()
                logger.info(f"Loaded prompt template from {template_path}")
                return content
            except Exception as e:
                logger.warning(
                    f"Failed to load prompt template from {template_path}: {e}"
                )
        return None

    def _fill_prompt_template(self, template: str, **kwargs) -> str:
        """Fill {{variable}} placeholders in the template with actual values.

        Uses simple string replacement. Unknown placeholders are left as-is.
        """
        result = template
        for key, value in kwargs.items():
            placeholder = "{{" + key + "}}"
            result = result.replace(placeholder, str(value))
        return result

    def _reasoning_effort_kwarg(self) -> dict:
        """Return {'reasoning_effort': v} when configured (default 'low').

        deepseek-v4-flash is a reasoning model that keeps 'thinking' until it
        exhausts max_tokens, which produces EMPTY content for papers that
        trigger a long chain-of-thought and makes every call slow. Capping
        reasoning effort ('low') prevents the runaway and is much faster.
        """
        effort = getattr(self.config, "llm_reasoning_effort", "low")
        return {"reasoning_effort": effort} if effort else {}

    def _call_llm(
        self, prompt: str, max_retries: int = 5, max_tokens: int | None = None
    ) -> str:
        """Call LLM API with retry logic.

        All supported providers (openai, deepseek, azure, generic, local) use
        OpenAI-compatible API — they've all been initialised with the correct
        base_url in _initialize_llm_client, so we can call them uniformly.

        For providers that don't support response_format (e.g. some local
        models), we fall back to a plain text call and parse JSON manually.

        `max_tokens` overrides the configured budget (used when retrying an
        analysis whose JSON was truncated).
        """
        token_budget = max_tokens or getattr(self.config, "llm_max_tokens", 2500)
        for attempt in range(max_retries):
            try:
                # All providers use OpenAI-compatible chat completions
                try:
                    response = self.llm_client.chat.completions.create(
                        model=self.config.llm_model,
                        messages=[
                            {
                                "role": "system",
                                "content": "You are a research analysis assistant. Always respond with valid JSON.",
                            },
                            {"role": "user", "content": prompt},
                        ],
                        temperature=getattr(self.config, "llm_temperature", 0.1),
                        max_tokens=token_budget,
                        response_format={"type": "json_object"},
                        **self._reasoning_effort_kwarg(),
                    )
                except Exception:
                    # Fallback: some local/custom models don't support
                    # response_format and/or reasoning_effort
                    response = self.llm_client.chat.completions.create(
                        model=self.config.llm_model,
                        messages=[
                            {
                                "role": "system",
                                "content": "You are a research analysis assistant. Always respond with valid JSON.",
                            },
                            {"role": "user", "content": prompt},
                        ],
                        temperature=getattr(self.config, "llm_temperature", 0.1),
                        max_tokens=token_budget,
                    )
                content = response.choices[0].message.content
                if not content or not content.strip():
                    # DeepSeek intermittently returns EMPTY content (even with
                    # response_format=json_object). Treat it as a transient
                    # failure and retry — a subsequent attempt usually succeeds.
                    raise ValueError("LLM returned empty content")
                return content

            except Exception as e:
                logger.warning(
                    f"LLM call failed (attempt {attempt + 1}/{max_retries}): {e}"
                )
                if attempt < max_retries - 1:
                    time.sleep(2**attempt)  # Exponential backoff
                else:
                    raise

    def _parse_llm_response(
        self, response_text: str, paper_id: str, original_prompt: str | None = None
    ) -> PaperAnalysis:
        """Parse LLM response into PaperAnalysis object.

        Four-layer fallback:
          1. Direct parse (fenced code blocks stripped, truncated JSON repaired)
          2. Re-run the original analysis with a doubled token budget
          3. LLM retry asking it to reformat the previous answer as JSON
          4. Default score=0 result
        """
        data = self._try_parse_json(response_text, paper_id)
        if data is not None:
            return data

        # Layer 2: truncation is the usual culprit — ask for the same analysis
        # again with a larger budget and a shorter-field instruction.
        if original_prompt:
            logger.warning(
                f"JSON parse failed for {paper_id[:20]}... — retrying analysis "
                "with a larger token budget"
            )
            boosted = int(getattr(self.config, "llm_max_tokens", 2500)) * 2
            compact_prompt = (
                f"{original_prompt}\n\n"
                "IMPORTANT: reply with ONE compact JSON object only. "
                "Keep every string in `summary` under 60 words."
            )
            try:
                retry_response = self._call_llm(
                    compact_prompt, max_retries=2, max_tokens=boosted
                )
                data = self._try_parse_json(retry_response, paper_id)
                if data is not None:
                    logger.info(f"Analysis retry succeeded for {paper_id[:20]}...")
                    return data
            except Exception as e:
                logger.warning(f"Analysis retry failed for {paper_id[:20]}...: {e}")

        # Layer 3: last resort — ask the model to reformat its own output.
        logger.warning(
            f"JSON parse failed for {paper_id[:20]}... — requesting LLM retry"
        )
        retry_prompt = (
            "Your previous response was not valid JSON. "
            "Please respond with ONLY valid JSON, no markdown, no extra text.\n\n"
            f"Previous response:\n{response_text}"
        )
        try:
            retry_response = self._call_llm(retry_prompt, max_retries=3)
            data = self._try_parse_json(retry_response, paper_id)
            if data is not None:
                logger.info(f"LLM retry succeeded for {paper_id[:20]}...")
                return data
        except Exception as e:
            logger.warning(f"LLM retry also failed for {paper_id[:20]}...: {e}")

        # Final fallback: return default (score=0)
        logger.error(
            f"All JSON parse attempts failed for {paper_id[:20]}... — returning score=0"
        )
        return PaperAnalysis(
            paper_id=paper_id,
            relevance_score=0.0,
            recommendation=False,
            summary={
                "tldr": "Analysis failed",
                "motivation": "",
                "method": "",
                "result": "",
                "conclusion": "",
            },
            keywords=[],
        )

    def _try_parse_json(
        self, response_text: str, paper_id: str
    ) -> Optional[PaperAnalysis]:
        """Attempt to parse LLM response as JSON. Returns PaperAnalysis or None."""
        text = _strip_code_fence(response_text)

        # Layer 1: direct json.loads
        try:
            data = json.loads(text)
            return self._validate_and_build(data, paper_id)
        except (json.JSONDecodeError, ValueError, KeyError):
            pass

        # Layer 2: regex extract JSON block
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                data = json.loads(match.group())
                return self._validate_and_build(data, paper_id)
            except (json.JSONDecodeError, ValueError, KeyError):
                pass

        # Layer 3: repair JSON truncated mid-object
        repaired = _repair_truncated_json(text)
        if repaired is not None:
            try:
                return self._validate_and_build(repaired, paper_id)
            except (ValueError, KeyError):
                pass

        return None

    def _validate_and_build(self, data: dict, paper_id: str) -> PaperAnalysis:
        """Validate parsed JSON and build PaperAnalysis. Raises on failure."""
        required_fields = [
            "dimensions",
            "evidence_confidence",
            "recommendation",
            "summary",
        ]
        for field in required_fields:
            if field not in data:
                raise ValueError(f"Missing required field: {field}")

        dimensions = validate_dimensions(data["dimensions"])
        academic_score = calculate_academic_score(dimensions)

        # Convert recommendation string to boolean
        recommendation = academic_score >= 6.0

        # Ensure summary has all required fields
        summary = data.get("summary", {})
        required_summary_fields = [
            "tldr",
            "motivation",
            "method",
            "result",
            "conclusion",
        ]
        for field in required_summary_fields:
            if field not in summary:
                summary[field] = ""

        # Get keywords
        keywords = data.get("keywords", [])
        if not isinstance(keywords, list):
            keywords = []

        # Get direction
        direction = data.get("direction", "")
        if not direction:
            direction = "General / Other"

        return PaperAnalysis(
            paper_id=paper_id,
            relevance_score=academic_score,
            dimensions=dimensions,
            evidence_confidence=data["evidence_confidence"],
            recommendation=recommendation,
            summary=summary,
            keywords=keywords,
            direction=direction,
        )

    def analyze_papers_batch(
        self, papers: List[Paper], research_directions: str
    ) -> List[PaperAnalysis]:
        """
        Analyze multiple papers with rate limiting and LLM analysis cache.

        Cache key: paper.id (already deduplicated).
        Cache lookup is performed first; only cache misses call the LLM API.

        Args:
            papers: List of papers to analyze
            research_directions: Research interests as string

        Returns:
            List of PaperAnalysis objects
        """
        if not papers:
            return []

        cache_hits = 0
        cache_misses = 0

        analyses: List[PaperAnalysis] = []
        for i, paper in enumerate(papers):
            try:
                # ── Cache lookup ──────────────────────────────────
                cache_key = f"analysis-v{ANALYSIS_CACHE_VERSION}:{paper.id}"
                cached = self._cache.get(cache_key)
                if cached is not None:
                    # Restore from cache
                    cached_analysis = cached["analysis"]
                    analysis = PaperAnalysis(
                        paper_id=cached_analysis["paper_id"],
                        relevance_score=cached_analysis["relevance_score"],
                        dimensions=cached_analysis.get("dimensions", {}),
                        evidence_confidence=cached_analysis.get(
                            "evidence_confidence", "low"
                        ),
                        analysis_version=cached_analysis.get("analysis_version", 1),
                        recommendation=cached_analysis["recommendation"],
                        summary=cached_analysis["summary"],
                        keywords=cached_analysis.get("keywords", []),
                        direction=cached_analysis.get("direction", ""),
                    )
                    # Still assign tags (tag assignment doesn't call LLM)
                    self._assign_tags_to_paper(paper, analysis.keywords)
                    analyses.append(analysis)
                    cache_hits += 1
                    logger.info(
                        f"Cache HIT [{cache_hits}]: {paper.title[:50]}... → score={analysis.relevance_score}"
                    )
                    continue

                # ── Cache miss → call LLM ─────────────────────────
                cache_misses += 1
                # Rate limiting: 1 request per second
                if i > 0 and cache_misses > 1:
                    time.sleep(1)

                # Prepare prompt
                prompt = self._create_analysis_prompt(paper, research_directions)

                # Call LLM
                response = self._call_llm(prompt)

                # Parse response
                analysis = self._parse_llm_response(response, paper.id, prompt)

                # Store in cache
                self._cache.put(cache_key, prompt, response, analysis)

                # Assign tags
                self._assign_tags_to_paper(paper, analysis.keywords)
                analyses.append(analysis)

                # Log progress
                if (i + 1) % 5 == 0 or i == len(papers) - 1:
                    logger.info(
                        f"Progress: {i + 1}/{len(papers)} papers (cache hits: {cache_hits}, misses: {cache_misses})"
                    )

            except Exception as e:
                logger.error(f"Failed to analyze paper {paper.id}: {e}")
                # Add a failed analysis marker (don't cache failures)
                analyses.append(
                    PaperAnalysis(
                        paper_id=paper.id,
                        relevance_score=0.0,
                        recommendation=False,
                        summary={
                            "tldr": f"Analysis failed: {str(e)[:50]}",
                            "motivation": "",
                            "method": "",
                            "result": "",
                            "conclusion": "",
                        },
                        keywords=[],
                    )
                )

        logger.info(
            f"Completed analysis of {len(analyses)} papers "
            f"(cache hits: {cache_hits}, misses: {cache_misses}, "
            f"cache size: {self._cache.size})"
        )
        return analyses

    def filter_and_rank_papers(
        self, papers: List[Paper], analyses: List[PaperAnalysis]
    ) -> List[tuple[Paper, PaperAnalysis]]:
        """
        Filter and rank papers based on analysis results.

        Args:
            papers: List of papers
            analyses: Corresponding analyses

        Returns:
            List of (paper, analysis) tuples sorted by relevance score (descending)
        """
        # Create mapping from paper ID to paper
        paper_dict = {paper.id: paper for paper in papers}

        # Combine papers with analyses
        paper_analyses = []
        for analysis in analyses:
            paper = paper_dict.get(analysis.paper_id)
            if paper:
                paper_analyses.append((paper, analysis))

        # Filter by minimum relevance score
        filtered = [
            (p, a)
            for p, a in paper_analyses
            if a.relevance_score >= self.config.min_relevance_score
        ]

        # Sort by relevance score (descending)
        filtered.sort(key=lambda x: x[1].relevance_score, reverse=True)

        logger.info(
            f"Filtered {len(paper_analyses)} papers to {len(filtered)} with score >= {self.config.min_relevance_score}"
        )

        return filtered
