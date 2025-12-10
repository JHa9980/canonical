FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Install Korean-capable fonts (Nanum family) for PDF rendering
RUN apt-get update && \
    apt-get install -y --no-install-recommends fonts-nanum fonts-nanum-coding fonts-nanum-extra && \
    rm -rf /var/lib/apt/lists/*

COPY src ./src
COPY configs ./configs
RUN mkdir -p /app/samples

EXPOSE 8000

CMD ["uvicorn", "canonical_report.api:app", "--host", "0.0.0.0", "--port", "8000"]
