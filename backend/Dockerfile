FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DJANGO_SETTINGS_MODULE=config.settings
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
ADD --checksum=sha256:98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5 --chmod=0444 https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx /opt/voice-models/campplus.onnx
ADD --checksum=sha256:9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6 --chmod=0444 https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx /opt/voice-models/silero_vad.onnx
ADD --checksum=sha256:24615ee884c897d9d2ba09bb4d30da6bb1b15e685065962db5b02e76e4996488 https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2 /tmp/segmentation.tar.bz2
RUN python -m tarfile -e /tmp/segmentation.tar.bz2 /tmp/segmentation \
    && cp /tmp/segmentation/sherpa-onnx-pyannote-segmentation-3-0/model.onnx /opt/voice-models/ \
    && cp /tmp/segmentation/sherpa-onnx-pyannote-segmentation-3-0/LICENSE /opt/voice-models/pyannote-LICENSE \
    && rm -r /tmp/segmentation /tmp/segmentation.tar.bz2 \
    && chmod 0555 /opt/voice-models && useradd --create-home app && install -d -o app -g app /srv/uploads
COPY config ./config
COPY voice ./voice
COPY --from=shift_data *.json /frontend/app/shift/data/
COPY --from=drivee_reader feed_snapshots_reader.py /app/drivee_reader/feed_snapshots_reader.py
USER app
CMD ["sh", "-ec", "python -m django migrate --noinput && exec uvicorn config.asgi:application --host 0.0.0.0 --port 8000 --no-proxy-headers"]

FROM base AS local
USER root
RUN pip install --no-cache-dir vosk==0.3.45
ADD --checksum=sha256:961d5ff98a17f4aa6de69864d0aa71fa5bac682301d2b5d17a3f24c5c99a46d4 https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip /tmp/vosk-model.zip
RUN python -m zipfile -e /tmp/vosk-model.zip /opt/voice-models && rm /tmp/vosk-model.zip
USER app

FROM base AS production
