# Лабораторная работа №1. Loki + Zabbix + Grafana

## Цель работы

Настроить сбор журналов Nextcloud и мониторинг режима обслуживания. Вывести состояние сервиса и журнал событий на два дашборда Grafana.

**Окружение:** macOS, Docker Desktop, Docker Compose, Nextcloud 29.0.6, Loki и Promtail 2.9.0, Zabbix 6.4, PostgreSQL 15, Grafana 11.2.0.

---

## Часть 1. Логирование

### 1.1. Создание docker-compose.yml

В [docker-compose.yml](docker-compose.yml) описали семь сервисов. Для Nextcloud и Promtail подключили общий том `nc-data`. Nextcloud записывает в него журнал, а Promtail читает файлы из каталога `/opt/nc_data`.

```yaml
name: lab1-ac
x-db: &db
  POSTGRES_USER: zabbix
  POSTGRES_PASSWORD: zabbix
  POSTGRES_DB: zabbix
services:
  nextcloud:
    image: nextcloud:29.0.6
    ports: ["127.0.0.1:8080:80"]
    environment:
      SQLITE_DATABASE: nextcloud
      NEXTCLOUD_ADMIN_USER: student
      NEXTCLOUD_ADMIN_PASSWORD: LocalLab1Demo
      NEXTCLOUD_TRUSTED_DOMAINS: "localhost 127.0.0.1 nextcloud"
    volumes:
      - nc-html:/var/www/html
      - nc-data:/var/www/html/data
  loki:
    image: grafana/loki:2.9.0
    ports: ["127.0.0.1:3100:3100"]
    command: -config.file=/etc/loki/local-config.yaml
    volumes: ["loki-data:/loki"]
  promtail:
    image: grafana/promtail:2.9.0
    user: "0:0"
    depends_on: [loki, nextcloud]
    volumes:
      - nc-data:/opt/nc_data:ro
      - ./promtail_config.yml:/etc/promtail/config.yml:ro
      - positions:/positions
    command: -config.file=/etc/promtail/config.yml
  postgres-zabbix:
    image: postgres:15
    environment: *db
    volumes: ["zabbix-db:/var/lib/postgresql/data"]
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U zabbix"]
      interval: 5s
      retries: 20
  zabbix-server:
    image: zabbix/zabbix-server-pgsql:ubuntu-6.4-latest
    environment:
      <<: *db
      DB_SERVER_HOST: postgres-zabbix
      ZBX_CACHEUPDATEFREQUENCY: "10"
    depends_on:
      postgres-zabbix: {condition: service_healthy}
  zabbix-front:
    image: zabbix/zabbix-web-nginx-pgsql:ubuntu-6.4-latest
    ports: ["127.0.0.1:8082:8080"]
    environment:
      <<: *db
      DB_SERVER_HOST: postgres-zabbix
      ZBX_SERVER_HOST: zabbix-server
    depends_on: [zabbix-server]
  grafana:
    image: grafana/grafana:11.2.0
    ports: ["127.0.0.1:3000:3000"]
    environment:
      GF_INSTALL_PLUGINS: "alexanderzobnin-zabbix-app 4.6.1"
      GF_SECURITY_ADMIN_PASSWORD: LocalLab1Demo
      GF_AUTH_ANONYMOUS_ENABLED: "true"
      GF_AUTH_ANONYMOUS_ORG_ROLE: Viewer
    volumes:
      - grafana-data:/var/lib/grafana
    depends_on: [loki, zabbix-front]
volumes:
  nc-html:
  nc-data:
  positions:
  loki-data:
  zabbix-db:
  grafana-data:
```

### 1.2. Настройка Promtail

В [promtail_config.yml](promtail_config.yml) задали адрес Loki и маску файлов `*.log`. Для поиска записей Nextcloud указали метку `job="nextcloud_logs"`.

```yaml
server:
  http_listen_port: 9080
  grpc_listen_port: 0
positions:
  filename: /positions/positions.yaml
clients:
  - url: http://loki:3100/loki/api/v1/push
scrape_configs:
  - job_name: nextcloud
    static_configs:
      - targets: [localhost]
        labels:
          job: nextcloud_logs
          __path__: /opt/nc_data/*.log
```

### 1.3. Запуск контейнеров

В каталоге `lab1` проверили конфигурацию и запустили проект.

```bash
docker compose config -q
docker compose up -d
docker compose ps
```

Все семь контейнеров перешли в состояние `Up`.

```text
NAME                        IMAGE                                             COMMAND                  SERVICE           CREATED              STATUS                    PORTS
lab1-ac-grafana-1           grafana/grafana:11.2.0                            "/run.sh"                grafana           About a minute ago   Up About a minute         127.0.0.1:3000->3000/tcp
lab1-ac-loki-1              grafana/loki:2.9.0                                "/usr/bin/loki -conf…"   loki              23 seconds ago       Up 23 seconds             127.0.0.1:3100->3100/tcp
lab1-ac-nextcloud-1         nextcloud:29.0.6                                  "/entrypoint.sh apac…"   nextcloud         23 seconds ago       Up 23 seconds             127.0.0.1:8080->80/tcp
lab1-ac-postgres-zabbix-1   postgres:15                                       "docker-entrypoint.s…"   postgres-zabbix   23 seconds ago       Up 23 seconds (healthy)   5432/tcp
lab1-ac-promtail-1          grafana/promtail:2.9.0                            "/usr/bin/promtail -…"   promtail          23 seconds ago       Up 23 seconds
lab1-ac-zabbix-front-1      zabbix/zabbix-web-nginx-pgsql:ubuntu-6.4-latest   "docker-entrypoint.sh"   zabbix-front      23 seconds ago       Up 17 seconds (healthy)   127.0.0.1:8082->8080/tcp
lab1-ac-zabbix-server-1     zabbix/zabbix-server-pgsql:ubuntu-6.4-latest      "/usr/bin/tini -- /u…"   zabbix-server     23 seconds ago       Up 17 seconds             10051/tcp
```

### 1.4. Инициализация Nextcloud

При первом запуске Nextcloud создал учётную запись `student`. Через `status.php` проверили, что установка завершена и режим обслуживания выключен.

```bash
curl -fsS http://localhost:8080/status.php
docker compose exec -T nextcloud tail -n 3 /var/www/html/data/nextcloud.log
```

В ответе `status.php` получили `"installed":true` и `"maintenance":false`. В `nextcloud.log` появились записи приложения.

### 1.5. Проверка сбора журнала

```bash
docker compose logs promtail | grep 'Seeked'
```

```text
promtail-1  | ts=2026-12-13T12:08:30.976273046Z caller=log.go:168 level=info msg="Seeked /opt/nc_data/nextcloud.log - &{Offset:0 Whence:0}"
```

В Loki нашли три тестовых сообщения из журнала Nextcloud. У всех записей одна метка запуска.

```text
lab1-1797163725 Monitoring test started
lab1-1797163725 Checking log delivery
lab1-1797163725 Nextcloud initialized
```

---

## Часть 2. Мониторинг

### 2.1. Подключение к Zabbix

Веб-интерфейс Zabbix доступен по адресу [localhost:8082](http://localhost:8082). Для подключения к API использовали учётную запись `Admin`.

### 2.2. Импорт шаблона

Создали файл [template.yml](template.yml) и импортировали шаблон `Test ping template` в группу `Templates/Applications`. Каждые 10 секунд HTTP-агент запрашивает `status.php`. Из ответа Zabbix извлекает поле `maintenance` и заменяет `false` на `healthy`, а `true` на `unhealthy`.

```yaml
zabbix_export:
  version: '6.4'
  template_groups:
    - uuid: a571c0d144b14fd4a87a9d9b2aa9fcd6
      name: Templates/Applications
  templates:
    - uuid: a615dc391a474a9fb24bee9f0ae57e9e
      template: 'Test ping template'
      name: 'Test ping template'
      groups:
        - name: Templates/Applications
      items:
        - uuid: a987740f59d54b57a9201f2bc2dae8dc
          name: 'Nextcloud: ping service'
          type: HTTP_AGENT
          key: nextcloud.ping
          delay: 10s
          value_type: TEXT
          trends: '0'
          preprocessing:
             - type: JSONPATH
               parameters:
                 - $.body.maintenance
             - type: STR_REPLACE
               parameters:
                 - 'false'
                 - healthy
             - type: STR_REPLACE
               parameters:
                 - 'true'
                 - unhealthy
          url: 'http://{HOST.HOST}/status.php'
          output_format: JSON
          triggers:
             - uuid: a904f3e66ca042a3a455bcf1c2fc5c8e
               expression: 'last(/Test ping template/nextcloud.ping)="unhealthy"'
               recovery_mode: RECOVERY_EXPRESSION
               recovery_expression: 'last(/Test ping template/nextcloud.ping)="healthy"'
               name: 'Nextcloud is in maintenance mode'
               priority: DISASTER
```

### 2.3. Настройка доверенного домена

Добавили имя контейнера `nextcloud` в список доверенных доменов. Команду выполнили от пользователя `www-data`.

```bash
docker compose exec -T -u www-data nextcloud php occ config:system:set trusted_domains 3 --value=nextcloud
```

### 2.4. Создание узла

В группе `Applications` создали узел `nextcloud` и привязали к нему шаблон `Test ping template`. Zabbix начал опрашивать `http://nextcloud/status.php`. Первое значение элемента `Nextcloud: ping service` — `healthy`.

### 2.5. Проверка триггера

Включили режим обслуживания и дождались следующего опроса.

```bash
docker compose exec -T -u www-data nextcloud php occ maintenance:mode --on
```

Триггер `Nextcloud is in maintenance mode` перешёл в состояние `PROBLEM`. Затем выключили режим обслуживания.

```bash
docker compose exec -T -u www-data nextcloud php occ maintenance:mode --off
```

По данным Zabbix получили следующую последовательность состояний. Время указано в UTC.

```text
12:09:01  healthy    OK
12:09:11  unhealthy  PROBLEM
12:09:21  healthy    OK
```

---

## Часть 3. Визуализация

### 3.1. Установка плагина Zabbix

Для установки плагина при запуске контейнера Grafana указали в `docker-compose.yml` его название и версию.

```yaml
GF_INSTALL_PLUGINS: "alexanderzobnin-zabbix-app 4.6.1"
```

В [Grafana](http://localhost:3000) включили плагин `alexanderzobnin-zabbix-app`.

### 3.2. Подключение источников данных

В разделе **Connections → Data sources** настроили источники данных. Адреса указали по именам сервисов в сети Docker.

| Источник | URL |
|---|---|
| Loki | `http://loki:3100` |
| Zabbix | `http://zabbix-front:8080/api_jsonrpc.php` |

Для Zabbix указали имя пользователя `Admin` и пароль. Проверили оба подключения по результатам запросов.

---

## Задание

### Задание 1. Запросы к Loki и Zabbix

#### 1.1. Запросы к журналу Nextcloud

За последний час по метке `job` получили четыре записи.

```logql
{job="nextcloud_logs"}
```

После разбора JSON выбрали записи с полем `app="lab1"`. Остались три тестовых предупреждения.

```logql
{job="nextcloud_logs"} | json | __error__="" | app="lab1"
```

Подсчитали события уровня 3 и выше за пять минут.

```logql
sum(count_over_time({job="nextcloud_logs"} | json | level >= 3 | __error__="" [5m]))
```

Получили одно событие. При первоначальной установке PHP не смог открыть `config.php`. После инициализации файл появился.

#### 1.2. Запрос к Zabbix

Выбрали тип запроса `Text`, группу `Applications`, узел `nextcloud` и элемент `Nextcloud: ping service`. Для панели использовали последнее непустое значение поля `Last value`.

### Задание 2. Создание дашбордов

#### 2.1. Состояние Nextcloud

На панели **Stat** задали зелёный фон для `healthy` и красный для `unhealthy`. Проверили панель до включения режима обслуживания, во время обслуживания и после его отключения.

![Состояние Nextcloud до включения режима обслуживания](../images/lab1/healthy.png)

*Рисунок 1 – Состояние Nextcloud до включения режима обслуживания*

![Включённый режим обслуживания](../images/lab1/unhealthy.png)

*Рисунок 2 – Включённый режим обслуживания*

![Возврат к состоянию healthy](../images/lab1/recovered.png)

*Рисунок 3 – Возврат к состоянию healthy*

#### 2.2. Таблица журналов

На панели **Table** вывели время записи, уровень, название приложения и сообщение. Для форматирования строки использовали запрос LogQL.

```logql
{job="nextcloud_logs"} | json | __error__="" | line_format "{{.level}} · {{.app}} · {{.message}}"
```

![Журнал событий Nextcloud в Grafana](../images/lab1/logs.png)

*Рисунок 4 – Журнал событий Nextcloud в Grafana*

---

## Ответы на вопросы

### 1. Чем SLO отличается от SLA?

SLO задаёт целевое значение показателя качества за период, например 99,9 % успешных запросов за месяц. SLA — соглашение с пользователем об уровне обслуживания. В нём могут быть закреплены показатели, условия их измерения и компенсации при нарушении обязательств.

### 2. Чем отличается инкрементальный бэкап от дифференциального?

Инкрементальная копия содержит изменения с предыдущей резервной копии, дифференциальная — с последней полной. В первом случае для восстановления нужны полная копия и все последующие приращения. Во втором достаточно полной и последней дифференциальной копии.

### 3. В чём разница между мониторингом и observability?

Мониторинг отслеживает заданные показатели и сообщает об отклонениях. Наблюдаемость позволяет по метрикам, журналам и трассировкам выяснить, что происходило внутри системы. В этой работе Zabbix показал момент перехода в режим обслуживания, а по записям Loki можно проверить, какие события произошли в это время.

---

## Вывод

Promtail передал журнал Nextcloud в Loki. При включении режима обслуживания Zabbix зафиксировал `unhealthy`, а после отключения снова получил `healthy`. В Grafana смену состояния отобразили на панели Stat, события Nextcloud — в таблице.
