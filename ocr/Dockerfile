FROM python:3.12.16-slim AS engine
RUN apt-get update && apt-get install -y --no-install-recommends \
      tesseract-ocr tesseract-ocr-fas poppler-utils \
    && rm -rf /var/lib/apt/lists/*
ENV OMP_THREAD_LIMIT=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY service.py .

FROM engine AS evaluation
RUN apt-get update && apt-get install -y --no-install-recommends \
      fonts-dejavu-core pango1.0-tools \
    && rm -rf /var/lib/apt/lists/*
COPY compare.py .
USER 65534:65534
CMD ["python", "compare.py"]

FROM engine AS service
USER 65534:65534
CMD ["python", "service.py"]
