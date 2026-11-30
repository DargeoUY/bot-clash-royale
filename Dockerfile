FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd -g 10001 royale && useradd -r -u 10001 -g royale royale \
    && install -d -m 0700 -o royale -g royale /app/data
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py worker.py passenger_wsgi.py ./
COPY royale ./royale
USER royale
EXPOSE 18080
CMD ["waitress-serve", "--listen=0.0.0.0:18080", "--threads=8", "app:app"]
