FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home app && chown app:app /app
COPY --chown=app:app . .
USER app
RUN python manage.py collectstatic --noinput
EXPOSE 8000
CMD ["sh", "-ec", "python manage.py migrate --noinput && python manage.py seed_demo && exec gunicorn variantlab.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 120 --no-control-socket"]
