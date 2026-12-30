FROM python:3.12-slim

ARG DENO_VERSION=2.9.10

RUN apt-get update && apt-get install -y \
    ffmpeg \
    libchromaprint-tools \
    curl \
    unzip \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

RUN curl -fsSL "https://github.com/denoland/deno/releases/download/v${DENO_VERSION}/deno-x86_64-unknown-linux-gnu.zip" -o /tmp/deno.zip \
    && unzip -q -o /tmp/deno.zip -d /usr/local/bin \
    && rm -f /tmp/deno.zip \
    && deno --version

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 4534

CMD ["uvicorn", "app.server:app", "--host", "0.0.0.0", "--port", "4534"]
