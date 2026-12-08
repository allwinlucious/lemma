FROM python:3.9-slim
RUN apt-get update && apt-get install -y --no-install-recommends git procps \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "pytest==8.*"
RUN git config --global user.name lemma-test \
    && git config --global user.email lemma-test@example.invalid
WORKDIR /src
