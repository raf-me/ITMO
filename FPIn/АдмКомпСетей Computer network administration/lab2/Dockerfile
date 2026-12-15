ARG BASE=debian:trixie-slim
FROM ${BASE}
ENTRYPOINT []
RUN rm -f /etc/apt/sources.list.d/pgdg.list
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ansible-core curl ca-certificates openssl python3-apt
