FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=10000 \
    DATABASE_PATH=/data/dockets.sqlite3

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt
COPY ["app.py", "serve.py", "ULTIMAX Delivery Docket.html", "./"]
COPY templates ./templates
COPY static ./static

EXPOSE 10000
CMD ["python", "serve.py"]
