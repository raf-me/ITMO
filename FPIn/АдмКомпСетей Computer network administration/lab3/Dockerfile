FROM postgres:15
RUN rm -f /etc/apt/sources.list.d/pgdg.list && apt-get update && apt-get install -y --no-install-recommends \
    patroni python3-kazoo python3-psycopg2 curl \
    && rm -rf /var/lib/apt/lists/*
COPY postgres0.yml postgres1.yml /
USER postgres
