FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY configs ./configs
COPY samples ./samples

EXPOSE 8000

CMD ["uvicorn", "canonical_report.api:app", "--host", "0.0.0.0", "--port", "8000"]
