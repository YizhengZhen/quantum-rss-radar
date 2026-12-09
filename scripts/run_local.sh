#!/bin/bash
# Quantum RSS Radar - Local Execution Script
# Run the full pipeline locally for testing and development

set -e  # Exit on error

echo "🚀 Quantum RSS Radar - Local Pipeline"
echo "====================================="

# Check if we're in the correct directory
if [ ! -f "pyproject.toml" ]; then
    echo "Error: Please run this script from the project root directory"
    exit 1
fi

# Check for required configuration files
echo "Checking configuration files..."
# Check for .env file
if [ ! -f ".env" ]; then
    echo "Warning: .env file not found"
    echo "Copying from example configuration..."
    cp .env.example .env
    echo "Please edit .env file with your API keys and settings"
    echo "Required: LLM_API_KEY"
    echo "Optional: LLM_BASE_URL, LLM_MODEL, and other settings"
    exit 1
fi

if [ ! -f "config/research_directions.md" ]; then
    echo "Error: config/research_directions.md not found"
    echo "Please create this file with your research interests"
    exit 1
fi

if [ ! -f "config/rss_sources.yaml" ]; then
    echo "Error: config/rss_sources.yaml not found"
    echo "Please create this file with your RSS feed configurations"
    exit 1
fi

# Create data directories if they don't exist
echo "Setting up data directories..."
mkdir -p data/raw data/all data/reports

echo "Checking dependencies..."
command -v uv >/dev/null || {
    echo "Error: uv is required. Install it from https://docs.astral.sh/uv/"
    exit 1
}
export UV_PROJECT_ENVIRONMENT="${UV_PROJECT_ENVIRONMENT:-$HOME/.venvs/qrss}"
uv venv --python 3.11 "$UV_PROJECT_ENVIRONMENT"
uv sync

if [ -f "$UV_PROJECT_ENVIRONMENT/bin/activate" ]; then
    source "$UV_PROJECT_ENVIRONMENT/bin/activate"
elif [ -f "$UV_PROJECT_ENVIRONMENT/Scripts/activate" ]; then
    source "$UV_PROJECT_ENVIRONMENT/Scripts/activate"
else
    echo "Error: Could not find virtual environment activation script at $UV_PROJECT_ENVIRONMENT"
    exit 1
fi

# Run the pipeline
echo "Starting Quantum RSS Radar pipeline..."
echo "--------------------------------------"

python -m src.orchestrator_jekyll --format all

echo "--------------------------------------"
echo "✅ Pipeline completed successfully!"

# Show output locations
echo ""
echo "📁 Outputs:"
echo "  - JSONL: data/all/quantum_rss_radar_YYYY-MM-DD_HHMMSS.jsonl (every paper = 1 line)"
echo "  - Report: data/reports/report_YYYY-MM-DD_HHMMSS.md (all papers, sorted by score)"
echo "  - Jekyll: jekyll_site/_data/papers.json (auto-copied from latest JSONL)"
echo ""
echo "To preview the Jekyll website:"
echo "  cd jekyll_site"
echo "  bundle exec jekyll serve"
echo "  Then open http://localhost:4000"
echo ""
echo "To run in test mode (limited papers, no API cost):"
echo "  python -m src.orchestrator_jekyll --test"
echo ""

# Deactivate virtual environment
deactivate

echo "✨ Done!"