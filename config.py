"""Конфігурація скрипта нарахування кредиту (credit.py).

Значення можна перевизначити змінними середовища, не редагуючи файл
(наприклад, щоб не тримати пароль у репозиторії).
"""

import os
import socket

import dotenv

dotenv.load_dotenv(override=False)
# --- Підключення до бази даних ---------------------------------------------
DB = os.environ.get("BILLING_DB", "DbNoSet")
DB_HOST = os.environ.get("BILLING_DB_HOST", "DbHostNoSet")
DB_PORT = int(os.environ.get("BILLING_DB_PORT", "DbPortNoSet"))
DB_NAME = os.environ.get("BILLING_DB_NAME", "DbNoSet")
DB_USER = os.environ.get("BILLING_DB_USER", "UserNoSet")
DB_PASSWORD = os.environ.get("BILLING_DB_PASSWORD", "PassNoSet")
DB_CHARSET = os.environ.get("BILLING_DB_CHARSET", "utf8")

# --- Параметри нарахування -------------------------------------------------
# На скільки днів уперед продовжується credit_date (аргумент CLI перекриває).
DEFAULT_CREDIT_DAYS = int(os.environ.get("BILLING_CREDIT_DAYS", "10"))

# Тарифні плани, які виключаються з вибірки (im.tp_id NOT IN (...)).
EXCLUDED_TP_IDS = (501,)

# Обмеження вибірки.
CREDIT_LIMIT = 5000  # u.credit < CREDIT_LIMIT
DEPOSIT_MIN = -40  # b.deposit >= DEPOSIT_MIN

# Резерв, який додається до суми послуг при розрахунку credit_val.
CREDIT_RESERVE = 40

# --- Записи в admin_actions ------------------------------------------------
ADMIN_ACTION_AID = 40
ADMIN_ACTION_TYPE = 5
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.connect(("192.0.2.1", 80))  # адреса призначення не має відповідати
    ADMIN_ACTION_IP = s.getsockname()[0]
    # ADMIN_ACTION_IP= "1541450500"
finally:
    s.close()

# --- Файл-журнал -----------------------------------------------------------
LOG_FILE_PREFIX = "credit_"
LOG_FILE_DATE_FORMAT = "%Y_%m_%d"

# --- Логування (loguru) ----------------------------------------------------
# Рівень деталізації: DEBUG, INFO, SUCCESS, WARNING, ERROR.
LOG_LEVEL = os.environ.get("BILLING_LOG_LEVEL", "INFO")
