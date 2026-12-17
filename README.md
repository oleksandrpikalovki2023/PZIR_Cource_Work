# Контроль струму на ESP32 (варіант 17)

ESP32 вимірює струм датчиком ACS712 і надсилає телеметрію через MQTT. Обробник на ПК зберігає дані в SQLite, інтегрує струм і, якщо поріг перевищено, надсилає команду ввімкнути попередження.

## 1. Що потрібно

- Windows 10/11, Git, Python 3
- ESP-IDF 6.1.1
- Mosquitto (MQTT-брокер)
- ESP32, два датчики ACS712 (30 А), резистори 10 кОм (1 %), USB-кабель
- Мережа Wi-Fi 2,4 ГГц з доступом до інтернету (для синхронізації часу); ПК і плата в одній локальній мережі

## 2. Підключення

| Що | Куди |
|---|---|
| Вихід вимірювального ACS712 (через дільник 10к + 10к) | GPIO32 |
| Вихід опорного ACS712 (через такий самий дільник) | GPIO33 |
| Світлодіод попередження | GPIO2 |

Через опорний датчик струм не проходить: він потрібен лише для визначення нуля.

## 3. Клонування та Python

```powershell
git clone https://github.com/oleksandrpikalovki2023/PZIR_Cource_Work.git
cd PZIR_Cource_Work
python -m venv .venv-pc
.\.venv-pc\Scripts\Activate.ps1
pip install "paho-mqtt>=2" pytest
```

Якщо PowerShell забороняє активацію:

```powershell
Set-ExecutionPolicy -Scope Process RemoteSigned
```

## 4. Брокер

Запустіть PowerShell **від імені адміністратора** в корені проєкту:

```powershell
.\scripts\start_broker.ps1
# або, якщо Mosquitto встановлено в іншому місці:
.\scripts\start_broker.ps1 -MosquittoDir "D:\Mosquitto"
```

Скрипт відкриє порт 1883 (для приватної мережі) і покаже адреси вигляду `mqtt://192.168.x.x:1883`. Запам’ятайте адресу вашої мережі. Вікно не закривайте.

Брокер приймає підключення без пароля, тому використовуйте його лише в довіреній мережі.

## 5. Прошивка

У терміналі ESP-IDF, в корені проєкту:

```powershell
idf.py set-target esp32
idf.py menuconfig
```

У меню **Current Sensor Configuration** задайте:

| Параметр | Значення |
|---|---|
| Device ID | `current-17` |
| WiFi SSID, WiFi password | дані вашої мережі |
| MQTT broker URI | адреса з кроку 4, наприклад `mqtt://192.168.0.10:1883` |
| Telemetry period (ms) | `10000` за замовчуванням |

Потім зберіть і прошийте (замініть `COM3` на свій порт):

```powershell
idf.py build
idf.py -p COM3 flash monitor
```

Під час першої збірки залежності завантажуються з інтернету. У журналі мають з’явитися `MQTT connected` і рядки `Published`.

Файл `sdkconfig` містить пароль Wi-Fi, тому він не зберігається в репозиторії.

## 6. Обробник і вебсторінка

У двох окремих вікнах PowerShell з активованим `.venv-pc`:

```powershell
python .\scripts\processor.py
```

```powershell
python .\scripts\Api.py
```

Сторінка: <http://127.0.0.1:8000>. Стан у JSON: <http://127.0.0.1:8000/api/devices/current-17/state>.

Типовий поріг: 1 А·год за вікно 3600 с. Для демонстрації його можна зменшити:

```powershell
python .\scripts\processor.py --db demo.db --limit-ah 0.01 --window-s 60
python .\scripts\Api.py --db demo.db
```

## 7. Перевірка без плати

Вимкніть плату, залиште брокер, обробник (з демонстраційним порогом) та API і запустіть:

```powershell
python .\scripts\simulator.py
```

Приблизно через 40 с з’явиться команда `warning_on`. Оскільки відповісти нікому, ще через 10 с стан стане «НЕВІДОМО».

## 8. Тести

Модульні тести (брокер і плата не потрібні):

```powershell
python -m pytest tests\test_processor.py tests\test_api.py -v
```

Тести на реальній платі (брокер і плата увімкнені, `processor.py` зупинений):

```powershell
python -m pytest tests\test_board.py -v
python -m pytest tests\test_overload.py -v -s
```

Не запускайте `pytest` без переліку файлів: він також виконає `tests\led_test.py`, який надсилає команду брокеру.

## Якщо щось не працює

| Проблема | Що перевірити |
|---|---|
| Плата не підключається до брокера | IP у `menuconfig` (не `127.0.0.1`), брандмауер, чи мережа Windows позначена як приватна |
| `Time not synced` | доступ плати до інтернету |
| Порт 1883 зайнятий | чи не запущений інший Mosquitto або служба Windows |
| Команда отримує `rejected` | чи правильний час на ПК |і