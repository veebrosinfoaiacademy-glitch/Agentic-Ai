# Used by deploy/k8s. Render does not use this file.
FROM python:3.13-slim
WORKDIR /app
# Build with --build-arg REQUIREMENTS=requirements-optional.txt for Neo4j,
# DeepEval and CrewAI.
ARG REQUIREMENTS=requirements.txt
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r "$REQUIREMENTS"
COPY app ./app
COPY sample_data ./sample_data
RUN useradd --create-home --uid 10001 app
USER 10001
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
