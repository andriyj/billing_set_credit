"""Нарахування кредиту користувачам (порт credit.php на Python).

Логіка:
1. Вибираються користувачі з інтернетом, у яких credit < ліміту,
   credit_date раніше за (сьогодні + N днів) і deposit >= мінімуму.
2. Для них рахується credit_val = internet_fee + regular_fee + 40 (+ iptv_fee).
3. У users оновлюються credit та credit_date, в admin_actions пишуться
   два записи (зміна credit і зміна credit_date), у CSV-журнал
   дописується рядок по кожному користувачу.

Використання:
    python3 credit.py [ДНІВ]
     або
    uv run credit.py [ДНІВ]

Усі налаштування — у config.py.
sed -i 's/[[:blank:]]*$//' credit.py
"""

from __future__ import annotations

import csv
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from time import perf_counter

import click
import mysql.connector
from loguru import logger
from tqdm import tqdm

import config

LOG_DIR = Path(__file__).resolve().parent / "logs"

# --- SQL-запити -------------------------------------------------------------

SQL_SELECT_USERS = """
SELECT
    u.uid AS uid,
    b.id AS bid,
    u.reduction AS reduction,
    u.credit AS credit,
    u.credit_date AS credit_date,
    b.deposit AS deposit,
    IFNULL(
        (SELECT SUM(im.personal_tp) - (im.personal_tp * u.reduction / 100)
           FROM internet_main im
          WHERE im.personal_tp > 0 AND im.uid = u.uid),
        (SELECT SUM(tp.month_fee) - (tp.month_fee * u.reduction / 100)
           FROM tarif_plans tp
          INNER JOIN internet_main im2 ON im2.tp_id = tp.tp_id
          WHERE im2.uid = u.uid)
    ) AS internet_fee,
    IFNULL(
        (SELECT SUM(atp.price * aul.service_count)
           FROM abon_tariffs atp
          INNER JOIN abon_user_list aul ON aul.tp_id = atp.id
          WHERE aul.uid = u.uid),
        0
    ) AS regular_fee
FROM
    users AS u
INNER JOIN internet_main AS im ON u.uid = im.uid
INNER JOIN bills AS b ON b.uid = u.uid
WHERE
    im.tp_id NOT IN ({excluded_tp_ids}) AND
    u.credit < %s AND
    u.credit_date < %s AND
    u.disable = 0 AND
    b.deposit >= %s
"""

SQL_SELECT_IPTV = """
SELECT
    SUM(iptp.month_fee) AS iptv_fee,
    ipm.uid AS iptv_uid
FROM
    tarif_plans iptp
INNER JOIN iptv_main AS ipm ON ipm.tp_id = iptp.tp_id
WHERE
    ipm.uid IN ({uids}) AND
    ipm.disable = 0 AND
    (ipm.expire > DATE(NOW()) OR ipm.expire = '0000-00-00')
GROUP BY iptv_uid
"""

SQL_UPDATE_USER = """
UPDATE users SET credit = %s,
credit_date = %s WHERE uid = %s
"""

SQL_INSERT_CREDIT_ACTION = """
INSERT INTO admin_actions (actions, datetime, ip, uid, aid, action_type)
VALUES (%s, NOW(), INET_ATON(%s), %s, %s, %s)
"""

SQL_INSERT_CREDIT_DATE_ACTION = """
INSERT INTO admin_actions (actions, datetime, ip, uid, aid, action_type)
VALUES (%s, NOW(), INET_ATON(%s), %s, %s, %s)
"""


def configure_logging() -> None:
    """Налаштовує loguru відповідно до config.LOG_LEVEL."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.add(
        sys.stderr,
        level="ERROR",
        format="{time:YYYY-MM-DD HH:mm:ss} - {level} - {message}",
    )
    logger.add(
        LOG_DIR / "credit.log",
        rotation="10 MB",  # Rotate log after it reaches 10 MB
        retention=10,  # Keep a maximum N backup logs
        format="{time:YYYY-MM-DD HH:mm:ss} - {level} - {message}",
        level=config.LOG_LEVEL,
        compression="gz",
    )


def to_decimal(value) -> Decimal:
    """Приводить значення з БД (Decimal/None/str/int) до Decimal."""
    if value is None:
        return Decimal(0)
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def next_month_date(day: int):
    """Повертає дату та номер дня наступного місяця.

    Якщо заданий день припадає на суботу чи неділю, дата переноситься на
    наступний понеділок.
    """
    if not 1 <= day <= 31:
        raise ValueError("День місяця має бути числом від 1 до 31")

    today = date.today()
    # today = datetime(2026, 12, 31)
    year = today.year + int(today.month == 12)
    month = today.month % 12 + 1
    try:
        target = date(year, month, day)
    except ValueError as error:
        raise ValueError(f"У наступному місяці немає дня {day}") from error

    if target.weekday() == 5:
        target += timedelta(days=2)
    elif target.weekday() == 6:
        target += timedelta(days=1)

    return target  # .strftime("%Y-%m-%d"), target.day


def connect() -> mysql.connector.MySQLConnection:
    logger.debug(
        "Підключення до БД {}:{}/{} (користувач {})",
        config.DB_HOST,
        config.DB_PORT,
        config.DB_NAME,
        config.DB_USER,
    )
    return mysql.connector.connect(
        host=config.DB_HOST,
        port=config.DB_PORT,
        database=config.DB_NAME,
        user=config.DB_USER,
        password=config.DB_PASSWORD,
        charset=config.DB_CHARSET,
        autocommit=True,  # аналог поведінки PDO за замовчуванням
    )


def fetch_users(cursor, credit_date) -> dict[int, dict]:
    """Повертає початкові дані по користувачах, згруповані за uid."""
    excluded_tp_ids = ", ".join(["%s"] * len(config.EXCLUDED_TP_IDS)) or "NULL"
    query = SQL_SELECT_USERS.format(excluded_tp_ids=excluded_tp_ids)
    params = (
        *config.EXCLUDED_TP_IDS,
        config.CREDIT_LIMIT,
        credit_date,
        config.DEPOSIT_MIN,
    )
    cursor.execute(query, params)

    result: dict[int, dict] = {}
    for row in tqdm(cursor.fetchall(), "Get users"):
        internet_fee = to_decimal(row["internet_fee"])
        regular_fee = to_decimal(row["regular_fee"])

        result[row["uid"]] = {
            "uid": row["uid"],
            "bid": row["bid"],
            "deposit": row["deposit"],
            "reduction": row["reduction"],
            "credit": row["credit"],
            "credit_date": row["credit_date"],
            "internet_fee": internet_fee,
            "regular_fee": regular_fee,
            "iptv_fee": Decimal(0),
            "credit_val": internet_fee + regular_fee + Decimal(config.CREDIT_RESERVE),
        }

    logger.debug(
        "Вибірка: credit < {}, deposit >= {}, credit_date < {}, excluded tp_id: {}",
        config.CREDIT_LIMIT,
        config.DEPOSIT_MIN,
        credit_date,
        config.EXCLUDED_TP_IDS,
    )
    return result


def apply_iptv_fees(cursor, result: dict[int, dict]) -> None:
    """Додає вартість IPTV до credit_val відповідних користувачів."""
    if not result:
        logger.debug("Немає користувачів для нарахування IPTV")
        return

    uids = list(result)
    query = SQL_SELECT_IPTV.format(uids=", ".join(["%s"] * len(uids)))
    cursor.execute(query, uids)

    iptv_count = 0
    for row in tqdm(cursor.fetchall(), "Get iptv"):
        uid = row["iptv_uid"]
        if uid not in result:
            continue
        iptv_fee = to_decimal(row["iptv_fee"])
        result[uid]["iptv_fee"] = iptv_fee
        result[uid]["credit_val"] += iptv_fee
        iptv_count += 1

    logger.info("IPTV нараховано для {} користувачів", iptv_count)


def save_results(cursor, result: dict[int, dict], credit_date) -> None:
    """Оновлює users, пише admin_actions і дописує рядки в журнал."""
    if not result:
        logger.info("No users to update")
        return

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = LOG_DIR / (
        config.LOG_FILE_PREFIX + datetime.now().strftime("%Y-%m-%d_%H-%M") + ".csv"
    )

    with csv_path.open("a", encoding="utf-8", newline="") as csv_file:
        writer = csv.writer(csv_file, lineterminator="\n")
        if csv_file.tell() == 0:
            writer.writerow(("uid", "bid", "deposit", "credit_val", "credit_date"))
        i = 0
        skip = 0
        set_credit = 0
        for row in tqdm(result.values(), "Update users"):
            i += 1
            uid = row["uid"]
            deposit = row["deposit"]
            credit_val = row["credit_val"]
            old_credit = to_decimal(row["credit"])
            old_credit_date = (
                row["credit_date"] if row["credit_date"] is not None else "0000-00-00"
            )
            if deposit >= credit_val:
                skip += 1
                logger.info(
                    "Skipping: {}/{}, uid={}, deposit={} > credit={}",
                    skip,
                    len(result),
                    uid,
                    round(deposit, 2),
                    credit_val,
                )
                continue
            set_credit += 1
            cursor.execute(
                SQL_UPDATE_USER,
                (str(credit_val), credit_date, uid),
            )

            cursor.execute(
                SQL_INSERT_CREDIT_ACTION,
                (
                    f"{old_credit}->{credit_val}",
                    config.ADMIN_ACTION_IP,
                    uid,
                    config.ADMIN_ACTION_AID,
                    config.ADMIN_ACTION_TYPE,
                ),
            )

            cursor.execute(
                SQL_INSERT_CREDIT_DATE_ACTION,
                (
                    f"CREDIT_DATE: {old_credit_date}->{credit_date}",
                    config.ADMIN_ACTION_IP,
                    uid,
                    config.ADMIN_ACTION_AID,
                    config.ADMIN_ACTION_TYPE,
                ),
            )

            writer.writerow(
                (uid, row["bid"], f"{row['deposit']:.2f}", credit_val, credit_date)
            )

            logger.debug(
                "Processed: {}/{}, uid={}: credit: {} -> {}, credit_date: {} -> {}",
                i,
                len(result),
                uid,
                old_credit,
                credit_val,
                old_credit_date if old_credit_date is not None else "",
                credit_date,
            )

            # return
    logger.info(
        "Verified by {} users, {} updated, {} skiped, log: {}",
        len(result),
        set_credit,
        skip,
        csv_path.name,
    )


def run(credit_date: int) -> None:
    """Виконує повний цикл нарахування кредиту."""
    logger.info("Start of credit accrual: credit_date={} DB={}", credit_date, config.DB)

    result: dict[int, dict] = {}
    connection = connect()
    try:
        cursor = connection.cursor(dictionary=True)
        try:
            result = fetch_users(cursor, credit_date)
            logger.info("Select {} users", len(result))

            apply_iptv_fees(cursor, result)
            save_results(cursor, result, credit_date)
        finally:
            cursor.close()
    finally:
        connection.close()

    logger.info("End: {} users processed", len(result))


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("days", required=False, type=int, metavar="[ДНІВ]")
def main(days: int | None) -> None:
    """Нарахування кредиту користувачам білінгу.

    ДНІВ — на скільки днів уперед продовжити credit_date
    (за замовчуванням DEFAULT_CREDIT_DAYS з config.py).
    Якщо день падає на вихідний, береться наступна дата.
    """
    start_time = perf_counter()
    configure_logging()

    if days is None:
        credit_date = next_month_date(config.DEFAULT_CREDIT_DAYS)
    else:
        credit_date = next_month_date(days)

    try:
        run(credit_date)

    except Exception:
        logger.exception("Помилка під час нарахування кредиту")
        sys.exit(1)
    finally:
        logger.info("Script execution time {:.2f} с.", perf_counter() - start_time)
        logger.info("-" * 80)


if __name__ == "__main__":
    main()
