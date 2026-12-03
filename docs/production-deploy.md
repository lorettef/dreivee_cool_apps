# Развёртывание Drive Assistant на VPS

VPS `94.183.159.195` работает на Ubuntu 24.04 LTS. Caddy обслуживает Next.js на `https://drive-assist.ru`, REST на `https://api.drive-assist.ru/api/` и WebSocket на `wss://api.drive-assist.ru/ws/`. `www.drive-assist.ru` перенаправляется на основной домен с сохранением пути и строки запроса. Только Caddy публикует порты Compose.

## 1. Установите Docker и подготовьте SSH

Установите Docker Engine и Compose на чистой Ubuntu 24.04. Для production нужен Compose версии 2.30.0 или новее. Образы приложений собираются на `linux/amd64`, поэтому `uname -m` должен показать `x86_64`. При наличии Docker из другого источника проверьте конфликты пакетов перед переходом на официальный репозиторий. [Установка Docker на Ubuntu](https://docs.docker.com/engine/install/ubuntu/) · [Формат файлов окружения Compose](https://docs.docker.com/reference/compose-file/services/#env_file)

```bash
uname -m
sudo apt update
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
sudo tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker compose version
```

Создайте отдельного пользователя для деплоя.

```bash
sudo adduser --disabled-password --gecos '' deploy
sudo usermod -aG docker deploy
sudo install -d -m 0700 -o deploy -g deploy /home/deploy/.ssh
sudo -iu deploy
umask 077
install -d -m 0700 "$HOME/drivee-copilot/config/origin" "$HOME/drivee-copilot/releases"
docker info --format '{{.ServerVersion}}'
```

Если `deploy` уже существует, используйте его и войдите заново после добавления в группу `docker`. Доступ к Docker даёт права уровня root на VPS. Разрешите вход по SSH на `22/tcp` и доступ к Caddy на `80/tcp` и `443/tcp` в сетевом экране провайдера. Для `80/443` можно ограничить источники [сетями Cloudflare](https://www.cloudflare.com/ips/) в экране провайдера. Публикация портов Docker может обходить правила UFW, которые фильтруют входящий трафик на VPS. [Docker и сетевые экраны](https://docs.docker.com/engine/network/packet-filtering-firewalls/)

На доверенном компьютере создайте выделенную пару ключей для GitHub Actions.

```bash
ssh-keygen -t ed25519 -f "$HOME/.ssh/drivee-gh-actions" -N '' -C drivee-github-actions
```

Добавьте содержимое `drivee-gh-actions.pub` в `/home/deploy/.ssh/authorized_keys` одной строкой с префиксом `restrict `. Файл должен принадлежать `deploy` и иметь режим `0600`. Получите публичный ключ SSH-сервера командой `sudo cat /etc/ssh/ssh_host_ed25519_key.pub` из доверенной консоли VPS. Для `known_hosts` составьте строку `94.183.159.195 ssh-ed25519 <публичная часть ключа сервера>`.

## 2. Подготовьте TLS для Cloudflare Full (strict)

По умолчанию Caddy получает публичные сертификаты через ACME HTTP-01 и автоматически продлевает их. Оставьте DNS-записи проксируемыми и обеспечьте доступ Cloudflare к `80/tcp`. Cloudflare должен пропускать `/.well-known/acme-challenge/*` до Caddy по HTTP. Сохраните том `caddy_data`, в котором хранятся сертификаты и данные ACME. Публичный сертификат подходит для **Full (strict)**. [ACME HTTP-01](https://letsencrypt.org/docs/challenge-types/) · [Full (strict)](https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/full-strict/)

Для режима с собственным сертификатом Cloudflare Origin CA добавьте `CADDY_TLS_MODE=origin-ca` в `production.env`. От пользователя `deploy` создайте закрытый ключ и CSR на VPS.

```bash
umask 077
cd "$HOME/drivee-copilot/config/origin"
openssl req -new -newkey rsa:3072 -nodes \
  -subj '/CN=drive-assist.ru' \
  -addext 'subjectAltName=DNS:drive-assist.ru,DNS:www.drive-assist.ru,DNS:api.drive-assist.ru' \
  -keyout key.pem -out origin.csr
```

В Cloudflare откройте **SSL/TLS → Origin Server → Create Certificate**, выберите **Use my private key and CSR** и вставьте `origin.csr`. Включите все три имени в сертификат. Сохраните выданный PEM как `/home/deploy/drivee-copilot/config/origin/cert.pem` и выполните `chmod 600 cert.pem key.pem`. Проверьте имена и срок сертификата.

```bash
openssl x509 -in cert.pem -noout -dates -ext subjectAltName
```

Для Origin CA замените сертификат до истечения срока и перезапустите Caddy после замены PEM-файлов. Для обоих режимов выберите **SSL/TLS → Overview → Full (strict)**. Проверьте, что в Cloudflare разрешены WebSockets и правила кэша обходят `/api/` и `/ws/` на `api.drive-assist.ru`. [Cloudflare Origin CA](https://developers.cloudflare.com/ssl/origin-configuration/origin-ca/) · [WebSockets](https://developers.cloudflare.com/network/websockets/)

## 3. Создайте конфигурацию

Один раз, до первого запуска PostgreSQL, создайте файл `/home/deploy/drivee-copilot/config/production.env`. Если файл уже существует, сохраните действующие значения. Изменение переменной `POSTGRES_PASSWORD` после инициализации тома требует отдельной ротации пароля роли в PostgreSQL.

```bash
cd "$HOME/drivee-copilot/config"
umask 077
(
  set -euo pipefail
  set -o noclobber
  pg_password=$(openssl rand -hex 32)
  django_key=$(openssl rand -hex 48)
  printf '%s\n' \
    'IMAGE_PREFIX=ghcr.io/nocardvansiegfried/dreivee_cool_apps' \
    "ORIGIN_TLS_DIR=$HOME/drivee-copilot/config/origin" \
    "POSTGRES_PASSWORD=$pg_password" \
    "DJANGO_SECRET_KEY=$django_key" > production.env
)
```

Образы `dreivee_cool_apps-frontend` и `dreivee_cool_apps-backend` создаются при первой успешной публикации. Репозиторию нужен доступ GitHub Actions на запись и чтение обоих пакетов. Для fork замените `IMAGE_PREFIX` на `ghcr.io/<owner>/<repo>` в нижнем регистре. [Аутентификация GHCR](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)

## 4. Настройте GitHub Actions и запустите первый деплой

В **Settings → Secrets and variables → Actions** добавьте секреты репозитория. Деплой запускается только при `push` в `master`.

| GitHub Secret | Значение |
| --- | --- |
| `VPS_SSH_PRIVATE_KEY` | Полное содержимое приватного ключа `drivee-gh-actions` |
| `VPS_SSH_KNOWN_HOSTS` | Проверенная строка `known_hosts` для `94.183.159.195` |
| `GROQ_API_KEY` | Однострочный ключ Groq для распознавания речи |
| `FISH_AUDIO_API_KEY` | Однострочный ключ Fish Audio для синтеза речи |
| `OPENAI_API_KEY` | Ключ OpenAI для генерации ответов |
| `OPENAI_MODEL` | Модель OpenAI. Секрет имеет приоритет над переменной Actions, по умолчанию `gpt-4.1-mini` |

Секрет модели и ключ задаются в **Settings → Secrets and variables → Actions → Secrets**. Новая настройка применяется при следующем деплое.

GitHub создаёт отдельные `GITHUB_TOKEN` для публикации и скачивания. Задание `deploy` передаёт токен с правом `packages: read` по SSH и использует его во временной конфигурации Docker на VPS. Сертификаты, ключ origin, пароль БД и ключ Django хранятся на VPS. Имя пользователя `deploy` и IP берутся из workflow. [Секреты GitHub Actions](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)

При деплое GitHub передаёт ключи голосовых сервисов по SSH. На VPS развёртывание атомарно обновляет `/home/deploy/drivee-copilot/config/voice.env` с правами `0600`. Compose загружает файл только в Django-контейнер. Для ротации обновите секреты в GitHub и повторите деплой. Для проверки используйте smoke-тест и `docker compose config --quiet`, чтобы значения ключей не попали в вывод.

Отправьте изменение в `master`. Workflow выполнит `npm audit`, сборку обоих образов, Django deployment checks и smoke-тесты production Compose с временным TLS-сертификатом. После успешных проверок он опубликует эти образы в GHCR под SHA коммита, по SSH передаст исходники этой ревизии и запустит `docker compose up --wait` на VPS. Затем повторит smoke-тесты по публичным HTTPS/WSS через Cloudflare. Повторный запуск job допустим. Если публикация прошла, а скачивание на VPS получило `denied`, проверьте **Manage Actions access** у обоих пакетов и повторите job `deploy`.

## 5. Проверьте первый запуск и сохранность данных

Перед скачиванием образов скрипт проверяет разделы Docker и каталога деплоя. При заполнении от 80% в GitHub Actions появляется предупреждение. При наличии менее 5 ГиБ доступного места на любом из разделов скачивание отменяется. Проверка выполняется при запуске деплоя.

После успешного smoke-теста `current` указывает на новый релиз, а `previous` — на предыдущий успешный релиз с другим SHA. Скрипт удаляет старые теги образов фронтенда и бэкенда, сохраняя образы этих двух релизов и образы контейнеров. Повторный запуск того же SHA сохраняет версию для отката.

Команды для пользователя `deploy` после успешного деплоя.

```bash
root="$HOME/drivee-copilot"
release=$(readlink -f "$root/current")
release_name=${release##*/}
export IMAGE_TAG=${release_name%%.*}
cd "$release"
compose=(docker compose --project-name drivee-copilot --env-file "$root/config/production.env"
  -f compose.yaml -f compose.production.yaml)
"${compose[@]}" ps
"${compose[@]}" exec -T backend python - < infra/smoke.py
```

Smoke-тест выводит `Django voice configuration present`, когда процессу Django доступны ключи Groq и Fish Audio и настроена модель OpenAI или DeepSeek. После запланированного перезапуска `backend` повторите ту же команду.

Для диагностики origin с VPS в режиме автоматического TLS.

```bash
curl --noproxy '*' --fail --show-error \
  --resolve api.drive-assist.ru:443:127.0.0.1 \
  https://api.drive-assist.ru/api/health/
```

В режиме Origin CA добавьте `--cacert` с соответствующим [корневым сертификатом Cloudflare](https://developers.cloudflare.com/ssl/origin-configuration/origin-ca/).

Диагностика контейнеров: `"${compose[@]}" logs --tail 100 caddy backend`. В именованных томах хранятся PostgreSQL, загруженные файлы, Redis AOF и состояние Caddy. Делайте резервные копии PostgreSQL и загрузок, а также отдельно защищайте конфигурацию и TLS-ключ. Перезапуск по политике `unless-stopped` срабатывает при завершении процесса и запуске Docker. Healthcheck отдельно сообщает о состоянии процесса и не инициирует перезапуск контейнера сам.

Если smoke-тест после обновления падает, job завершается ошибкой, а `current` остаётся на последней успешной ревизии. Обновлённые контейнеры могут быть уже запущены. Для диагностики возьмите каталог новой ревизии из `releases/`. Для отката выберите предыдущий каталог, укажите его SHA в `IMAGE_TAG` и выполните `"${compose[@]}" up -d --no-build --pull never --wait`. Если прежних образов больше нет на VPS, перед командой скачайте их с доступом `read:packages`. Используйте прежние образы только после проверки совместимости уже применённых миграций. При откате и обычном обслуживании сохраняйте тома.
## Vosk на отдельном VPS

Добавьте в GitHub Actions Secret `WAKE_JWT_SECRET` со значением, которое использует VPS Vosk. Workflow передаёт его по SSH, а скрипт деплоя записывает `/home/deploy/drivee-copilot/config/wake.env` с правами `0600`. Compose загружает его только в Django. Workflow проверяет гостевую сессию, CSRF, выдачу JWT и вход в Vosk по WSS.

Демо запрашивает микрофон при открытии страницы и включает активацию после разрешения браузера. Адрес сервиса — `wss://wake.drive-assist.ru:8443/ws/wake/v1`. Для `/api/voice/wake-token/` на основном домене потребуется обход кэша Cloudflare. Обычная миграция Django добавляет таблицу гостевых сессий. Для её обслуживания планируйте `python -m django clearsessions` на VPS.
