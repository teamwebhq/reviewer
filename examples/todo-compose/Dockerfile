FROM python:3.14-slim
WORKDIR /app
RUN pip install --no-cache-dir flask gunicorn "psycopg[binary]" redis
COPY app.py seed.sql ./
CMD ["gunicorn", "-b", "0.0.0.0:3000", "app:create_app()"]
