# Batch 16 - Pharma CSV Loader

Loads hospital pharmacy order CSV files into PostgreSQL.

## What it does
1. Reads settings from config/settings.ini
2. Rejects small or incomplete CSV files
3. Cleans the data and removes duplicates
4. Loads orders into pharma_clean_orders
5. Records each file in csv_load_audit
6. Moves files to data/archive or data/rejected

## How to run
1. pip install -r requirements.txt
2. Copy config/settings.example.ini to config/settings.ini and add your login
3. Put CSV files in data/incoming
4. python src/csv_to_db_loader.py

## Test result
7 rows read, 5 rows loaded, 1 file rejected.

## Note
Dates are read using two fixed formats (YYYY-MM-DD and DD/MM/YYYY),
because mixed parsing with dayfirst=True swapped day and month.