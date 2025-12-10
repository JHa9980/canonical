FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app/src

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Install fontconfig so fc-cache is available, then register bundled font
RUN apt-get update && apt-get install -y --no-install-recommends fontconfig && rm -rf /var/lib/apt/lists/*
# Copy bundled Nanum Gothic font for PDF rendering
COPY fonts/NanumGothic.ttf /usr/share/fonts/truetype/custom/NanumGothic.ttf
RUN fc-cache -fv

COPY src ./src
COPY configs ./configs

EXPOSE 8000

CMD ["uvicorn", "canonical_report.api:app", "--host", "0.0.0.0", "--port", "8000"]
