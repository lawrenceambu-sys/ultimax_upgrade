FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080 DATABASE_PATH=/data/dockets.sqlite3
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt && groupadd --system ultimax && useradd --system --gid ultimax --home-dir /app ultimax && mkdir -p /data && chown ultimax:ultimax /data
COPY ["app.py", "serve.py", "backup.py", "ULTIMAX Delivery Docket.html", "./"]
COPY templates/ templates/
COPY static/ static/
USER ultimax
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/healthz',timeout=3)"
CMD ["python", "serve.py"]
