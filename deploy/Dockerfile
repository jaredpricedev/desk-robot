FROM python:3.12-slim

WORKDIR /app

# System libraries for OpenCV/audio/espeak fallback on Linux hosts
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 libglib2.0-0 libportaudio2 espeak-ng \
    && rm -rf /var/lib/apt/lists/*

COPY server/requirements.txt /app/server/requirements.txt
RUN pip install --no-cache-dir -r /app/server/requirements.txt

COPY server /app/server
COPY web /app/web

WORKDIR /app/server
ENV PYTHONUNBUFFERED=1
EXPOSE 8765 8767

CMD ["python", "-u", "-m", "brain.main"]
