# Лабораторная работа №3. HA Postgres Cluster

## Цель работы

Развернуть кластер PostgreSQL из двух узлов, проверить репликацию и настроить подключение через HAProxy. Проверить доступность базы после остановки лидера и синхронизацию вернувшегося узла.

**Окружение:** macOS, Docker Desktop, PostgreSQL 15.20, Patroni 4.0.7, ZooKeeper 3.9, HAProxy 3.0.32, psql 18.3.

---

## Часть 1. Запуск PostgreSQL

### 1.1. Подготовка Dockerfile

В [Dockerfile](Dockerfile) на основе `postgres:15` установили Patroni, драйвер PostgreSQL и клиент ZooKeeper. В образ скопировали конфигурации обоих узлов. Процесс Patroni запускается от пользователя `postgres`.

```dockerfile
FROM postgres:15
RUN rm -f /etc/apt/sources.list.d/pgdg.list && apt-get update && apt-get install -y --no-install-recommends \
    patroni python3-kazoo python3-psycopg2 curl \
    && rm -rf /var/lib/apt/lists/*
COPY postgres0.yml postgres1.yml /
USER postgres
```

### 1.2. Настройка Docker Compose

В [docker-compose.yml](docker-compose.yml) описали ZooKeeper, два узла PostgreSQL и HAProxy. Для каждого узла создали отдельный том. На MacBook порты 5432, 5433 и 7000 были заняты, поэтому для внешних подключений выбрали другие порты.

| Сервис | Адрес в сети Docker | Адрес на MacBook |
|---|---|---|
| Первый узел | `pg-master:5432` | `127.0.0.1:15433` |
| Второй узел | `pg-slave:5432` | `127.0.0.1:15434` |
| HAProxy | `postgres_entrypoint:5432` | `127.0.0.1:15432` |
| Статистика HAProxy | `haproxy:7000` | `127.0.0.1:17000` |
| ZooKeeper | `zoo:2181` | Только внутри сети Docker |

Итоговый файл после добавления HAProxy в третьей части:

```yaml
name: lab03-ac
services:
  zoo:
    image: zookeeper:3.9
    hostname: zoo
    restart: unless-stopped
    environment:
      ZOO_TICK_TIME: 2000
    volumes:
      - zoo-data:/data
      - zoo-log:/datalog
  pg-master:
    build: .
    image: lab3-postgres:local
    hostname: pg-master
    restart: unless-stopped
    depends_on: [zoo]
    expose: ["8008"]
    ports: ["127.0.0.1:15433:5432"]
    volumes: ["pg-master:/var/lib/postgresql/data"]
    command: ["patroni", "/postgres0.yml"]
  pg-slave:
    image: lab3-postgres:local
    pull_policy: never
    hostname: pg-slave
    restart: unless-stopped
    depends_on: [zoo]
    expose: ["8008"]
    ports: ["127.0.0.1:15434:5432"]
    volumes: ["pg-slave:/var/lib/postgresql/data"]
    command: ["patroni", "/postgres1.yml"]
  haproxy:
    image: haproxy:3.0
    restart: unless-stopped
    hostname: postgres_entrypoint
    networks:
      default:
        aliases: [postgres_entrypoint]
    depends_on: [pg-master, pg-slave, zoo]
    ports:
      - "127.0.0.1:15432:5432"
      - "127.0.0.1:17000:7000"
    volumes:
      - ./haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro
volumes:
  pg-master:
  pg-slave:
  zoo-data:
  zoo-log:
```

### 1.3. Настройка Patroni

Для двух узлов указали общее имя кластера `my_cluster` и адрес ZooKeeper `zoo:2181`. Включили синхронную репликацию. Время жизни блокировки лидера установили равным 30 секундам.

Конфигурация первого узла [postgres0.yml](postgres0.yml):

```yaml
scope: my_cluster
name: postgresql0
restapi:
  listen: 0.0.0.0:8008
  connect_address: pg-master:8008
zookeeper:
  hosts: [zoo:2181]
bootstrap:
  dcs:
    ttl: 30
    loop_wait: 10
    retry_timeout: 10
    maximum_lag_on_failover: 10485760
    synchronous_mode: true
    synchronous_mode_strict: false
    postgresql:
      use_pg_rewind: true
      use_slots: true
      parameters:
        wal_level: replica
        hot_standby: "on"
        wal_keep_size: 128MB
        max_wal_senders: 10
        max_replication_slots: 10
        wal_log_hints: "on"
  initdb:
    - encoding: UTF8
    - data-checksums
  pg_hba:
    - local all all trust
    - host replication replicator 0.0.0.0/0 scram-sha-256
    - host all all 0.0.0.0/0 scram-sha-256
postgresql:
  listen: 0.0.0.0:5432
  connect_address: pg-master:5432
  data_dir: /var/lib/postgresql/data/postgresql0
  bin_dir: /usr/lib/postgresql/15/bin
  pgpass: /tmp/pgpass0
  authentication:
    replication:
      username: replicator
      password: rep-pass
    superuser:
      username: postgres
      password: postgres
  parameters:
    unix_socket_directories: /tmp
watchdog:
  mode: "off"
```

В [postgres1.yml](postgres1.yml) изменили имя узла, адреса PostgreSQL и REST API, путь к данным и файл паролей. Получили следующие различия:

```bash
diff -u postgres0.yml postgres1.yml
```

```diff
--- postgres0.yml
+++ postgres1.yml
@@ -1,6 +1,6 @@
 scope: my_cluster
-name: postgresql0
+name: postgresql1
 restapi:
   listen: 0.0.0.0:8008
-  connect_address: pg-master:8008
+  connect_address: pg-slave:8008
 zookeeper:
@@ -34,6 +34,6 @@
   listen: 0.0.0.0:5432
-  connect_address: pg-master:5432
-  data_dir: /var/lib/postgresql/data/postgresql0
+  connect_address: pg-slave:5432
+  data_dir: /var/lib/postgresql/data/postgresql1
   bin_dir: /usr/lib/postgresql/15/bin
-  pgpass: /tmp/pgpass0
+  pgpass: /tmp/pgpass1
   authentication:
```

### 1.4. Запуск и проверка ролей

Собрали общий образ, затем запустили ZooKeeper, первый и второй узлы.

```bash
docker compose build pg-master
docker compose up -d zoo pg-master
docker compose up -d pg-slave
docker compose exec -T zoo zkServer.sh status
```

```text
ZooKeeper JMX enabled by default
Using config: /conf/zoo.cfg
Client port found: 2181. Client address: localhost. Client SSL: false.
Mode: standalone
```

Проверили роли через `patronictl`.

```bash
docker compose exec -T pg-master patronictl -c /postgres0.yml list
```

```text
+ Cluster: my_cluster (7719518625065746455) ---------+----+-----------+
| Member      | Host      | Role         | State     | TL | Lag in MB |
+-------------+-----------+--------------+-----------+----+-----------+
| postgresql0 | pg-master | Leader       | running   |  1 |           |
| postgresql1 | pg-slave  | Sync Standby | streaming |  1 |         0 |
+-------------+-----------+--------------+-----------+----+-----------+
```

Лидером стал `postgresql0`. Узел `postgresql1` подключился как синхронная реплика. В столбце `Lag in MB` указано нулевое отставание.

---

## Часть 2. Проверка репликации

### 2.1. Подключение к обоим узлам

В двух вкладках Терминала открыли подключения к базе `postgres`. Для обоих узлов использовали пользователя `postgres`.

```bash
psql -h 127.0.0.1 -p 15433 -U postgres -d postgres
```

```bash
psql -h 127.0.0.1 -p 15434 -U postgres -d postgres
```

### 2.2. Создание таблицы и добавление данных на лидере

В первом подключении функция `pg_is_in_recovery()` вернула `f`. Создали таблицу `lab3` и добавили строку с идентификатором 1.

```sql
SELECT pg_is_in_recovery();
```

```text
 pg_is_in_recovery
-------------------
 f
(1 row)
```

```sql
CREATE TABLE lab3 (id int PRIMARY KEY, note text);
```

```text
CREATE TABLE
```

```sql
INSERT INTO lab3 VALUES (1, 'before failover');
```

```text
INSERT 0 1
```

```sql
SELECT * FROM lab3;
```

```text
 id |      note
----+-----------------
  1 | before failover
(1 row)
```

### 2.3. Чтение с реплики и проверка запрета записи

Во втором подключении проверили роль узла, прочитали содержимое таблицы и попробовали вставить строку с идентификатором 2.

```sql
SELECT pg_is_in_recovery();
```

```text
 pg_is_in_recovery
-------------------
 t
(1 row)
```

```sql
SELECT * FROM lab3;
```

```text
 id |      note
----+-----------------
  1 | before failover
(1 row)
```

```sql
INSERT INTO lab3 VALUES (2, 'on replica');
```

```text
ERROR:  cannot execute INSERT in a read-only transaction
```

На реплике появились таблица и первая строка. Попытку записи PostgreSQL отклонил, поскольку сервер находился в режиме восстановления и принимал только запросы на чтение.

---

## Часть 3. Настройка HAProxy

### 3.1. Единая точка подключения

В Docker Compose добавили сервис `haproxy` с сетевым именем `postgres_entrypoint`. Клиент подключается к одному адресу независимо от того, какой узел сейчас принимает запись.

### 3.2. Проверка роли узла

В [haproxy.cfg](haproxy.cfg) настроили запрос `GET /primary` к REST API Patroni на порту 8008. Лидер возвращает код 200, реплика — 503. Интервал проверок составляет три секунды. Для исключения узла нужны три неудачные проверки подряд, для возврата — две успешные.

```haproxy
global
    maxconn 100
    log stdout format raw local0
defaults
    log global
    mode tcp
    retries 3
    timeout client 30m
    timeout connect 4s
    timeout server 30m
    timeout check 5s
listen stats
    mode http
    bind *:7000
    stats enable
    stats uri /
listen postgres
    bind *:5432
    option httpchk GET /primary
    http-check expect status 200
    default-server inter 3s fall 3 rise 2 on-marked-down shutdown-sessions
    server pg-master pg-master:5432 maxconn 100 check port 8008
    server pg-slave pg-slave:5432 maxconn 100 check port 8008
```

### 3.3. Запуск и проверка HAProxy

```bash
docker compose up -d
docker compose ps
docker compose logs haproxy
docker compose exec -T haproxy haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg
```

На [странице статистики](http://localhost:17000/) узел `pg-master` получил статус `UP`. У `pg-slave` отображался `DOWN`, поскольку он не был лидером. В это время реплика продолжала получать изменения.

![Статистика HAProxy до остановки лидера](../images/lab3/haproxy-before.png)

*Рисунок 1 – Статистика HAProxy до остановки лидера*

### 3.4. Подключение через HAProxy

```bash
psql -h 127.0.0.1 -p 15432 -U postgres -d postgres
```

```sql
SELECT inet_server_addr(), pg_is_in_recovery();
```

```text
 inet_server_addr | pg_is_in_recovery
------------------+-------------------
 172.23.0.4       | f
(1 row)
```

```sql
SELECT * FROM lab3;
```

```text
 id |      note
----+-----------------
  1 | before failover
(1 row)
```

Соединение установилось с узлом `172.23.0.4`. Запрос вернул первую строку таблицы.

---

## Задание

### 1. Остановка лидера

#### 1.1. Проверка доступности базы

Убедились, что лидером остаётся `pg-master`. Остановили его и повторили подключение через порт 15432.

```bash
docker compose exec -T pg-master patronictl -c /postgres0.yml list
docker compose stop pg-master
PGCONNECT_TIMEOUT=2 psql -h 127.0.0.1 -p 15432 -U postgres -d postgres -c 'SELECT pg_is_in_recovery();'
```

Первая попытка после остановки завершилась по тайм-ауту.

```text
psql: error: connection to server at "127.0.0.1", port 15432 failed: timeout expired
```

#### 1.2. Анализ журналов и смена лидера

```bash
docker compose logs zoo pg-slave haproxy
docker compose exec -T pg-slave patronictl -c /postgres1.yml list
```

В 13:16:05 UTC ZooKeeper закрыл сессию прежнего лидера по истечении 30 секунд. Узел `postgresql1` получил блокировку лидера. В журнале PostgreSQL появилась новая линия времени `TL 2`.

```text
2026-12-15 13:16:05,655 INFO: promoted self to leader by acquiring session lock
server promoting
2026-12-15 13:16:05.656 UTC [25] LOG:  received promote request
2026-12-15 13:16:05.657 UTC [25] LOG:  selected new timeline ID: 2
2026-12-15 13:16:05.670 UTC [21] LOG:  database system is ready to accept connections
```

```text
+ Cluster: my_cluster (7719518625065746455) +----+-----------+
| Member      | Host     | Role   | State   | TL | Lag in MB |
+-------------+----------+--------+---------+----+-----------+
| postgresql1 | pg-slave | Leader | running |  2 |           |
+-------------+----------+--------+---------+----+-----------+
```

После двух успешных проверок HAProxy направил новые соединения на `pg-slave`.

![Статистика HAProxy после смены лидера](../images/lab3/haproxy-after.png)

*Рисунок 2 – Статистика HAProxy после смены лидера*

#### 1.3. Чтение и запись через прежний адрес

В 13:15:37 UTC контейнер `pg-master` остановился. В 13:16:09 UTC получено первое успешное подключение через HAProxy. Между этими событиями прошло 32 секунды.

```bash
psql -h 127.0.0.1 -p 15432 -U postgres -d postgres
```

```sql
SELECT inet_server_addr(), pg_is_in_recovery();
```

```text
 inet_server_addr | pg_is_in_recovery
------------------+-------------------
 172.23.0.5       | f
(1 row)
```

```sql
SELECT * FROM lab3;
```

```text
 id |      note
----+-----------------
  1 | before failover
(1 row)
```

```sql
INSERT INTO lab3 VALUES (2, 'during outage');
```

```text
INSERT 0 1
```

```sql
SELECT * FROM lab3 ORDER BY id;
```

```text
 id |      note
----+-----------------
  1 | before failover
  2 | during outage
(2 rows)
```

Адрес PostgreSQL изменился с `172.23.0.4` на `172.23.0.5`. Первая строка сохранилась, а вставка второй прошла успешно. При `synchronous_mode_strict: false` Patroni допускает запись в отсутствие синхронной реплики. До её возвращения новая строка хранилась только на действующем лидере.

### 2. Возврат остановленного узла

#### 2.1. Восстановление репликации

Запустили прежнего лидера и проверили журнал.

```bash
docker compose start pg-master
docker compose logs pg-master
```

```text
2026-12-15 13:16:16.314 UTC [31] LOG:  restarted WAL streaming at 0/3000000 on timeline 2
2026-12-15 13:16:17,331 INFO: no action. I am (postgresql0), a secondary, and following a leader (postgresql1)
```

Узел `postgresql0` продолжил получать журнал WAL на линии времени 2.

```bash
docker compose exec -T pg-slave patronictl -c /postgres1.yml list
```

```text
+ Cluster: my_cluster (7719518625065746455) ---------+----+-----------+
| Member      | Host      | Role         | State     | TL | Lag in MB |
+-------------+-----------+--------------+-----------+----+-----------+
| postgresql0 | pg-master | Sync Standby | streaming |  2 |         0 |
| postgresql1 | pg-slave  | Leader       | running   |  2 |           |
+-------------+-----------+--------------+-----------+----+-----------+
```

#### 2.2. Проверка пропущенной записи

Подключились напрямую к вернувшемуся узлу через порт 15433.

```bash
psql -h 127.0.0.1 -p 15433 -U postgres -d postgres
```

```sql
SELECT inet_server_addr(), pg_is_in_recovery();
```

```text
 inet_server_addr | pg_is_in_recovery
------------------+-------------------
 172.23.0.4       | t
(1 row)
```

```sql
SELECT * FROM lab3 ORDER BY id;
```

```text
 id |      note
----+-----------------
  1 | before failover
  2 | during outage
(2 rows)
```

Функция `pg_is_in_recovery()` вернула `t`. Строка `during outage` появилась на реплике автоматически. Повторно выполнять `INSERT` не потребовалось.

---

## Ответы на вопросы

### 1. Чем отличаются expose и ports?

`expose` указывает внутренний порт контейнера без публикации на хосте. В общей сети Docker контейнеры могут обращаться к порту и без `expose`, если сервис его слушает. Так HAProxy подключается к REST API Patroni на порту 8008.

`ports` публикует порт на хосте. Запись `127.0.0.1:15433:5432` позволяет подключиться с MacBook к порту 5432 первого узла через локальный порт 15433.

### 2. Пересобирается ли образ при перезапуске проекта и после изменения файлов?

`docker compose restart` перезапускает существующие контейнеры без сборки. При обычном `docker compose up` с уже собранным локальным образом изменения исходных файлов сами по себе не гарантируют пересборку.

Файлы `postgres0.yml` и `postgres1.yml` попадают в образ через `COPY`. Чтобы применить правки в них или в `Dockerfile`, нужно пересобрать образ и пересоздать контейнеры узлов. При сборке Docker может использовать кеш для неизменённых шагов.

```bash
docker compose build pg-master
docker compose up -d --force-recreate pg-master pg-slave
```

---

## Вывод

При остановке `pg-master` запись через HAProxy временно прервалась. Через 32 секунды удалось подключиться к новому лидеру по прежнему адресу, прочитать первую строку и добавить вторую. После возврата `pg-master` стал синхронной репликой и получил пропущенную запись.
