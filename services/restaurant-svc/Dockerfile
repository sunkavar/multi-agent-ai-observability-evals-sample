# Plain application image: observability comes from the ADOT init container at runtime
# (PYTHONPATH injection). The only OpenTelemetry package here is opentelemetry-api, which FastAPI
# requires; requirements.in pins it to the version ADOT ships.
FROM public.ecr.aws/docker/library/python:3.12-slim
WORKDIR /app
COPY services/restaurant-svc/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY services/restaurant-svc/app ./app
COPY data/landmarks.json ./landmarks.json
RUN useradd -m -u 1000 app
USER app
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
