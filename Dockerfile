FROM python:3.13-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends libcairo2 fontconfig fonts-open-sans tesseract-ocr tesseract-ocr-por && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
ENV PASTA_DADOS=/dados
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
