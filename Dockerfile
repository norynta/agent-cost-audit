FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY agent_cost_audit ./agent_cost_audit

RUN pip install --no-cache-dir --no-build-isolation .

EXPOSE 8787

ENTRYPOINT ["agent-cost-audit", "proxy", "--host", "0.0.0.0", "--port", "8787"]
