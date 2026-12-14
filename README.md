# Syno CLI & SDK

Полнофункциональная, масштабируемая CLI-утилита и клиентская библиотека (SDK) на Python 3.11+ для администрирования, аудита и автоматизации сетевых хранилищ **Synology NAS (DSM 7.x+)** исключительно через официальный **DSM Web API** (REST/JSON поверх HTTP/HTTPS, без использования SSH).

Кодовая база построена с соблюдением строгой статической типизации (`mypy --strict`), архитектурного принципа разделения ответственности (SoC), стандартов PEP 257 (Google-style docstrings) и проверяется тестами с имитацией сетевого транспорта (`httpx.MockTransport`).

---

## Основные возможности

- **Аутентификация и безопасность:**
  - Именованные профили NAS с отдельными паролями, сессиями и сертификатами CA.
  - Предварительный просмотр удаления через `--dry-run` и подтверждение с указанием профиля, сервера и объекта.
  - Поддержка двухфакторной аутентификации (OTP/2FA).
  - Программное шифрование Fernet для сохраненных учетных данных и сессионного токена (`sid`) с привязкой к отпечатку оборудования (`machine-id` / `IOPlatformUUID`).
  - Альтернативное хранение секретов через системный `keyring`.
  - Автоматический повторный вход при истечении сессии (коды DSM `106`, `107`, `119`). При нехватке прав (`105`) клиент возвращает ошибку без повторного входа.
  - HTTPS по умолчанию (порт `5001`) с проверкой цепочки доверия и имени сервера. Для своей инфраструктуры можно подключить дополнительные сертификаты CA.

- **Системный мониторинг и журналы:**
  - Проверка одного или нескольких NAS с настраиваемыми порогами, отчётом JSON и кодом завершения для мониторинга (`syno_cli health`).
  - Сводная панель статуса: модель NAS, версия DSM, аптайм, температура, утилизация CPU и памяти RAM (`syno_cli status`).
  - Диагностика накопителей: емкость, температура, SMART-статусы дисков (`syno_cli storage`).
  - Просмотр системных журналов событий DSM (Log Center) с фильтрацией по критичности и поиском по ключевым словам (`syno_cli logs list`).

- **Container Manager (Docker & Docker Compose):**
  - Управление контейнерами: просмотр статусов (`ps`), запуск (`start`), остановка (`stop`), перезапуск (`restart`) и удаление (`rm`, в т.ч. принудительное `--force`).
  - Развёртывание контейнеров с портами TCP и UDP, привязками каталогов и переменными из `--env-file`. Для `pull`, `run` и `compose up` доступен локальный предпросмотр `--dry-run`.
  - Мониторинг утилизации ресурсов в реальном времени: CPU, RAM, дисковый ввод-вывод (I/O) и сеть (RX/TX) (`stats`).
  - Потоковое чтение логов контейнеров в естественном хронологическом порядке (`logs`).
  - Управление образами: листинг локальных образов и скачивание из реестров (`images`, `pull`).
  - **Docker Compose:** управление мультиконтейнерными стеками (`compose validate`, `compose list`, `compose up`, `compose down`, `compose restart`, `compose logs`).

- **Virtual Machine Manager (VMM):**
  - Просмотр виртуальных машин и зарегистрированных образов ISO/дисков (`vm list`, `vm images`).
  - Импорт установочных ISO/OVA из локальной файловой системы NAS (`vm image-import`).
  - Управление питанием гостевых ОС: запуск, мягкое ACPI-выключение, принудительное отключение и рестарт (`vm start`, `vm stop`, `vm restart`).
  - Создание снимков состояния ВМ (`vm snapshot`).
  - **Расширенное создание виртуальных машин (`vm create`):**
    - Автоматическое обнаружение хостов-гипервизоров, хранилищ (Repo) и виртуальных сетей кластера VMM.
    - Управление поведением и службами: автозапуск при старте NAS (`--autorun`), синхронизация времени (`--sync-time`), профиль ОС (`--windows` / `--linux`), текстовое описание (`--desc`).
    - Сетевые интерфейсы: выбор виртуальной сети (`--network`) и назначение статического MAC-адреса (`--mac`).
    - Тюнинг процессора: прямой проброс инструкций хоста (`--cpu-passthrough`), оптимизации Hyper-V (`--hyperv`), вес планировщика (`--cpu-weight`), привязка к физическим ядрам (`--cpu-pin`).

- **File Station:**
  - Навигация по файловой системе (`ls`) с определением типов файлов, иконками, сортировкой по размеру/дате и автодополнением путей по `Tab`.
  - Копирование и перемещение внутри NAS, переименование, поиск по маске и проверка фоновых задач.
  - Создание каталогов (`mkdir`) и удаление файлов/папок (`rm`).
  - Рекурсивная передача каталогов, проверка SHA-256 для отдельных файлов и управление публичными ссылками.
  - Потоковая загрузка (`upload`) и выгрузка (`download`) с отображением интерактивного Rich-прогресс-бара и контролем скорости передачи без переполнения оперативной памяти (поддержка файлов 8+ ГБ).

- **Download Station:**
  - Мониторинг общей скорости загрузки/отдачи и очередей задач (`download list`).
  - Добавление закачек по URL, magnet-ссылкам или локальным `.torrent`-файлам (`download add`).
  - Поддержка путей сохранения с прямыми и обратными слэшами с автоматической нормализацией.
  - Управление жизненным циклом загрузок: приостановка, возобновление и удаление (`download pause`, `download resume`, `download delete`).

---

## Структура проекта

```text
syno_cli/
├── pyproject.toml                  # Конфигурация Poetry, pytest, mypy, ruff, interrogate
├── README.md                       # Документация проекта и справочник команд
├── syno_cli/
│   ├── __init__.py                 # Публичный экспорт SDK (SynoDSM, клиенты, исключения)
│   ├── config.py                   # Конфигурация подключения (Pydantic Settings, platformdirs)
│   ├── file_tree.py                # Поиск и передача деревьев каталогов
│   ├── file_verification.py        # Обратное чтение и сверка SHA-256
│   ├── profiles.py                 # Хранение и выбор профилей NAS
│   ├── diagnostics.py              # Проверка HTTPS и карты API без входа в DSM
│   ├── health.py                   # Правила оценки состояния системы и хранилища
│   ├── monitoring.py               # Параллельный опрос профилей NAS
│   ├── deletion.py                 # Выполнение удаления и проверка результата DSM
│   ├── deployment.py               # Подготовка контейнеров, образов и окружения
│   ├── deployment_files.py         # Чтение локальных YAML и .env
│   ├── compose.py                  # Проверка структуры Compose и подготовка проекта
│   ├── profile_access.py           # Управление паролем и сессией профиля
│   ├── private_files.py            # Закрытые файлы и атомарная замена
│   ├── constants.py                # Протокольные константы DSM, таймауты, размеры буферов, ExitCode
│   ├── credential_storage.py       # Безопасное хранение логина/пароля (Fernet / Keyring)
│   ├── session_storage.py          # Зашифрованное хранение сессии (sid, api_map) с привязкой к хосту
│   ├── exceptions.py               # Иерархия исключений (DsmApiError, DsmAuthError и др.)
│   ├── facade.py                   # Высокоуровневый асинхронный фасад SDK (SynoDSM)
│   ├── models/                     # Модели Pydantic для ответов DSM
│   │   ├── base.py                 # Проверка записей и преобразование в словари SDK
│   │   ├── core.py                 # Статус NAS, загрузка ресурсов и накопители
│   │   ├── deletion.py             # Цели удаления и защита корневых каталогов
│   │   ├── deployment.py           # Планы запуска Docker и Compose
│   │   ├── docker.py               # Контейнеры, образы и проекты Compose
│   │   ├── downloads.py            # Задачи, скорости и результаты пакетных операций
│   │   ├── file_paths.py           # Проверка путей и имён File Station
│   │   ├── integrity.py            # Проверка размера и контрольной суммы
│   │   ├── files.py                # Каталоги, файлы, ссылки и статус копирования
│   │   ├── health.py               # Пороги и структура отчёта
│   │   ├── logs.py                 # События Log Center
│   │   ├── profile.py              # Контракт именованного подключения
│   │   └── vmm.py                  # Виртуальные машины, образы и ресурсы кластера
│   ├── client/
│   │   ├── __init__.py
│   │   ├── base.py                 # Публичный интерфейс BaseSynoClient
│   │   ├── auth.py                 # Вход, выход и проверка SID
│   │   ├── discovery.py            # Карта API, проверка путей CGI и выбор версий
│   │   ├── protocol.py             # Типы запросов и разбор ответов DSM
│   │   ├── session.py              # Кэш сессии и повторный вход
│   │   ├── streaming.py            # Потоковое скачивание и атомарная замена файла
│   │   ├── tls.py                  # Проверка сертификатов HTTPS
│   │   ├── transport.py            # HTTPX, таймауты, GET, POST и multipart
│   │   ├── core.py                 # Системный мониторинг, накопители и управление питанием
│   │   ├── docker.py               # Управление контейнерами, образами и проектами Docker Compose
│   │   ├── download_station.py     # Управление задачами закачки в Download Station
│   │   ├── file_station.py         # Файловые операции и потоковая передача в File Station
│   │   ├── logs.py                 # Чтение и фильтрация журналов событий DSM (Log Center)
│   │   └── vmm.py                  # Управление виртуальными машинами, сетями и образами VMM
│   ├── commands/
│   │   ├── __init__.py
│   │   ├── main.py                 # Корневая точка входа Typer CLI
│   │   ├── common.py               # Единый декоратор @cli_command, CommandResult и диспетчер ошибок
│   │   ├── completion.py           # Автодополнение удаленных путей NAS по клавише Tab
│   │   ├── connection.py           # Выбор профиля и фиксация параметров подключения
│   │   ├── deletion.py             # Просмотр и подтверждение удаления
│   │   ├── profile_cmd.py          # Управление профилями NAS
│   │   ├── auth_cmd.py             # Команды управления учетными данными (syno auth)
│   │   ├── system_cmd.py           # Диагностика подключения и мониторинг (doctor, status, storage)
│   │   ├── health_cmd.py           # Команда health и коды завершения
│   │   ├── logs_cmd.py             # Команды просмотра системных журналов (syno logs)
│   │   ├── docker_cmd.py           # Команды управления контейнерами и Compose (syno docker)
│   │   ├── vm_cmd.py               # Команды управления виртуализацией (syno vm)
│   │   ├── confirmation.py         # Общий диалог подтверждения и предварительный просмотр
│   │   ├── file_ops.py             # Копирование, перемещение, переименование и поиск
│   │   ├── sharing.py              # Управление публичными ссылками
│   │   ├── files_cmd.py            # Команды работы с файлами и папками (syno files)
│   │   └── download_cmd.py         # Команды управления загрузками (syno download)
│   └── views/
│       ├── __init__.py
│       ├── formatters.py           # Форматирование байтов, скоростей, аптайма и статусов
│       ├── health.py               # Таблица проверок по профилям
│       ├── deployment.py           # Предпросмотр запуска Docker и Compose
│       └── tables.py               # Генераторы консольных таблиц и панелей Rich
└── tests/
    ├── __init__.py
    ├── test_auth_and_core.py       # Тесты аутентификации, перелогина и системного статуса
    ├── test_security.py            # Тесты шифрования сессии и учетных данных
    └── test_subsystems.py          # Модульные тесты Docker, Compose, VMM, Download Station и Logs

```

---

## Установка и настройка

### Требования

* Python 3.11–3.14
* Менеджер пакетов [Poetry](https://python-poetry.org/) 2.x (в CI используется 2.5.3)

### Первое подключение

В каталоге проекта выполните следующие команды.

```bash
poetry install
poetry run syno_cli init
poetry run syno_cli doctor
poetry run syno_cli auth store
poetry run syno_cli auth status
poetry run syno_cli status
```

Команда `init` спрашивает DNS-имя или IP-адрес NAS и порт HTTPS. Она создаёт пользовательский `config.env` (в Linux обычно `~/.config/syno-cli/config.env`) с правами `0600` в POSIX-системах. Существующий файл сохраняется без изменений. Команда `auth store` отдельно спрашивает имя пользователя и пароль. Вводите пароль по запросу, чтобы он не попал в историю команд и список процессов.

Команда `auth status` показывает локальные настройки. Для проверки входа и чтения системных показателей используйте `status`. Если адрес или учётные данные отсутствуют, `status` завершается с кодом 3 до сетевого запроса.

### Проверка подключения без пароля

После `init` или `profile add` выполните `doctor`. Команда проверяет сертификат и имя сервера, запрашивает публичную карту API DSM и проверяет путь и максимальную версию `SYNO.API.Auth`. Она не читает хранилища паролей и сессий, не отправляет реквизиты DSM и не выполняет вход.

```bash
syno_cli doctor
syno_cli --ca-cert ./nas-ca.pem doctor --json
syno_cli --profile home doctor
```

Для проверки нужен HTTPS. Флаги `--insecure` и `--otp` несовместимы с `doctor`. Команда делает один GET к `/webapi/query.cgi` с общим таймаутом 15 секунд. Если обратный прокси скрывает этот путь или перенаправляет запрос на страницу входа, проверьте настройки прокси.

При успехе `--json` выводит в stdout имя профиля (`profile`), общее число записей (`api_count`), максимальную версию API входа (`auth_max_version`) и список основных интерфейсов SDK, объявленных DSM (`advertised_apis`). Отсутствие дополнительного пакета не считается ошибкой. Наличие интерфейса в карте не гарантирует права доступа.

При ошибке JSON выводится в stderr. Код завершения 1 означает отказ в доступе, 2 — ошибку API или некорректную карту, 3 — ошибку настроек, 4 — сбой сети, TLS или HTTP.

### Несколько NAS

Если у вас уже есть `config.env`, он остаётся доступен под именем `default`. Миграция не требуется. Для нового подключения создайте профиль и введите логин и пароль по запросу.

```bash
syno_cli profile add home --host nas.home
syno_cli --profile home doctor
syno_cli --profile home auth store
syno_cli --profile home status

syno_cli profile add office --host nas.office --port 5001 --backend keyring --ca-cert ./office-ca.pem
syno_cli --profile office auth store
syno_cli --profile office --otp status
```

Второй пример требует рабочей системной связки ключей и существующего файла CA. Опустите `--ca-cert`, если сертификат NAS уже доверенный. Для 2FA параметр `--otp` запрашивает код скрытым вводом на один запуск. В файле профиля код не сохраняется.

| Команда | Действие |
|---|---|
| `syno_cli profile list` | Список имён со звёздочкой у выбранного профиля. Поддерживает `--json`. |
| `syno_cli profile current` | Имя профиля с учётом разового выбора и окружения |
| `syno_cli profile use home` | Сохранить выбор для следующих команд CLI |
| `syno_cli --profile office storage` | Проверить диски другого NAS без смены сохранённого выбора |
| `syno_cli --profile home auth status` | Проверить адрес, CA, тип хранилища и наличие пароля |
| `syno_cli --profile home auth clear` | Удалить пароль и локальную сессию, оставив профиль |
| `syno_cli profile use default` | Вернуться к прежним настройкам подключения |
| `syno_cli profile remove home` | После подтверждения удалить профиль, пароль и локальный SID. Флаг `--yes` пропускает подтверждение. |

CLI сначала проверяет `--profile`, затем переменную процесса `SYNO_PROFILE`, затем выбор `profile use`. При отсутствии выбора используется `default`. Для скриптов рекомендуется указывать `--profile` явно. Неизвестный или повреждённый профиль останавливает подключение. Удаление сохранённого профиля возвращает выбор к `default`.

Имена содержат от 1 до 63 символов из `a-z`, `0-9`, `-` и `_` и начинаются с буквы или цифры. Команда `profile add` не переключает NAS и не перезаписывает существующий профиль. Создать профиль с файловым хранилищем можно также через `syno_cli --profile home init`.

Именованные профили используют HTTPS. Они не читают реквизиты, адрес и параметры TLS из `.env`, `config.env` и глобальных переменных подключения `SYNO_*`. Тип хранилища выбирается при создании профиля. Повторный `auth store` сбрасывает локальную сессию этого профиля. Пароли и SID изолированы даже для одного адреса и логина.

Профили находятся в подкаталоге `profiles` пользовательского каталога настроек, в Linux обычно `~/.config/syno-cli/profiles/`. JSON содержит только имя, адрес, порт, тип хранилища и путь к CA. В режиме `file` пароль и SID хранятся в отдельных зашифрованных файлах в каталогах настроек и кэша. В режиме `keyring` используются отдельные записи ОС. Для смены адреса или хранилища создайте новый профиль и после проверки удалите старый. При ручном изменении JSON прежние секреты станут недоступны через этот профиль и могут остаться на диске или в keyring.

### Параметры подключения default

Можно скопировать `.env.example` в `.env` и заполнить `SYNO_HOST` вместо запуска `init`. Переменные окружения имеют приоритет над локальным `.env`, затем читается пользовательский `config.env`. Для скриптов передавайте секреты из системного хранилища или защищённых переменных окружения.

| Переменная | Назначение | По умолчанию |
| :--- | :--- | :--- |
| `SYNO_HOST` | DNS-имя или IP-адрес без схемы и порта | Обязательно |
| `SYNO_PORT` | Порт DSM | `5001` |
| `SYNO_SECURE` | HTTPS. При `false` пароль и сессия передаются открыто | `true` |
| `SYNO_CA_CERT` | Дополнительные доверенные сертификаты в файле PEM | Системные CA |
| `SYNO_USER` | Имя пользователя DSM | Из хранилища |
| `SYNO_PASSWORD` | Пароль DSM | Из хранилища |
| `SYNO_OTP_CODE` | Одноразовый код 2FA для входа | — |
| `SYNO_SESSION_BACKEND` | Хранилище пароля и сессии, `file`, `keyring` или `auto` | `file` |

Для системной связки ключей задайте `SYNO_SESSION_BACKEND=keyring` и сохраните данные через `syno_cli auth store --backend keyring`. Если явно заданное имя пользователя отличается от сохранённого, клиент не использует чужой пароль.

### Сертификаты и переход со старой версии

При использовании собственного CA укажите его сертификат **перед** именем команды. Адрес NAS должен совпадать с именем или IP в сертификате. Укажите конечный HTTPS-адрес DSM, клиент не следует перенаправлениям.

```bash
poetry run syno_cli --ca-cert ./nas-ca.pem status
```

Для SDK используйте `SynoDSM(ca_cert=Path("nas-ca.pem"))` с импортом `from pathlib import Path`. Только для разовой диагностики в доверенной сети доступен `syno_cli --insecure status` или `SynoDSM(is_insecure=True)`. В этом режиме возможна подмена сервера. Он несовместим с заданным CA и не сохраняется между запусками.

После обновления потребуется повторная авторизация, для 2FA подготовьте свежий код. Кэш сессии учитывает адрес, пользователя и параметры TLS. Вход и выход выполняются через POST. Клиент передаёт SID в cookie и для POST дополнительно в теле запроса. Для входа нет автоматического перехода на GET.

---

## Справочник основных CLI-команд

### Безопасное удаление

Команды `files rm`, `docker rm` и `download delete` показывают профиль, адрес сервера и объект. В терминале подтвердите удаление ответом `y`. Enter, ответ `n` или конец ввода отменяют операцию с кодом 6. Команда запоминает настройки подключения перед вопросом. Если в другом терминале переключить профиль, запрос уйдёт на показанный NAS.

```bash
# Посмотреть план без входа в DSM
syno_cli --profile office files rm /documents/archive --dry-run
syno_cli --profile office docker rm worker --force --dry-run --json
syno_cli --profile office download delete dbid_1,dbid_2 --dry-run

# Удалить после подтверждения в терминале
syno_cli --profile office files rm /documents/archive

# Выполнить удаление в скрипте с явным подтверждением
syno_cli --profile office docker rm worker --yes --json
```

- `--dry-run` проверяет параметры локально. Он не подключается к NAS, не читает хранилища паролей и сессий, не запрашивает OTP и имеет приоритет над `--yes`. Существование объекта и права пользователя при этом не проверяются.
- В скриптах, с перенаправленным вводом или stderr, а также с `--json` для удаления требуется `--yes` (`-y`). Без него команда завершится с кодом 3. Обновите старые сценарии автоматизации и укажите профиль явно.
- `--force` (`-f`) задаёт принудительный режим в DSM. Подтверждение по-прежнему требуется.
- `--dry-run --json` возвращает поля `dry_run`, `profile`, `server`, `insecure`, `operation`, `target` и `force`. При выполнении с `--yes --json` в stdout выводится ответ DSM.

В CLI и методе SDK `nas.files.delete_path()` разрешены только объекты внутри общей папки, например `/documents/archive` или `/volume1/documents/archive`. Корни `/`, `/documents`, `/volume1` и `/volume1/documents` защищены даже с `--yes`. Путь с сегментами `.` или `..`, пустыми внутренними сегментами, пробелами по краям сегмента, обратными слэшами или непечатными символами отклоняется. В SDK ошибка пути вызывает `ConfigurationError` до отправки запроса. Интерактивное подтверждение действует только в CLI.

### 1. Мониторинг системы и журналы

```bash
# Общая сводка состояния системы (CPU, RAM, температура, аптайм)
syno_cli status

# Состояние физических накопителей и SMART
syno_cli storage

# Просмотр последних 50 событий системного журнала DSM
syno_cli logs list

# Фильтрация журналов по уровню важности и ключевому слову
syno_cli logs list --level warn --lines 20
syno_cli logs list --level err -q "abnormal"

# Вывод логов в формате JSON
syno_cli logs list --json

```

#### Проверка состояния NAS через health

Команда однократно запрашивает температуры, состояние дисков и SMART, пулов RAID и томов, а также процент заполнения каждого тома. Для температуры NAS используется поле DSM `sys_temp`. Отдельная проверка CPU появляется, только если DSM передаёт `cpu_temp`.

```bash
syno_cli health
syno_cli --profile home health --disk-warn 48 --disk-crit 55
syno_cli health --target home --target office --timeout 15 --json
syno_cli health --all --json
```

Без параметров используется текущий профиль. Флаг `--all` выбирает все именованные профили, кроме `default`. Чтобы включить и его, перечислите нужные профили через `--target`, в том числе `--target default`. Повторяющиеся имена опрашиваются один раз, порядок сохраняется.

Для `--target` и `--all` каждый NAS использует свои настройки подключения. Выберите один из этих режимов и уберите `--profile`, `SYNO_PROFILE`, `--ca-cert`, `--insecure` и `--otp`. Одновременно опрашиваются до четырёх NAS. Лимит `--timeout` действует на каждый NAS с начала его опроса и по умолчанию составляет 30 секунд.

| Показатель | Предупреждение | Критический уровень |
| --- | --- | --- |
| NAS, °C | `--system-warn 65` | `--system-crit 80` |
| CPU, °C | `--cpu-warn 80` | `--cpu-crit 90` |
| Диск, °C | `--disk-warn 50` | `--disk-crit 60` |
| Заполнение тома, % | `--volume-warn 85` | `--volume-crit 95` |

Пороги в таблице заданы по умолчанию. Подберите их по спецификациям оборудования. Оба порога срабатывают при достижении указанного значения. Требуется `0 < warn < crit`, для тома максимум равен 100%.

У `health` свои коды завершения. Если результаты различаются, побеждает первая подходящая строка таблицы.

| Статус | Код | Когда применяется |
| --- | --- | --- |
| `critical` | 2 | Достигнут критический порог, деградировал RAID или отказал диск |
| `warning` | 1 | Достигнут порог предупреждения или идёт восстановление пула |
| `unknown` | 3 | Не хватает данных или прав, состояние неизвестно либо NAS недоступен |
| `ok` | 0 | Все выполненные проверки в норме |

При сбое одного NAS результаты остальных сохраняются. С параметром `--json` готовый отчёт поступает в stdout даже при ненулевом коде. Поле `status` содержит общий итог, `thresholds` — применённые пороги, `profiles` — список объектов с именем `profile`, итогом `status` и массивом `checks`. Для ошибок опроса доступны категория `error` и, если известен, код `code`. Ошибки настройки команды до начала опроса выводятся в stderr.

### 2. Container Manager (Docker)

#### Управление контейнерами и образами

```bash
# Список контейнеров
syno_cli docker ps

# Мониторинг утилизации ресурсов в реальном времени
syno_cli docker stats
syno_cli docker stats my-container

# Чтение последних строк логов контейнера
syno_cli docker logs my-container --lines 50

# Скачивание образа
syno_cli docker pull redis:alpine

# Создание и запуск контейнера
syno_cli docker run -n my-redis -i redis:alpine -p 6379:6379

# Управление состоянием контейнера
syno_cli docker restart my-redis
syno_cli docker stop my-redis
syno_cli docker start my-redis

# Удаление контейнера (включая принудительное удаление работающего)
syno_cli docker rm my-redis --force

```

#### Проверка параметров Docker до запуска

```bash
syno_cli docker pull registry.example.org:5000/team/app:1.2 --dry-run --json
syno_cli docker run -n dns -i registry.example.org:5000/team/dns:2 \
  -p 1053:53/tcp -p 1053:53/udp -v /volume1/docker/dns:/data \
  --env-file ./.env -e TZ=Europe/Berlin --dry-run
```

С `--dry-run` команда работает локально без подключения к NAS. Уберите этот флаг, чтобы отправить запрос. Порт реестра входит в адрес репозитория. При отсутствии тега `pull` использует `latest`. Для `run` можно зафиксировать образ по `@sha256` с 64 шестнадцатеричными цифрами после двоеточия.

- Для `-p` укажите порты NAS и контейнера от 1 до 65535. По умолчанию используется TCP. Один номер порта можно опубликовать для разных протоколов.
- Для `-v` укажите два абсолютных пути через двоеточие. Первый путь относится к NAS. Повтор точки монтирования или порта NAS с тем же протоколом останавливает запуск.
- Для `--env-file` используйте UTF-8 и пары `KEY=VALUE` с уникальными именами. В `docker run` значения из `-e` имеют приоритет. Значения из окружения компьютера не подставляются. Пустое значение задайте как `KEY=`.
- Секреты храните в закрытом файле с правами `0600`. Аргументы `-e` могут сохраняться в истории оболочки. Предпросмотр выводит только имена переменных.

#### Проекты Docker Compose

```bash
# Список активных проектов Compose
syno_cli docker compose list

# Локальная проверка YAML и файла окружения
syno_cli docker compose validate ./docker-compose.yml --env-file ./.env --json

# Проверка с именем проекта и путём NAS
syno_cli docker compose up my-stack ./docker-compose.yml --env-file ./.env \
  --path /volume1/docker/my-stack --dry-run

# Развертывание/обновление проекта из файла docker-compose.yml
syno_cli docker compose up my-stack ./docker-compose.yml --env-file ./.env

# Остановка сервисов проекта
syno_cli docker compose down my-stack

# Перезапуск проекта
syno_cli docker compose restart my-stack

# Просмотр агрегированных логов проекта
syno_cli docker compose logs my-stack --lines 100

```

Команды `compose validate` и `compose up` проверяют один документ YAML с непустым разделом `services`, имена и структуру сервисов, форму полей `image`, `ports`, `volumes` и повторные ключи. Имена проектов начинаются с латинской строчной буквы или цифры и допускают также `-` и `_`. Для `--path` нужен абсолютный путь на NAS.

Локальная проверка не выполняет интерполяцию, не загружает внешние файлы проекта и не проверяет доступность образов, портов и пакетов NAS. Совместимость с версией Compose проверяет Container Manager. Исходные тексты YAML и явно указанного файла окружения передаются в DSM при развёртывании. Ограничение для каждого файла составляет 1 МиБ. Если указанный `--env-file` недоступен, команда останавливается.

Для `run` и `compose up` обычный ответ `--json` содержит только возвращённые DSM идентификаторы, имя и статус. Предпросмотр с `--json` содержит `dry_run: true` и параметры запуска без исходного YAML и значений переменных.

### 3. Virtual Machine Manager (VMM)

```bash
# Список виртуальных машин
syno_cli vm list

# Список образов ISO и шаблонов дисков
syno_cli vm images

# Импорт ISO-образа из файловой системы NAS
syno_cli vm image-import ubuntu-24.04 /volume1/iso/ubuntu-24.04-live-server.iso --type iso

# Базовое создание виртуальной машины
syno_cli vm create --name test-vm --cpu 2 --memory 2048 --disk 40

# Создание ВМ с расширенной конфигурацией (сети, процессор, автозапуск)
syno_cli vm create \
  --name prod-srv \
  --cpu 4 \
  --memory 4096 \
  --disk 80 \
  --storage "VM Storage 1" \
  --network "Default Network" \
  --mac "02:11:32:2a:73:ac" \
  --autorun \
  --sync-time \
  --cpu-passthrough \
  --hyperv \
  --desc "Основной сервер приложений" \
  --start

# Управление питанием ВМ
syno_cli vm start prod-srv
syno_cli vm stop prod-srv             # Мягкое ACPI выключение
syno_cli vm stop prod-srv --force     # Принудительное выключение (poweroff)
syno_cli vm restart prod-srv

# Создание моментального снимка состояния
syno_cli vm snapshot prod-srv --desc "Перед обновлением ядра"

```

### 4. File Station

```bash
# Просмотр директории с сортировкой по времени изменения (по умолчанию)
syno_cli files ls /volume1/docker

# Сортировка по размеру файлов
syno_cli files ls /volume1/downloads --sort size

# Создание и удаление каталогов
syno_cli files mkdir /volume1/backup archive
syno_cli files rm /volume1/backup/old_file.zip

# Потоковая загрузка файла на NAS с прогресс-баром
syno_cli files upload ./large_archive.tar.gz /volume1/backup

# Скачивание файла с NAS
syno_cli files download /volume1/backup/backup.iso --dest ./downloads/

```

#### Копирование, перемещение и поиск

```bash
syno_cli files cp /documents/report.pdf /archive
syno_cli files mv /documents/reports /archive --dry-run
syno_cli files mv /documents/reports /archive --yes --no-wait --json
syno_cli files task "$TASK_ID" --json
syno_cli files rename /documents/report.pdf report-final.pdf
syno_cli files search /documents '*.pdf' --limit 50 --json
```

Команды `cp` и `mv` работают на одном NAS. Второй аргумент задаёт существующую папку назначения. Для изменения имени на месте используйте `rename` с одним именем без пути. По умолчанию CLI передаёт DSM запрет перезаписи. Для замены существующих файлов укажите `--overwrite`.

По умолчанию команды ждут завершения задачи до 60 секунд. Интервал ожидания задаётся в секундах через `--timeout`. Для долгой операции используйте `--no-wait --json` и передайте полученный `taskid` команде `files task` в том же профиле. Истечение таймаута останавливает ожидание на клиенте. Проверьте задачу по ID перед повторным запуском, поскольку NAS может продолжать работу.

Команды `mv`, `rename`, `cp --overwrite`, `share create` и `share revoke` требуют подтверждения. Для скриптов и режима `--json` укажите `--yes`. Локальный просмотр через `--dry-run` доступен для всех этих команд и обычного `cp`. Перемещение и переименование корня тома или общей папки запрещены.

Команда `search` последовательно обходит вложенные папки через постраничные запросы File Station и проверяет маску имени на клиенте с учётом регистра. Заключите маску в кавычки, чтобы её не раскрыла оболочка. Лимит по умолчанию — 100 совпадений, максимум — 10 000. Обход большого дерева может занять время.

#### Каталоги и проверка целостности

```bash
syno_cli files upload ./reports /backup --recursive
syno_cli files download /backup/reports --dest ./restore -r --json
syno_cli files upload ./report.pdf /backup --verify
syno_cli files download /backup/report.pdf --dest ./report.pdf --sha256 "$EXPECTED_SHA256"
```

При `-r` или `--recursive` корневая папка передаётся вместе с содержимым, включая пустые каталоги. В примере получаются `/backup/reports` и `./restore/reports`. Используйте новое имя корневой папки. При загрузке каталогов перезапись файлов отключена. Клиент отклоняет локальные символические ссылки и специальные файлы при обходе. При скачивании проверяется размер каждого файла, если DSM указал его в списке. Предельная глубина обхода — 64 уровня. При сбое уже переданные файлы и созданные каталоги сохраняются.

Для одиночного файла `--sha256` принимает ожидаемую сумму из 64 шестнадцатеричных символов. Скачивание сверяет её до атомарной замены файла. При несовпадении старая копия остаётся на месте. Параметр `--verify` после загрузки на NAS скачивает файл обратно во временный каталог и сравнивает SHA-256 с локальным оригиналом. Для этого нужны права чтения на NAS, дополнительный трафик и место для одной копии. При ошибке проверки файл на NAS остаётся на месте. Обычная загрузка одиночного файла по-прежнему разрешает замену, для запрета используйте `--no-overwrite`.

#### Публичные ссылки

```bash
syno_cli files share create /documents/report.pdf --password --expires 2030-12-31
syno_cli files share list --offset 0 --limit 100 --json
syno_cli files share revoke "$LINK_ID" --dry-run
syno_cli files share revoke "$LINK_ID"
```

Флаг `--password` запрашивает пароль дважды скрытым вводом. Для `--expires` укажите будущую дату в формате `YYYY-MM-DD`. При отсутствии этих параметров клиент не задаёт пароль и срок окончания. Команда создания показывает URL, в том числе в JSON. Храните его как секрет и исключите из журналов. Список ссылок выводит ID и пути без URL и паролей. Для отзыва передайте один ID.

### 5. Download Station

```bash
# Мониторинг скорости и список задач
syno_cli download list

# Добавление задачи (URL, magnet-ссылка или торрент) с указанием пути сохранения
syno_cli download add "magnet:?xt=urn:btih:..." --dest "/volume1/downloads/torrents/"
syno_cli download add ./distribution.torrent --dest "downloads/distr"

# Приостановка, возобновление и удаление задач
syno_cli download pause <task_id>
syno_cli download resume <task_id>
syno_cli download delete dbid_1

```

---

## Использование как Python SDK

Клиентская библиотека предоставляет высокоуровневый асинхронный контекстный менеджер `SynoDSM`:

```python
import asyncio
from syno_cli import SynoDSM

async def main() -> None:
    async with SynoDSM() as nas:
        # Системный статус
        status = await nas.core.get_system_info()
        print(f"Подключено к: {status.get('model')} (DSM {status.get('firmware_ver')})")

        # Получение системных журналов с ошибками
        logs = await nas.logs.list_logs(level="err", limit=10)
        print(f"Найдено ошибок в журнале: {len(logs)}")

        # Управление контейнерами Docker
        containers = await nas.docker.list_containers()
        for c in containers:
            print(f"Контейнер: {c.get('name')} | Статус: {c.get('status')}")

        # Виртуальные машины
        vms = await nas.vmm.list_guests()
        for vm in vms:
            print(f"ВМ: {vm.get('guest_name')} | vCPU: {vm.get('vcpu_num')}")

if __name__ == "__main__":
    asyncio.run(main())

```

### Именованные подключения в SDK

Выбор `profile use` и переменная `SYNO_PROFILE` действуют только на CLI. В Python указывайте имя явно в `SynoDSM(profile="home")` или `BaseSynoClient(profile="home")`. Клиенты без имени сохраняют прежнее поведение.

Для проверки подключения перед входом вызовите `diagnose_connection`. Функция возвращает типизированный `ConnectionReport`. При необходимости передайте дополнительный файл CA через `ca_cert=Path("nas-ca.pem")` из модуля `pathlib`.

```python
import asyncio

from syno_cli import diagnose_connection

report = asyncio.run(diagnose_connection(profile="home"))
print(report.auth_max_version, report.advertised_apis)
```

После сохранения учётных данных можно запросить состояние двух NAS параллельно.

```python
import asyncio

from syno_cli import SynoDSM


async def main() -> None:
    async with SynoDSM(profile="home") as home, SynoDSM(profile="office") as office:
        first, second = await asyncio.gather(home.core.system_info(), office.core.system_info())
        print(first.model, second.model)


if __name__ == "__main__":
    asyncio.run(main())
```

Для именованного профиля SDK допускает разовую передачу `user`, `password`, `otp_code` и `ca_cert` через `SynoDSM`. Сочетание имени с другим адресом, портом, настройками `settings`, `secure`, `session_backend` или `session_file` вызывает `ConfigurationError`.

### Проверка состояния NAS в SDK

`check_health()` возвращает `HealthReport`. По умолчанию SDK проверяет `default`. Для выбора других NAS передайте имя профиля или последовательность имён.

```python
import asyncio

from syno_cli import HealthThresholds, Limits, check_health

thresholds = HealthThresholds(disk=Limits(warning=48, critical=55))
report = asyncio.run(check_health(["home", "office"], thresholds=thresholds))
for nas in report.profiles:
    print(nas.profile, nas.status.value)
```

### Docker и Compose в SDK

`prepare_container()` и `prepare_project()` возвращают неизменяемые планы. При некорректных параметрах возникает `ConfigurationError`. Для локальной проверки текста YAML без имени проекта используйте `validate_compose()`.

```python
import asyncio

from syno_cli import SynoDSM, prepare_container, prepare_project


async def main() -> None:
    container = prepare_container("cache", "redis:alpine", ports=["6379:6379"])
    project = prepare_project("site", "services: {web: {image: nginx:alpine}}")
    print(project.model_dump_json())
    async with SynoDSM(profile="home") as nas:
        await nas.docker.deploy_container(container)
        await nas.docker.deploy_project(project)


if __name__ == "__main__":
    asyncio.run(main())
```

Планы хранят значения окружения в памяти для отправки в DSM. Методы `model_dump()` и `model_dump_json()` исключают эти значения и текст YAML. Ответы методов SDK могут содержать исходные данные DSM. Не записывайте их целиком в журналы.

### File Station в SDK

```python
import asyncio
from pathlib import Path

from syno_cli import SynoDSM, download_directory, search_files


async def main() -> None:
    async with SynoDSM(profile="home") as nas:
        matches = await search_files(nas.files, "/documents", "*.pdf", limit=20)
        print(matches)
        task = await nas.files.start_copy_move("/documents/report.pdf", "/archive")
        await nas.files.wait_copy_move(task.taskid, timeout=120)
        summary = await download_directory(nas.files, "/archive", Path("./restore"))
        print(summary.files)


if __name__ == "__main__":
    asyncio.run(main())
```

Метод `start_copy_move()` возвращает `CopyTask` и по умолчанию запрещает перезапись. Прежний `copy_or_move()` возвращает словарь и сохраняет прежнее значение `overwrite=True`. Для перемещения передайте `remove_src=True`. При таймауте `CopyTimeoutError.task_id` содержит ID для последующего опроса. Для передачи отдельных файлов используйте `download_file(..., integrity=FileIntegrity(sha256=expected))` или `verify_upload(nas.files, source, folder)`. Расхождение вызывает `TransferIntegrityError`.

### Типизированные ответы SDK

Пакет содержит маркер `py.typed` для статической проверки кода, который использует SDK. Для доступа к полям через атрибуты используйте методы из второй колонки. Существующие методы из третьей колонки возвращают словари или списки словарей. Оба варианта проверяют известные поля ответа DSM.

| Подсистема | Модели Pydantic | Словари |
|---|---|---|
| `nas.core` | `system_info()`, `utilization()`, `storage_info()` | `get_system_info()`, `get_utilization()`, `get_storage_info()` |
| `nas.files` | `shares()`, `entries(path)`, `iter_entries(path)`, `copy_status(taskid)`, `sharing_links()` | `list_shares()`, `list_dir(path)`, `get_copy_move_status(taskid)` |
| `nas.docker` | `containers()`, `images()`, `projects()`, `container_stats()`, `inspection(name)` | `list_containers()`, `list_images()`, `list_projects()`, `get_container_stats()`, `inspect_container(name)` |
| `nas.downloads` | `tasks()` | `list_tasks()` |
| `nas.logs` | `entries()` | `list_logs()` |
| `nas.vmm` | `guests()`, `images()` | `list_guests()`, `list_images()` |

```python
import asyncio

from syno_cli import SynoDSM


async def main() -> None:
    async with SynoDSM() as nas:
        usage = await nas.core.utilization()
        print(f"Загрузка CPU {usage.cpu.load_percent}%")
        storage = await nas.core.storage_info()
        for disk in storage.disks:
            print(disk.name, disk.smart_status, int(disk.size_total))


if __name__ == "__main__":
    asyncio.run(main())
```

Метод модели `as_data()` возвращает словарь с именами полей DSM, включая дополнительные поля конкретной версии NAS. Значения по умолчанию для отсутствующих полей в словарь не попадают. Счётчики байтов могут приходить целыми числами или десятичными строками. При нарушении схемы SDK вызывает `DsmApiError` без содержимого ответа.

Методы Download Station `pause_task()`, `resume_task()` и `delete_task()` сохраняют ответ сервера в виде словаря или списка результатов по ID. В списке поле `error` равно нулю для успешных действий. Для проверки всей операции вызовите `ensure_tasks_succeeded(result)` из `syno_cli.models.downloads`. При частичном отказе возникает `DsmBatchError` со свойствами `failed_count` и `code` первой ошибки. CLI возвращает код выхода `2` и не повторяет операцию.

### Прямые запросы к DSM

Для вызова метода DSM напрямую используйте `BaseSynoClient`. Настройки подключения те же, что у CLI. При выходе из контекста клиент закрывает соединения. Для завершения сессии на NAS вызовите `await client.logout()` внутри контекста.

```python
import asyncio

from syno_cli import BaseSynoClient


async def main() -> None:
    async with BaseSynoClient() as client:
        info = await client.request("SYNO.Core.System", "info", version=1)
        print(info.get("model"))


if __name__ == "__main__":
    asyncio.run(main())
```

- Метод `request()` ожидает объект данных. Для пакетных POST с массивом результатов используйте `request_batch(api_name, method, params, version=1)`.
- Параллельные запросы одного клиента используют общую сессию. При её истечении клиент выполняет один повторный вход и повторяет запрос не более одного раза. Отключить повтор можно через `retry_auth=False`.
- После обрыва связи клиент не повторяет POST автоматически. Перед повтором проверьте состояние операции на NAS. При явном отказе DSM из-за истёкшей сессии повтор multipart возможен только для данных, которые можно прочитать заново.
- Коды DSM `102`, `103` и `104` вызывают `DsmUnsupportedApiError`, подкласс `DsmApiError`. Для таких ошибок клиенты подсистем могут попробовать совместимый API. После установки нового пакета DSM обновите карту вызовом `await client.discover_apis()`.
- При скачивании клиент пишет данные блоками во временный файл рядом с целевым. Оставьте место для полной копии. При ошибке или отмене прежний файл сохраняется. Ответы `text/plain` и `application/json` размером до 64 КиБ включительно проверяются на ошибки DSM даже при HTTP 200.
- В тестах можно передать в `SynoDSM` или `BaseSynoClient` транспорт `httpx.MockTransport` через параметр `transport` и реализацию `BaseSessionStorage` через `storage`. Переданное хранилище имеет приоритет над `session_backend`.

---

## Разработка и тестирование

Зависимости зафиксированы в `poetry.lock`. При изменении зависимостей обновите его командой `poetry lock` и добавьте в коммит вместе с `pyproject.toml`.

```bash
poetry check --lock --strict
poetry install
poetry run ruff check syno_cli tests
poetry run ruff format --check syno_cli tests
poetry run mypy syno_cli tests
poetry run interrogate syno_cli
poetry run python -m pytest -q --cov --cov-report=term-missing --cov-report=xml
poetry build
```

Для быстрого запуска тестов без измерения покрытия используйте `poetry run pytest -q`. Для интерактивного отчёта выполните `poetry run pytest --cov --cov-report=html` и откройте `htmlcov/index.html`. Тесты работают без подключения к NAS.

### Непрерывная интеграция

GitHub Actions запускает [CI](.github/workflows/ci.yml) при отправке ветки, открытии или обновлении pull request и по ручному запросу.

- В Linux тесты выполняются на Python 3.11–3.14, в macOS и Windows — на Python 3.12. Каждый запуск должен покрывать не менее 90% исполняемых строк и переходов в совокупности. Настройки находятся в `[tool.coverage]` файла `pyproject.toml`.
- На Linux с Python 3.12 проверяются lock-файл, форматирование, правила безопасности Ruff, типизация и документация. `pip-audit` проверяет установленные зависимости, включая инструменты разработки.
- CI собирает wheel и исходный архив, проверяет зависимости установленного wheel, импорт SDK и запуск `syno_cli --help`. Отчёты `coverage.xml` и пакеты доступны в артефактах GitHub Actions семь дней. Публикация в PyPI не выполняется.
