"""Scan BankDemo (with data profiling) and save the results.

Writes three files into the output folder and prints the text report.

Usage: python -m scripts.scan_report
"""
import os

from src.connectors.mssql import make_engine
from src.inspector.report import format_report, save_excel, save_json
from src.inspector.scan import scan

meta = scan(make_engine(), os.environ["MSSQL_DB"], profile=True)

report = format_report(meta)
with open("output/bankdemo_report.txt", "w", encoding="utf-8") as f:
    f.write(report)
save_json(meta, "output/bankdemo_scan.json")
save_excel(meta, "output/bankdemo_scan.xlsx")

print(report)
print("saved: output/bankdemo_report.txt, output/bankdemo_scan.json, output/bankdemo_scan.xlsx")
