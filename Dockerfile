FROM python:3.12-slim

# Install system dependencies for playwright (chromium) and weasyprint
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    libpango-1.0-0 \
    libcairo2 \
    libgdk-pixbuf2.0-0 \
    libffi-dev \
    fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy deps first for layer caching
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
RUN playwright install chromium --with-deps

# Copy source
COPY . .

# DATA_DIR is provided at runtime via volume; do not bake data into image
ENV DATA_DIR=/data
