ALS-009 LED Control — Stream Edition
=====================================

Можливості:
- Темний інтерфейс (customtkinter)
- Керування Bluetooth LED-контролером ALS-009 (режим GRB)
- Реакція на мікрофон або аудіопристрій (пульсація яскравості / колір від гучності)
- Вбудований локальний HTTP API для OBS / Streamer.bot / Donatello

Ендпоінти HTTP API (після натискання «Запустити API-сервер»):
- Блимнути (донат/рейд): http://127.0.0.1:8765/flash?color=ff0000&times=3
- Змінити колір (сцена OBS): http://127.0.0.1:8765/color?hex=00ffcc
- Увімкнути/вимкнути стрічку: http://127.0.0.1:8765/power?on=1 (або 0)
- Яскравість (1-100): http://127.0.0.1:8765/brightness?val=80
- Реакція на звук: http://127.0.0.1:8765/audio?on=1 (або 0)

Збірка .exe через GitHub Actions:
1. Завантаж усі файли з архіву в корінь репозиторію GitHub (важливо зберегти шлях .github/workflows/build-exe.yml).
2. Зайди у вкладку Actions -> Build Windows EXE -> Run workflow.
3. Після зеленої галочки завантаж готовий .exe у блоці Artifacts.
