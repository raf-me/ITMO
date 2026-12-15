# Лабораторная работа №2. Ansible + Caddy

## Цель работы

Научиться выполнять команды Ansible, создавать плейбуки и роли, использовать шаблоны Jinja2. Установить Caddy, настроить HTTPS и разместить собственную страницу.

**Окружение:** macOS, Docker Desktop, Debian 13.8, Python 3, Ansible Core 2.19.11, Caddy 2.6.2.

---

## Часть 1. Установка и настройка Ansible

### 1.1. Подготовка окружения

Работу выполнили локально на MacBook. В [compose.yaml](compose.yaml) описали контейнер `server`. Каталог проекта подключили к `/lab`, для HTTP и HTTPS открыли порты 8088 и 8443.

```yaml
name: lab02-ac
services:
  server:
    build: .
    init: true
    working_dir: /lab
    volumes:
      - .:/lab:ro
    ports:
      - "127.0.0.1:8443:8443"
      - "127.0.0.1:8088:8088"
    environment:
      ANSIBLE_CONFIG: /lab/ansible.cfg
      ANSIBLE_NOCOLOR: "1"
    command: ["/bin/sh", "-c", "until test -f /var/lib/caddy/lab-ready; do sleep 1; done; exec runuser -u caddy -- /usr/bin/caddy run --config /etc/caddy/Caddyfile"]
```

### 1.2. Установка Ansible

В [Dockerfile](Dockerfile) добавили установку Ansible через `apt`. При загрузке базового образа Debian истекло время ожидания ответа Docker Hub. Для сборки использовали уже загруженный образ `postgres:15` на базе Debian 13. Штатную точку входа отключили, PostgreSQL в этой работе не запускали.

```dockerfile
ARG BASE=debian:trixie-slim
FROM ${BASE}
ENTRYPOINT []
RUN rm -f /etc/apt/sources.list.d/pgdg.list
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ansible-core curl ca-certificates openssl python3-apt
```

Из папки `lab2` запустили сборку и проверили версию Ansible.

```bash
docker compose build --build-arg BASE=postgres:15
docker compose up -d --no-build
docker compose exec -T server ansible --version
```

```text
ansible [core 2.19.11]
  config file = /lab/ansible.cfg
```

### 1.3. Настройка ansible.cfg и inventory

В [ansible.cfg](ansible.cfg) указали путь к списку узлов и интерпретатору Python.

```ini
[defaults]
inventory = inventory/hosts
interpreter_python = /usr/bin/python3
retry_files_enabled = False
```

В [inventory/hosts](inventory/hosts) добавили узел `local_server` в группу `my_servers`. Ansible и Caddy работают в одном контейнере, поэтому подключение выполняется локально без SSH.

```ini
[my_servers]
local_server ansible_host=localhost ansible_connection=local
```

### 1.4. Проверка подключения

```bash
docker compose exec -T server ansible my_servers -m ping -c local
```

```text
local_server | SUCCESS => {
    "changed": false,
    "ping": "pong"
}
```

Модулем `setup` запросили сведения о дистрибутиве.

```bash
docker compose exec -T server ansible my_servers -m setup -a 'filter=ansible_distribution*'
```

```text
local_server | SUCCESS => {
    "ansible_facts": {
        "ansible_distribution": "Debian",
        "ansible_distribution_file_parsed": true,
        "ansible_distribution_file_path": "/etc/os-release",
        "ansible_distribution_file_variety": "Debian",
        "ansible_distribution_major_version": "13",
        "ansible_distribution_minor_version": "8",
        "ansible_distribution_release": "trixie",
        "ansible_distribution_version": "13.8"
    },
    "changed": false
}
```

### 1.5. Операции с файлом

Для работы с файлом `/tmp/lab02-ansible-test.txt` использовали модули `copy`, `command` и `file`. В задании 1 объединили операции в плейбук и добавили проверку содержимого перед удалением.

---

## Часть 2. Установка Caddy

### 2.1. Создание роли caddy_deploy

В каталоге `roles` создали роль `caddy_deploy`. Задачи, переменные, шаблон, обработчик и страницу разнесли по каталогам.

```text
roles/caddy_deploy/
├── files/index.html
├── handlers/main.yml
├── tasks/main.yml
├── templates/Caddyfile.j2
└── vars/main.yml
```

### 2.2. Настройка задач роли

В [tasks/main.yml](roles/caddy_deploy/tasks/main.yml) добавили установку пакета Caddy из репозитория Debian и создание каталогов для сайта, журналов и данных сервера.

```yaml
---
- name: Install Caddy
  ansible.builtin.apt:
    name: caddy
    state: present
    update_cache: true
    cache_valid_time: 86400
    policy_rc_d: 101

- name: Prepare site and log directories
  ansible.builtin.file:
    path: "{{ item }}"
    state: directory
    owner: caddy
    group: caddy
    mode: '0755'
  loop:
    - "{{ web_root }}"
    - /var/log/caddy
    - /var/lib/caddy
```

### 2.3. Создание и запуск плейбука

В [caddy_deploy.yml](caddy_deploy.yml) назначили роль группе `my_servers`.

```yaml
---
- name: Deploy local HTTPS site
  hosts: my_servers
  gather_facts: false
  roles:
    - caddy_deploy
```

Проверили синтаксис и запустили плейбук.

```bash
docker compose exec -T server ansible-playbook --syntax-check caddy_deploy.yml
docker compose exec -T server ansible-playbook caddy_deploy.yml
```

Протокол первого запуска с настроенной ролью:

```text
PLAY [Deploy local HTTPS site] *************************************************

TASK [caddy_deploy : Install Caddy] ********************************************
changed: [local_server]

TASK [caddy_deploy : Prepare site and log directories] *************************
changed: [local_server] => (item=/srv/lab02)
ok: [local_server] => (item=/var/log/caddy)
changed: [local_server] => (item=/var/lib/caddy)

TASK [caddy_deploy : Publish custom index.html] ********************************
changed: [local_server]

TASK [caddy_deploy : Render and validate Caddyfile] ****************************
changed: [local_server]

TASK [caddy_deploy : Check local admin endpoint] *******************************
ok: [local_server]

TASK [caddy_deploy : Enable Caddy startup in the container] ********************
changed: [local_server]

TASK [caddy_deploy : Wait for Caddy] *******************************************
ok: [local_server]

TASK [caddy_deploy : Apply pending configuration] ******************************

RUNNING HANDLER [caddy_deploy : Reload Caddy] **********************************
skipping: [local_server]

TASK [caddy_deploy : Verify HTTPS content and response headers] ****************
ok: [local_server]

PLAY RECAP *********************************************************************
local_server               : ok=8    changed=5    unreachable=0    failed=0    skipped=1    rescued=0    ignored=0
```

Обработчик `Reload Caddy` при первом запуске пропущен, поскольку сервер сразу запустился с новой конфигурацией.

### 2.4. Проверка работы веб-сервера

```bash
docker compose exec -T server caddy version
curl -sSI --resolve lab02.localhost:8088:127.0.0.1 http://lab02.localhost:8088/
```

Установилась версия `2.6.2`. При проверке перенаправления в заголовке `Location` сначала отсутствовал порт 8443. В шаблоне явно указали HTTPS-порт и повторили запрос.

```http
HTTP/1.1 308 Permanent Redirect
Location: https://lab02.localhost:8443/
Server: Caddy
Date: Mon, 14 Dec 2026 19:06:45 GMT
```

---

## Часть 3. Домен и настройка Caddyfile

### 3.1. Настройка локального домена

Для сайта использовали имя `lab02.localhost`. Директива `tls internal` задаёт выпуск сертификата локальным центром Caddy. Корневой сертификат передали в `curl` только для проверки сайта.

### 3.2. Шаблон Jinja2 и переменные

В [vars/main.yml](roles/caddy_deploy/vars/main.yml) указали имя сайта, порты, корневой каталог и параметры журнала.

```yaml
---
domain_name: lab02.localhost
https_port: 8443
http_port: 8088
web_root: /srv/lab02
log:
  file: /var/log/caddy/access.log
  level: INFO
```

В [Caddyfile.j2](roles/caddy_deploy/templates/Caddyfile.j2) подставили переменные роли. Блок `header` относится к заданию 2а.

```jinja2
{
    http_port {{ http_port }}
    https_port {{ https_port }}
    skip_install_trust
}

https://{{ domain_name }}:{{ https_port }} {
    tls internal
    root * {{ web_root }}
    header {
        X-Lab "Ansible-Caddy"
        X-Content-Type-Options "nosniff"
        Referrer-Policy "no-referrer"
    }
    file_server
    log {
        output file {{ log.file }}
        format json
        level {{ log.level }}
    }
}

http://{{ domain_name }}:{{ http_port }} {
    redir https://{{ domain_name }}:{{ https_port }}{uri} 308
}
```

### 3.3. Формирование и применение Caddyfile

Модуль `template` проверяет новый файл командой `caddy validate`. Если конфигурация изменилась, Ansible вызывает обработчик `Reload Caddy`.

```yaml
- name: Render and validate Caddyfile
  ansible.builtin.template:
    src: Caddyfile.j2
    dest: /etc/caddy/Caddyfile
    mode: '0644'
    validate: /usr/bin/caddy validate --adapter caddyfile --config %s
  notify: Reload Caddy
```

В [handlers/main.yml](roles/caddy_deploy/handlers/main.yml) задали команду перезагрузки. Она выполняется, если административный интерфейс Caddy уже отвечает.

```yaml
---
- name: Reload Caddy
  ansible.builtin.command: runuser -u caddy -- /usr/bin/caddy reload --config /etc/caddy/Caddyfile
  when: admin.status == 200
```

### 3.4. Повторный запуск и проверка HTTPS

После изменения перенаправления повторно запустили роль.

```bash
docker compose exec -T server ansible-playbook caddy_deploy.yml
```

Фрагмент вывода после изменения шаблона:

```text
RUNNING HANDLER [caddy_deploy : Reload Caddy] **********************************
changed: [local_server]

TASK [caddy_deploy : Verify HTTPS content and response headers] ****************
ok: [local_server]

PLAY RECAP *********************************************************************
local_server               : ok=9    changed=2    unreachable=0    failed=0    skipped=0    rescued=0    ignored=0
```

Скопировали открытый корневой сертификат из контейнера и проверили ответ сайта.

```bash
docker compose exec -T server cat /var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt > root.crt
curl -fsSI --resolve lab02.localhost:8443:127.0.0.1 --cacert root.crt https://lab02.localhost:8443/
```

Сервер вернул `HTTP/2 200`. Полный ответ приведён в задании 2а.

### 3.5. Проверка журналирования

```bash
docker compose exec -T server tail -n 5 /var/log/caddy/access.log
```

В журнале нашли запрос браузера к главной странице. Поля записи:

```json
{
  "request": {
    "method": "GET",
    "host": "lab02.localhost:8443",
    "uri": "/",
    "proto": "HTTP/2.0"
  },
  "status": 200
}
```

---

## Задание

### Задание 1. Создание, изменение и удаление файла

#### 1.1. Создание плейбука

В [file_demo.yml](file_demo.yml) задали путь к файлу в переменной `test_path`. После каждой записи прочитали файл командой `cat` и сравнили содержимое с ожидаемой строкой. После удаления проверили путь модулем `stat`.

```yaml
---
- name: File lifecycle
  hosts: my_servers
  gather_facts: false
  vars:
    test_path: /tmp/lab02-ansible-test.txt
  tasks:
    - name: Create test file
      ansible.builtin.copy:
        dest: "{{ test_path }}"
        content: "test_file_content\n"
        mode: '0600'
    - name: Read original content
      ansible.builtin.command: "cat {{ test_path }}"
      register: original
      changed_when: false
      failed_when: original.stdout != 'test_file_content'
    - name: Replace content
      ansible.builtin.copy:
        dest: "{{ test_path }}"
        content: "updated_by_ansible\n"
        mode: '0600'
    - name: Verify modified content
      ansible.builtin.command: "cat {{ test_path }}"
      register: modified
      changed_when: false
      failed_when: modified.stdout != 'updated_by_ansible'
    - name: Show both values
      ansible.builtin.debug:
        msg: "{{ original.stdout }} -> {{ modified.stdout }}"
    - name: Delete test file
      ansible.builtin.file:
        path: "{{ test_path }}"
        state: absent
    - name: Check path after deletion
      ansible.builtin.stat:
        path: "{{ test_path }}"
      register: result
      failed_when: result.stat.exists
```

#### 1.2. Запуск плейбука и проверка результата

```bash
docker compose exec -T server ansible-playbook --syntax-check file_demo.yml
docker compose exec -T server ansible-playbook file_demo.yml
docker compose exec -T server test ! -e /tmp/lab02-ansible-test.txt
```

```text
PLAY [File lifecycle] **********************************************************

TASK [Create test file] ********************************************************
changed: [local_server]

TASK [Read original content] ***************************************************
ok: [local_server]

TASK [Replace content] *********************************************************
changed: [local_server]

TASK [Verify modified content] *************************************************
ok: [local_server]

TASK [Show both values] ********************************************************
ok: [local_server] => {
    "msg": "test_file_content -> updated_by_ansible"
}

TASK [Delete test file] ********************************************************
changed: [local_server]

TASK [Check path after deletion] ***********************************************
ok: [local_server]

PLAY RECAP *********************************************************************
local_server               : ok=7    changed=3    unreachable=0    failed=0    skipped=0    rescued=0    ignored=0
```

Три задачи изменили состояние файла. Плейбук создал файл, заменил `test_file_content` на `updated_by_ansible` и удалил его. Команда `test ! -e` завершилась с кодом 0.

### Задание 2а. Расширение конфигурации Caddy

#### 2а.1. Создание собственной веб-страницы

В [index.html](roles/caddy_deploy/files/index.html) добавили заголовок `Hello, world!`, имя сайта и номер порта.

```html
<!doctype html>
<html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Lab 02 · Ansible + Caddy</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#fafafa;color:#151515;font-family:Arial,sans-serif}main{max-width:1050px;width:86%;margin:7vh auto}
header,footer{display:flex;justify-content:space-between;align-items:center;font:16px monospace}
header{border-bottom:2px solid;padding-bottom:22px}footer{border-top:1px solid;padding-top:22px}
h1{font:normal clamp(52px,11vw,135px)/1 Georgia,serif;letter-spacing:-.06em;margin:12vh 0 24px}p{font-size:clamp(18px,2.2vw,27px);margin:0 0 13vh}b{letter-spacing:.08em}
</style>
<main><header><b>LAB 02</b><span>lab02.localhost</span></header>
<h1>Hello, world!</h1>
<p>Deployed with Ansible. Served by Caddy.</p>
<footer><span>HTTPS / 8443</span><span>index.html</span></footer></main></html>
```

#### 2а.2. Добавление HTTP-заголовков

В шаблоне задали `X-Lab` для обозначения стенда, `X-Content-Type-Options` для запрета автоматического определения типа содержимого и `Referrer-Policy` для отключения передачи адреса исходной страницы.

#### 2а.3. Автоматизация размещения страницы

В роль добавили копирование `index.html` в каталог `/srv/lab02`.

```yaml
- name: Publish custom index.html
  ansible.builtin.copy:
    src: index.html
    dest: "{{ web_root }}/index.html"
    mode: '0644'
```

#### 2а.4. Проверка результата

При повторном запуске без изменений Ansible не перезаписал файлы и не перезагрузил Caddy.

```text
local_server               : ok=8    changed=0    unreachable=0    failed=0    skipped=0    rescued=0    ignored=0
```

В ответе на запрос `curl -I` получили все три заголовка.

```http
HTTP/2 200
accept-ranges: bytes
alt-svc: h3=":8443"; ma=2592000
content-type: text/html; charset=utf-8
etag: "tq1uelpa"
last-modified: Mon, 14 Dec 2026 19:06:21 GMT
referrer-policy: no-referrer
server: Caddy
x-content-type-options: nosniff
x-lab: Ansible-Caddy
content-length: 910
date: Mon, 14 Dec 2026 19:06:25 GMT
```

В Chromium открыли [главную страницу](https://lab02.localhost:8443/) с разрешением для ключа локального сертификата.

![Собственная страница Caddy по HTTPS](../images/lab2/caddy.png)

*Рисунок 1 – Собственная страница Caddy по HTTPS*

---

## Вывод

Плейбук `file_demo.yml` выполнил семь задач без ошибок. Роль `caddy_deploy` установила Caddy и разместила страницу. Сервер перенаправил HTTP-запрос на порт 8443 и вернул страницу по HTTPS с тремя заданными заголовками.
