# Жесты громкости Мини 1

Небольшой Go-обработчик для VL53L0X первой Яндекс Станции Мини (YNDX-0004) с Pulsar.
Исходник — `main.go`, готовый linux/arm (GOARM=7) бинарник лежит в
`src/mini1voice/assets/gesture-volume-linux-arm`.

Алгоритм:

- рука подносится ближе 20 см — запоминаются текущее расстояние и громкость;
- каждые +3 см от датчика — +10% громкости, каждые −3 см — −10%;
- `volume_set` вызывается сразу, без ожидания конца жеста;
- после ухода руки следующий жест снова берёт текущую громкость.

На колонке файлы лежат в `/data/pulsar/`: `gesture-volume`, `gesture-volume.token`
(долгоживущий токен локального HA), `gesture-volume.ha` (адрес HA) и
`gesture-volume.entity` (сущность `media_player` из ESPHome). Запуск добавляется в
`boot.sh`. `server bootstrap` копирует всё это автоматически.

## Bluetooth-watchdog (v7)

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
