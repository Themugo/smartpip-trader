FROM python:3.11-slim

# Security: Create non-root user
# ConfigService initializes its local encryption key under ~/.smartpip.
# A system user without an owned home cannot start the application.
RUN groupadd -r smartpip && useradd -r -g smartpip -m -d /home/smartpip -s /usr/sbin/nologin smartpip \
    && chmod 700 /home/smartpip
ENV HOME=/home/smartpip

WORKDIR /app

# Install system dependencies (minimal)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    curl \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# Copy requirements
COPY requirements.txt .

# Install Python dependencies with security best practices
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY . .

# Create data directory with proper permissions
RUN mkdir -p /app/data && \
    mkdir -p /app/logs && \
    chown -R smartpip:smartpip /app

# Security: Set ownership to non-root user
USER smartpip

# No world-writable runtime directories. Other legacy research paths remain
# owned by this non-root user until their persistence locations are consolidated.
RUN chmod 750 /app/data /app/logs

# Expose port (standardized to 8080 for containerized deployments)
EXPOSE 8080

# Security: Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8080/api/health || exit 1

# Run application with security considerations
# PORT is read from environment, defaults to 8080
CMD ["sh", "-c", "umask 077; exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --limit-concurrency 100"]
