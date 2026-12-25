# Mini1 Voice Kit

Локальный голосовой сервер, музыка и первичная настройка для **Яндекс Станции Мини 1-го поколения**
(`YNDX-0004`, платформа `yandexmini`). Проект вырос из рабочей связки Pulsar + Home Assistant +
Music Assistant + Whisper/Piper на домашнем сервере.

> Это независимый экспериментальный проект сообщества. Он не связан с Яндексом и не заменяет
> официальную инструкцию Pulsar. Рутирование и работа с колонкой выполняются на ваш риск.

## Что умеет

| Команда | Что делает |
|---|---|
| `mini1-voice discover` | Ищет колонки в локальной сети через mDNS (`_esphomelib._tcp`, `_sendspin._tcp`), показывает IP, порты и версию Pulsar. |
| `mini1-voice server init --music <папка>` | Запоминает папку с музыкой и создаёт `compose.yaml` для Home Assistant, Music Assistant, Wyoming Whisper и Wyoming Piper. |
| `mini1-voice server up` | Поднимает локальный Docker-стек. Папка с музыкой подключается в Music Assistant как `/media` только для чтения. |
| `mini1-voice server integration` | Скачивает и кладёт в Home Assistant официальную пользовательскую интеграцию Pulsar. |
| `mini1-voice server status` / `logs` / `down` | Состояние, журналы и остановка контейнеров. |
| `mini1-voice flash` | Скачивает с GitHub и запускает официальный **Station Mini Root** для рутирования Мини 1. |
| `mini1-voice wizard` | Простой текстовый мастер для тех же шагов. |

Голосовая часть работает локально: Home Assistant получает звук от Pulsar по ESPHome API, Whisper
распознаёт русскую речь, Piper синтезирует ответ, а Music Assistant отдаёт музыку с диска.
По умолчанию сервисы слушают только `127.0.0.1`; наружу ничего не публикуется.

## Что уже проверено

- `discover` проверен на реальной Мини 1 (`YNDX-0004`) с Pulsar v0.9.0: находит ESPHome-порт
  `6053`, Sendspin-порт `8928`, имя устройства и IP.
- Сгенерированный compose проходит `docker compose config`.
- 9 юнит-тестов: разбор mDNS, конфигурация, генерация compose, проверка архива Station Mini Root.
- Стек Home Assistant + Music Assistant + Whisper/Piper и голосовой конвейер были собраны и
  проверены на отдельном Linux-сервере; в этом репозитории воспроизводится их конфигурация.

**Пока не проверено автоматически:** запуск всего стека на чистой Windows-машине с Docker Desktop
от начала до конца. Первичная настройка Home Assistant и Music Assistant после `server up`
описана в [docs/FIRST_RUN.md](docs/FIRST_RUN.md).

## Требования

- Windows 10/11 x64 для рутирования и главного сценария; сама обёртка на Python переносима;
- Python 3.10 или новее;
- Docker Desktop с запущенным движком Linux (для `server up`);
- колонка YNDX-0004 с установленным Pulsar — для голосового сценария;
- кабель USB с передачей данных, подключённый к **заднему USB-порту** ПК — для рутирования
  (USB-хаб у нас не сработал);
- для первого запуска контейнеров — интернет: скачиваются образы и модели.

## Быстрый старт

```powershell
git clone https://github.com/mnamjampee/yandex-mini1-voice.git
cd yandex-mini1-voice
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .

# 1. Найти колонку
.\.venv\Scripts\mini1-voice.exe discover

# 2. Указать папку с музыкой и IP колонки
.\.venv\Scripts\mini1-voice.exe server init --music "D:\Music" --device-host 192.168.1.50

# 3. Поднять локальный сервер
.\.venv\Scripts\mini1-voice.exe server up

# 4. Поставить интеграцию Pulsar в Home Assistant
.\.venv\Scripts\mini1-voice.exe server integration
.\.venv\Scripts\mini1-voice.exe server restart homeassistant
```

После этого откройте:

- **Home Assistant** — http://127.0.0.1:8123
- **Music Assistant** — http://127.0.0.1:8095

Первый запуск: следуйте [docs/FIRST_RUN.md](docs/FIRST_RUN.md). Там пошагово описано, как создать
пользователя HA, добавить ESPHome, Wyoming Whisper/Piper и Music Assistant, собрать голосовой
конвейер на русском и выбрать локальную папку `/media` как источник музыки.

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
- Голосовой конвейер в HA и Music Assistant после первого запуска настраивается вручную: API и
  названия сущностей зависят от версий Home Assistant. Если нужна полная автоматизация первого
  запуска, это следующий шаг развития проекта.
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
