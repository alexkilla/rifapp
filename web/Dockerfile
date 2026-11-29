FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY rifapp_web ./rifapp_web
ENV DATABASE_PATH=/data/rifapp.db MEDIA_DIR=/data/media
VOLUME /data
EXPOSE 8000
CMD ["uvicorn", "rifapp_web.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
