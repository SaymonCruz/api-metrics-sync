FROM python:3.12-slim AS test
WORKDIR /app
COPY metrics_sync metrics_sync
COPY tests tests
RUN python -m unittest discover -s tests -v
FROM python:3.12-slim
WORKDIR /app
COPY --from=test /app/metrics_sync metrics_sync
RUN mkdir /data && chown 10001:10001 /data
USER 10001:10001
VOLUME ["/data"]
ENTRYPOINT ["python", "-m", "metrics_sync"]
