FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --only-binary=:all: -r requirements.txt && python -m pip check
COPY vacancy_pipeline/ ./vacancy_pipeline/
USER 10001:10001
EXPOSE 8765
HEALTHCHECK --interval=10s --timeout=4s --start-period=15s --retries=3 CMD ["python","-c","from urllib.request import urlopen; urlopen('http://127.0.0.1:8765/health',timeout=3).read()"]
CMD ["python","-m","vacancy_pipeline.server","--container"]
