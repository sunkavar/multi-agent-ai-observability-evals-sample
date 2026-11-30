# Plain application image: observability comes from the ADOT init container at runtime.
FROM public.ecr.aws/docker/library/python:3.12-slim
WORKDIR /app
COPY services/hours-svc/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY services/hours-svc/app ./app
RUN useradd -m -u 1000 app
USER app
EXPOSE 8080
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
