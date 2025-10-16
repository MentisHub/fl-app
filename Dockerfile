FROM flwr/superexec:1.22.0

WORKDIR /app

COPY --chown=app:app pyproject.toml .

RUN python -m pip install --no-cache-dir -e .

COPY --chown=app:app src/ src/

ENTRYPOINT ["flower-superexec"]
