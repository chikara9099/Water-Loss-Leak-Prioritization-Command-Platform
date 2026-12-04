# Build from the repo root: docker build -f backend/Dockerfile .
FROM python:3.12-slim

WORKDIR /app
# lightgbm (advisory explainer model) needs the OpenMP runtime, which the slim image lacks
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ .
COPY datagen/ ./datagen/

# api and intel use the same image, compose sets the command
CMD ["uvicorn", "app.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
