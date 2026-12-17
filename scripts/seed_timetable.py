"""Seed the DynamoDB FogTimetable table from src/data/timetable_demo.csv."""
import csv
import sys
from pathlib import Path
import boto3

CSV_PATH = Path(__file__).resolve().parents[1] / "src" / "data" / "timetable_demo.csv"


def main():
    if len(sys.argv) < 2:
        print("Usage: python scripts/seed_timetable.py <TimetableTableName> [region]")
        sys.exit(1)
    table_name = sys.argv[1]
    region = sys.argv[2] if len(sys.argv) > 2 else "ap-south-1"
    table = boto3.resource("dynamodb", region_name=region).Table(table_name)

    count = 0
    with CSV_PATH.open("r", encoding="utf-8") as fh, table.batch_writer() as batch:
        for row in csv.DictReader(fh):
            dep = int(row["depMin"])
            batch.put_item(
                Item={
                    "station": row["station"],
                    "depKey": f"{dep:04d}#{row['train']}",
                    "depMin": dep,
                    "train": row["train"],
                    "name": row["name"],
                    "destination": row["destination"],
                    "isDemo": True,
                    "source": "demo-timetable-csv",
                }
            )
            count += 1
    print(f"Seeded {count} timetable entries into {table_name} ({region}).")


if __name__ == "__main__":
    main()
