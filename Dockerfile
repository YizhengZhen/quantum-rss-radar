# Quantum RSS Radar - AI-assisted daily academic research tracking system
# Multi-stage Docker build for production

# Stage 1: Builder
FROM python:3.11-slim AS builder

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    curl \
    ruby-full \
    build-essential \
    zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Copy requirements first for better caching
COPY requirements.txt .

# Install Python dependencies
RUN pip install --user --no-cache-dir -r requirements.txt

COPY jekyll_site/Gemfile ./jekyll_site/Gemfile
RUN gem install bundler && \
    cd jekyll_site && \
    bundle config set path /usr/local/bundle && \
    bundle install

# Stage 2: Runtime
FROM python:3.11-slim AS runtime

# Install runtime dependencies
RUN apt-get update && apt-get install -y \
    curl \
    ruby-full \
    && rm -rf /var/lib/apt/lists/*

RUN gem install bundler

# Create non-root user
RUN useradd -m -u 1000 quantum && \
    mkdir -p /app && \
    chown quantum:quantum /app

# Switch to non-root user
USER quantum

# Set working directory
WORKDIR /app

# Copy Python dependencies from builder
COPY --from=builder --chown=quantum:quantum /root/.local /home/quantum/.local
COPY --from=builder --chown=quantum:quantum /usr/local/bundle /usr/local/bundle

# Add .local/bin to PATH
ENV PATH=/home/quantum/.local/bin:$PATH
ENV BUNDLE_PATH=/usr/local/bundle
ENV JEKYLL_SITE_DIR=/app/jekyll_site/_site

# Copy application code
COPY --chown=quantum:quantum . .

# Create necessary directories
RUN mkdir -p data/raw data/all data/reports && \
    chown -R quantum:quantum data

# Health check
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8000/api/health || exit 1

CMD ["sh", "-c", "cd jekyll_site && bundle exec jekyll build && cd /app && uvicorn src.api:app --host 0.0.0.0 --port 8000"]

# Expose port for web server (if running web interface)
EXPOSE 8000