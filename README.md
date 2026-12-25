# Mini1 Voice Kit

Локальный голосовой сервер, музыка и первичная настройка для **Яндекс Станции Мини 1-го поколения**
(`YNDX-0004`, платформа `yandexmini`). Проект вырос из рабочей связки Pulsar + Home Assistant +
Music Assistant + Whisper/Piper на домашнем сервере.

> Это независимый экспериментальный проект сообщества. Он не связан с Яндексом и не заменяет
> официальную инструкцию Pulsar. Рутирование и работа с колонкой выполняются на ваш риск.

## Сначала прошейте колонку

Если Мини 1 ещё не рутирована или на ней не установлен Pulsar, **начинайте не с сервера, а с
прошивки**:

1. Подключите колонку USB-кабелем с передачей данных напрямую к заднему USB-порту ПК.
2. Запустите `mini1-voice flash` — эта команда скачивает и открывает официальную программу
   **Station Mini Root**, которая делает root и ставит Homebrew.
3. В её окне нажмите «Установить зависимости», затем «Установить root». Дождитесь завершения
   и сохраните бэкап, который создаст программа.
4. Установите **Pulsar** по [официальной инструкции](https://github.com/Morvex885/pulsar) и
   убедитесь, что он работает на колонке.
5. Только после этого переходите к быстрому старту: `discover` → `server init` → `server up`
   → `server bootstrap`.

Без этого шага колонка не будет работать с локальным голосовым сервером: `discover` может найти
сеть, но нужного ESPHome/Pulsar-интерфейса на непрошитом устройстве не будет. Если root и Pulsar
уже установлены, прошивать повторно не нужно — сразу переходите к быстрому старту.

## Запуск в окне (Windows)

Скачайте [ZIP с GitHub](https://github.com/mnamjampee/yandex-mini1-YNDX-0004-voice/archive/refs/heads/main.zip),
распакуйте его и откройте папку, где лежит файл **`Start Mini1 Voice.cmd`**. Двойной щелчок по
нему открывает окно программы. При первом запуске оно создаст локальное окружение `.venv` и
установит зависимости (нужен интернет).

В окне всё по шагам:

1. **«Выбрать папку…»** — укажите папку с музыкой на этом компьютере.
2. **«Найти колонку»** — программа найдёт Мини 1 в сети, покажет её IP и версию Pulsar.
3. **«Запустить сервер»** — создаст настройки, запустит контейнеры, настроит Home Assistant
   и сам подключит уже настроенную колонку к локальному серверу: добавит её по ESPHome,
   создаст администратора Music Assistant, подключит выбранную папку как `/media`, привяжет
   комнату и включит музыкальный навык Pulsar. При первом запуске скачиваются образы и модели,
   это может занять несколько минут; ход виден в журнале.

Логин и пароль созданного владельца Home Assistant появятся в журнале окна. Кнопка
**«Открыть Home Assistant»** откроет браузер. Кнопка **«Остановить»** выключает контейнеры.
Кнопка **«Прошить колонку…»** запускает Station Mini Root — она нужна только для ещё не
подготовленной Мини 1; после рута и установки Pulsar её использовать не надо.

Окно не требует нейросети или API-ключа: Whisper, Piper и встроенные команды Home Assistant
работают локально. Для чтения ключа ESPHome программа должна достучаться до Pulsar по SSH
root или ADB; если оба канала закрыты, появится понятная ошибка. После автоматической настройки
можно сразу сказать: **«Алиса, включи музыку»**.

## Что умеет

| Команда | Что делает |
|---|---|
| `mini1-voice discover` | Ищет колонки в локальной сети через mDNS (`_esphomelib._tcp`, `_sendspin._tcp`), показывает IP, порты и версию Pulsar. |
| `mini1-voice server init --music <папка>` | Запоминает папку с музыкой и создаёт `compose.yaml` для Home Assistant, Music Assistant, Wyoming Whisper и Wyoming Piper. |
| `mini1-voice server up` | Поднимает локальный Docker-стек. Папка с музыкой подключается в Music Assistant как `/media` только для чтения. |
| `mini1-voice server bootstrap` | Создаёт владельца HA, подключает Whisper/Piper, собирает голосовой конвейер и полностью подключает настроенную колонку с её Music Assistant. |
| `mini1-voice server integration` | Скачивает и кладёт в Home Assistant официальную пользовательскую интеграцию Pulsar. |
| `mini1-voice server status` / `logs` / `down` | Состояние, журналы и остановка контейнеров. |
| `mini1-voice flash` | Скачивает с GitHub и запускает официальный **Station Mini Root** для рутирования Мини 1. |
| `mini1-voice wizard` | Простой текстовый мастер для тех же шагов. |
| `Start Mini1 Voice.cmd` / `mini1-voice-gui` | То же самое в окне: выбор папки, поиск колонки, запуск сервера. |

Голосовая часть работает локально: Home Assistant получает звук от Pulsar по ESPHome API, Whisper
распознаёт русскую речь, Piper синтезирует ответ, а Music Assistant отдаёт музыку с диска.
Music Assistant слушает только `127.0.0.1:8095`; Home Assistant слушает `0.0.0.0:8123`,
потому что колонка должна получать с него TTS и вызывать сервисы громкости. Не публикуйте
порты в интернет.

## Что уже проверено

- `discover` проверен на реальной Мини 1 (`YNDX-0004`) с Pulsar v0.9.0: находит ESPHome-порт
  `6053`, Sendspin-порт `8928`, имя устройства и IP.
- Сгенерированный compose проходит `docker compose config`; четыре контейнера были реально
  запущены на этом ПК с Docker Desktop 29.9.3, HA и MA ответили HTTP 200, Piper стал healthy.
- 9 юнит-тестов: разбор mDNS, конфигурация, генерация compose, проверка архива Station Mini Root.
- Полный `server bootstrap` проверен на чистом HA: создание владельца, добавление Whisper и
  Piper, создание русского конвейера и тест ответа «Который час? → 15:27».
- На реальной настроенной Мини 1 автоматический `server bootstrap` добавил Pulsar и Music
  Assistant в локальный HA, нашёл колонку через Sendspin, включил музыкальный навык и запустил
  треки из выбранной папки. Повторный запуск ничего не дублирует.
- Для Whisper модель на тестовом ПК была взята из готового кэша: провайдер резал TLS к CDN
  Hugging Face. В compose отключён транспорт xet (`HF_HUB_DISABLE_XET=1`); на сети с доступным
  CDN модель скачивается сама.

**Что учесть:** голос Pulsar отдаёт тому Home Assistant, который подписался на него последним.
Локальный HA подключается последним и забирает управление. Если в старом HA остаётся включённым
ESPHome, после его переподключения он может снова вернуть голос себе — в старом HA этот
ESPHome-коннект стоит отключить. Подробнее — в [docs/FIRST_RUN.md](docs/FIRST_RUN.md).

## Требования

- Windows 10/11 x64 для рутирования и главного сценария; сама обёртка на Python переносима;
- Python 3.10 или новее;
- Docker Desktop с запущенным движком Linux (для `server up`);
- колонка YNDX-0004 с установленным Pulsar — для голосового сценария;
- кабель USB с передачей данных, подключённый к **заднему USB-порту** ПК — для рутирования
  (USB-хаб у нас не сработал);
- для первого запуска контейнеров — интернет: скачиваются образы и модели.

## Быстрый старт

> Для новой, ещё не прошитой колонки сначала выполните шаги из раздела
> [«Сначала прошейте колонку»](#сначала-прошейте-колонку).

```powershell
git clone https://github.com/mnamjampee/yandex-mini1-YNDX-0004-voice.git
cd yandex-mini1-YNDX-0004-voice
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .

# 1. Найти колонку
.\.venv\Scripts\mini1-voice.exe discover

# 2. Указать папку с музыкой и IP колонки
.\.venv\Scripts\mini1-voice.exe server init --music "D:\Music" --device-host 192.168.1.50

# 3. Поднять локальный сервер
.\.venv\Scripts\mini1-voice.exe server up

# 4. Полностью настроить HA, Music Assistant и подключить колонку
.\.venv\Scripts\mini1-voice.exe server bootstrap
```

После этого откройте:

- **Home Assistant** — http://127.0.0.1:8123
- **Music Assistant** — http://127.0.0.1:8095

`server bootstrap` печатает логин/пароль созданного владельца HA и сохраняет их в
`%USERPROFILE%\.mini1voice\ha-admin.json`. Он же скачивает интеграцию Pulsar, настраивает
Music Assistant и ESPHome. Ручные шаги и проверка — в [docs/FIRST_RUN.md](docs/FIRST_RUN.md).

## Рутирование Мини 1

```powershell
.\.venv\Scripts\mini1-voice.exe flash --download-only   # только скачать инструмент
.\.venv\Scripts\mini1-voice.exe flash                    # скачать и запустить
```

Команда берёт последний релиз
[hertebeznat-cell/alice-station-1-mini-root](https://github.com/hertebeznat-cell/alice-station-1-mini-root),
сверяет SHA-256 с данными GitHub и запускает `StationMiniRoot.exe`. В окне инструмента нажмите
«Установить зависимости», затем «Установить root». Нужен кабель с передачей данных и прямой
USB-порт сзади системного блока; после root установите Pulsar по
[официальной инструкции](https://github.com/Morvex885/pulsar).

Бинарники Station Mini Root и Pulsar в репозиторий не входят — они скачиваются с официальных
GitHub-релизов.

## Как это устроено

```text
Мини 1 (Pulsar, ESPHome API :6053, Sendspin :8928)
        │ локальная сеть
        ▼
Home Assistant :8123 ──► Wyoming Whisper :10300 (STT)
        │                Wyoming Piper   :10200 (TTS)
        └──► Music Assistant :8095 ──► /media (папка музыки, read-only)
```

Программа хранит состояние в `%USERPROFILE%\.mini1voice` (Linux/macOS: `~/.mini1voice`):
`config.json`, сгенерированный `server/compose.yaml`, `.env` и тома контейнеров.
Можно задать другой каталог переменной `MINI1VOICE_HOME` или ключом `--home`.

Полезные команды:

```powershell
mini1-voice doctor
mini1-voice server status
mini1-voice server logs homeassistant
mini1-voice server info
mini1-voice server down
```

## Ограничения и безопасность

- Сценарий рассчитан на **Мини 1 (`YNDX-0004`)**. Для Мини 2/3, Миди и других моделей порты и
  особенности Pulsar отличаются.
- Root и Pulsar — сторонние проекты; их обновления могут изменить поведение. Сохраните бэкап,
  который делает Station Mini Root, и проверяйте совместимость на странице релиза.
- Голосовой конвейер и Music Assistant настраиваются автоматически для версий из compose.
  При обновлении Home Assistant или Music Assistant названия сущностей и API могут измениться.
- Не открывайте порты `8123`/`8095` в интернет без собственной аутентификации и reverse proxy.

## Разработка

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Структура: `src/mini1voice/discovery.py` — mDNS; `server.py` — конфиг и Docker Compose;
`flashing.py` — загрузка Station Mini Root; `cli.py` — команды.

Лицензия — MIT. Автор — OrionLab.
