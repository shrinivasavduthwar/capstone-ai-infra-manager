"""Cost per hour at AWS list price (H5), from the static table the pilot results used (price_table.json).

The Overview tile shows WORKER cost (web-usable workers x worker price): the same quantity Results compares
(pilot_report.json web_worker_usd). The server is always on; its price is shown as a separate line.
"""
import json
from pathlib import Path

TABLE = json.loads((Path(__file__).with_name("price_table.json")).read_text())


def worker_usd_per_hour(table: dict = TABLE) -> float:
    if table.get("worker_usd_per_hour") is not None:        # the value Results (pilot1) used
        return table["worker_usd_per_hour"]
    return worker_usd_formula(table)


def worker_usd_formula(table: dict = TABLE) -> float:
    inst = table["ec2_hourly"][table["worker_type"]]
    disk = table["worker_disk_gb"] * table["gp3_gb_month"] / table["hours_per_month"]
    return round(inst + table["public_ipv4_hourly"] + disk, 5)


def server_usd_per_hour(table: dict = TABLE) -> float:
    return round(table["ec2_hourly"][table["server_type"]] + table["public_ipv4_hourly"], 5)


def cost_now(web_workers: int | None, table: dict = TABLE) -> dict | None:
    if web_workers is None:
        return None
    w = worker_usd_per_hour(table)
    return {"web_workers": int(web_workers), "worker_usd_per_hour": round(int(web_workers) * w, 4),
            "worker_price": w, "server_usd_per_hour": server_usd_per_hour(table),
            "label": table["label"], "currency": table["currency"]}


def public() -> dict:
    return {**TABLE, "worker_usd_per_hour": worker_usd_per_hour(), "server_usd_per_hour": server_usd_per_hour()}
