FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir --index-url "${PIP_INDEX_URL}" -r requirements.txt

COPY backend/ .
RUN chmod +x /app/docker-entrypoint.sh

EXPOSE 8010

ENTRYPOINT ["/app/docker-entrypoint.sh"]
CMD ["serve", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8010", "--no-access-log"]
