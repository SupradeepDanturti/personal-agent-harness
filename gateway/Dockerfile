FROM python:3.12.12-slim
RUN pip install --no-cache-dir "litellm[proxy]==1.113.4" && groupadd --gid 10001 gateway && useradd --uid 10001 --gid 10001 --create-home gateway && mkdir /tokens && chown gateway:gateway /tokens
USER 10001:10001
ENV HOME=/home/gateway CHATGPT_TOKEN_DIR=/tokens CHATGPT_AUTH_FILE=auth.json LITELLM_TELEMETRY=false
ENTRYPOINT ["litellm"]
