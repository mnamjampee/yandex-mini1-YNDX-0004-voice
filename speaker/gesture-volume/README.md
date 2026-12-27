# Жесты громкости Мини 1

Небольшой Go-обработчик для VL53L0X первой Яндекс Станции Мини (YNDX-0004) с Pulsar.
Исходник — `main.go`, готовый linux/arm (GOARM=7) бинарник лежит в
`src/mini1voice/assets/gesture-volume-linux-arm`.

Алгоритм:

- рука подносится ближе 20 см — запоминаются текущее расстояние и громкость;
- каждые +3 см от датчика — +10% громкости, каждые −3 см — −10%;
- громкость меняется сразу, без ожидания конца жеста;
- после ухода руки следующий жест снова берёт текущую громкость.

На колонке файлы лежат в `/data/pulsar/`: `gesture-volume`, `gesture-volume.token`
(долгоживущий токен локального HA), `gesture-volume.ha` (адрес HA) и
`gesture-volume.entity` (сущность `media_player` из ESPHome). Запуск добавляется в
`boot.sh`. `server bootstrap` копирует всё это автоматически.

## Локальная громкость без Wi‑Fi и Home Assistant (v8)

Начиная с v8 helper сначала обращается к маленькому локальному мосту
`/opt/mini1-aio/volume_bridge.py` (в chroot `/data/alpine`). Мост слушает
`127.0.0.1:8766`, держит подключение к ESPHome API Pulsar на `127.0.0.1:6053`
и меняет `media_player.volume` через `aioesphomeapi.media_player_command`.

Helper запускает мост сам при старте; мост однократный (lock в `/tmp`) и
переподключается, если Pulsar временно перезапускается. Токен HA, адрес HA и
Wi‑Fi для этого не нужны. Если моста или `aioesphomeapi` нет, helper
автоматически использует прежний HA REST (`gesture-volume.ha`/`.token`).

Для локального режима в `/data/alpine/opt/mini1-aio/site-packages` нужен
`aioesphomeapi` 16.0.6 с зависимостями, ключ — `/opt/mini1-aio/api_key`.
В нашем случае он уже установлен для Bluetooth-watchdog. Скрипт
`volume_bridge.py` лежит рядом с исходником; на колонке — как
`/data/alpine/opt/mini1-aio/volume_bridge.py`.

## Bluetooth-watchdog (v7 и новее)

Начиная с v7 helper также поддерживает Bluetooth без Home Assistant:

- читает `bluetooth_enabled=1` из `/data/pulsar/state.conf` и проверяет
  `bluetoothctl` в chroot `/data/alpine`;
- если Bluetooth включён, а подключения нет, каждые 15 секунд пытается
  `bluetoothctl connect` для сохранённых устройств;
- когда окно поиска Pulsar закрылось, открывает новое через локальный ESPHome API
  (`python3 /opt/mini1-aio/control.py on` в chroot);
- когда телефон подключён, окно поиска не открывается; после отключения цикл
  повторяется.

Для локального API в `/data/alpine/opt/mini1-aio/site-packages` установлены
`aioesphomeapi` 16.0.6 и зависимости, ключ — `/opt/mini1-aio/api_key`. Для этого
нужны файлы `/data/alpine/usr/local/bin/control.py` и `api_key`; они не входят в
ассет. Если локальный API недоступен, жесты громкости через HA продолжают работать.

Жест «подержать руку 4 секунды для Bluetooth» удалён — watchdog включает поиск сам.
Подробное описание установленного Bluetooth-стека — в `docs/BLUETOOTH.md` корня
репозитория.
