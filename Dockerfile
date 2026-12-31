FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

ENV PLAYWRIGHT_BROWSERS_PATH=/opt/catalog-browsers
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 \
       tesseract-ocr tesseract-ocr-spa tesseract-ocr-eng tesseract-ocr-fra tesseract-ocr-por tesseract-ocr-deu \
    && python -m playwright install --with-deps firefox \
    && useradd --system --no-create-home --shell /usr/sbin/nologin catalogreader \
    && chmod -R a+rX /opt/catalog-browsers

COPY app ./app
COPY hotel_guest_assistant_agent_openai.py .

USER catalogreader
RUN python -I app/services/catalog_browser.py --check
USER root

EXPOSE 8000

CMD ["sh", "-c", "gunicorn app.main:app --worker-class uvicorn.workers.UvicornWorker --workers ${WEB_CONCURRENCY:-2} --bind 0.0.0.0:${PORT:-8000} --timeout ${WORKER_TIMEOUT_SECONDS:-60}"]
