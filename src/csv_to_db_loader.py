###############################################################################
# Script Name  : csv_to_db_loader.py
# Author       : Darshana.K
# Created Date : 16/12/2026
# Description  : Validates, cleans and loads pharmacy order CSV files into
#                PostgreSQL, then archives or rejects each file.
# Run Command  : python src/csv_to_db_loader.py
###############################################################################

import csv
import shutil
import pandas as pd
import configparser
import logging
import sys
from datetime import datetime
from pathlib import Path

start_time = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
BASE_DIR = Path(__file__).resolve().parent.parent   # main project folder

# ---------------- step_1: read configuration ----------------
config = configparser.ConfigParser()
if not config.read(BASE_DIR / "config" / "settings.ini"):
    raise SystemExit("config/settings.ini not found")

log_file = BASE_DIR / config["paths"]["log_file"]
log_file.parent.mkdir(parents=True, exist_ok=True)
(BASE_DIR / config["paths"]["archive_dir"]).mkdir(parents=True, exist_ok=True)
(BASE_DIR / config["paths"]["rejected_dir"]).mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(log_file)],
)

logging.info("csv_to_db_loader.py started at %s", start_time)
logging.info("step_1: Reading configuration file started")
logging.info("step_1 completed successfully.")


from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL


# ---------------- step_2: connect to PostgreSQL ----------------
logging.info("step_2: Connecting to PostgreSQL")
try:
    db = config["database"]
    url = URL.create(
        "postgresql+psycopg2",
        username=db["user"],
        password=db["password"],
        host=db["host"],
        port=int(db["port"]),
        database=db["dbname"],
    )
    engine = create_engine(url)
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    logging.info("step_2 connecting to PostgreSQL successfully.")
except Exception as error:
    logging.error("step_2 failed: %s", error)
    raise SystemExit(1)


    
# ---------------- step_3: create tables ----------------
logging.info("step_3: Creating tables")
try:
    sql_file = BASE_DIR / config["paths"]["sql_init_file"]
    sql_script = sql_file.read_text(encoding="utf-8")
    with engine.begin() as conn:
        conn.exec_driver_sql(sql_script)
    logging.info("step_3 successfully completed.")
except Exception as error:
    logging.error("step_3 failed: %s", error)
    raise SystemExit(1)

    
# ---------------- step_4: validate CSV files ----------------
def write_audit(conn, name, size_kb, status, rows_read, rows_loaded, remarks):
    conn.execute(
        text("""INSERT INTO csv_load_audit
                (file_name, file_size_kb, status, rows_read, rows_loaded, remarks)
                VALUES (:n, :s, :st, :rr, :rl, :rm)"""),
        {"n": name, "s": size_kb, "st": status,
         "rr": rows_read, "rl": rows_loaded, "rm": remarks},
    )


logging.info("step_4: Validating CSV files started")
incoming_dir = BASE_DIR / config["paths"]["incoming_dir"]
rejected_dir = BASE_DIR / config["paths"]["rejected_dir"]
min_size = float(config["validation"]["min_file_size_kb"])
required = {"order_id", "hcp_name", "territory", "drug_code", "vials_qty",
            "unit_price", "rebate_pct", "order_date", "status"}
valid_files = []

for file_path in sorted(incoming_dir.glob("*.csv")):
    size_kb = round(file_path.stat().st_size / 1024.0, 2)
    reason = None

    if size_kb < min_size:
        reason = "File size below minimum KB threshold"
    else:
        with open(file_path, newline="", encoding="utf-8-sig") as f:
            header = {col.strip() for col in next(csv.reader(f), [])}
        if not required.issubset(header):
            reason = "Required columns are missing"

    if reason:
        shutil.move(str(file_path), str(rejected_dir / file_path.name))
        logging.warning("%s rejected: %s", file_path.name, reason)
        with engine.begin() as conn:
            write_audit(conn, file_path.name, size_kb, "REJECTED", 0, 0, reason)
    else:
        valid_files.append((file_path, size_kb))
        logging.info("%s passed validation (%s KB)", file_path.name, size_kb)

logging.info("step_4 successfully completed.")



# ---------------- step_5: read and clean the data ----------------
logging.info("step_5: Cleansing CSV data started")
cleaned_files = []

for file_path, size_kb in valid_files:
    try:
        df = pd.read_csv(file_path, dtype=str, encoding="utf-8-sig")
        df.columns = df.columns.str.strip()
        rows_read = len(df)

        # trim spaces, make text uppercase, treat empty text as missing
        for col in ["order_id", "hcp_name", "territory", "drug_code", "status"]:
            df[col] = df[col].str.strip().str.upper().replace("", float("nan"))

        # drop rows without order_id or drug_code
        before = len(df)
        df = df.dropna(subset=["order_id", "drug_code"]).copy()
        logging.info("Rows dropped for missing data: %s", before - len(df))

        # convert number columns, blank rebate becomes 0
        df["vials_qty"] = pd.to_numeric(df["vials_qty"]).astype(int)
        df["unit_price"] = pd.to_numeric(df["unit_price"]).astype(float)
        df["rebate_pct"] = pd.to_numeric(df["rebate_pct"]).fillna(0.0).astype(float)

        # convert mixed date formats
                # convert mixed date formats: read each format separately
        raw = df["order_date"].str.strip()
        iso = pd.to_datetime(raw, format="%Y-%m-%d", errors="coerce")
        euro = pd.to_datetime(raw, format="%d/%m/%Y", errors="coerce")
        dates = iso.fillna(euro)
        if dates.isna().any():
            raise ValueError("Unrecognised date found in order_date")
        df["order_date"] = dates.dt.date

        # remove duplicate orders, keep the last one
        before = len(df)
        df = df.drop_duplicates(subset=["order_id"], keep="last").copy()
        logging.info("Duplicate rows removed: %s", before - len(df))

        # calculate net amount and rename status
        df["net_amount"] = (
            df["vials_qty"] * df["unit_price"] * (1 - df["rebate_pct"] / 100.0)
        ).round(2)
        df = df.rename(columns={"status": "order_status"})

        cleaned_files.append((file_path, size_kb, rows_read, df))
        logging.info("Cleaned data:\n%s", df.to_string(index=False))
    except Exception as error:
        logging.error("step_5 failed for %s: %s", file_path.name, error)

logging.info("step_5 successfully completed.")



# ---------------- step_6 and step_7: load and archive ----------------
archive_dir = BASE_DIR / config["paths"]["archive_dir"]
columns = ["order_id", "hcp_name", "territory", "drug_code", "vials_qty",
           "unit_price", "rebate_pct", "net_amount", "order_date", "order_status"]

for file_path, size_kb, rows_read, df in cleaned_files:
    try:
        logging.info("step_6: Loading csv into pharma_clean_orders")
        with engine.begin() as conn:
            # delete old copies first, so re-running does not cause errors
            for order_id in df["order_id"]:
                conn.execute(
                    text("DELETE FROM pharma_clean_orders WHERE order_id = :id"),
                    {"id": order_id},
                )
            df[columns].to_sql("pharma_clean_orders", con=conn,
                               if_exists="append", index=False)
            write_audit(conn, file_path.name, size_kb, "SUCCESS", rows_read, len(df),
                        "Loaded successfully after cleansing and deduplication")
        logging.info("step_6 successfully completed.")

        logging.info("step_7: Archiving the csv file")
        shutil.move(str(file_path), str(archive_dir / file_path.name))
        logging.info("step_7 successfully completed.")
    except Exception as error:
        logging.error("Loading failed for %s: %s", file_path.name, error)


        
# ---------------- step_8: validate the table ----------------
logging.info("step_8: Validating pharma_clean_orders table started.")
try:
    with engine.connect() as conn:
        total = conn.execute(
            text("SELECT COUNT(*) FROM pharma_clean_orders")).scalar()
        wrong = conn.execute(text(
            """SELECT COUNT(*) FROM pharma_clean_orders
               WHERE net_amount <>
                     ROUND(vials_qty * unit_price * (1 - rebate_pct / 100), 2)"""
        )).scalar()
    logging.info("Rows in table: %s, wrong amounts: %s", total, wrong)
    if total > 0 and wrong == 0:
        logging.info("step_8 validation successfully completed.")
    else:
        logging.error("step_8 validation failed.")
except Exception as error:
    logging.error("step_8 failed: %s", error)

end_time = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
logging.info("csv_to_db_loader.py completed at %s", end_time)