FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY server/ /app/server/
ENV PYTHONUNBUFFERED=1
EXPOSE 8098
CMD ["python3", "-u", "/app/server/watch_social.py"]
