FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1             PYTHONUNBUFFERED=1             PYTHONPATH=/app/src
ENV PYTHONNOUSERSITE=1
ENV AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED=false \
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=false

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade "pip>=26.0" \
    && pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8088

CMD ["python", "-m", "aca_hosted.server", "--protocol", "responses"]
