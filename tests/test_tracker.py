import csv
from concurrent.futures import ThreadPoolExecutor

from src.tracker import CsvTracker, NullTracker, build_tracker


def test_existing_header_order_is_respected(tmp_path):
    path = tmp_path / "tracking.csv"
    path.write_text("status,asin,product_title\nok,B0EXIST001,Existing\n")
    tracker = CsvTracker(path, ["asin", "product_title", "status"])
    tracker.upsert({"asin": "B0TEST0001", "product_title": "Test", "status": "scraped"})
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[-1] == {"asin": "B0TEST0001", "product_title": "Test", "status": "scraped"}


def test_concurrent_tracking_updates_do_not_lose_rows(tmp_path):
    path = tmp_path / "tracking.csv"
    def write(index):
        CsvTracker(path).upsert({"asin": f"B0{index:08d}", "status": "scraped"})
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(25)))
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 25
    assert len({row["asin"] for row in rows}) == 25


def test_disable_really_disables_tracking(pipeline_config):
    tracker = build_tracker(pipeline_config)
    assert isinstance(tracker, NullTracker)
    tracker.upsert({"asin": "B0TEST0001"})


def test_product_copy_is_never_written_as_formula(tmp_path):
    path = tmp_path / "tracking.csv"
    CsvTracker(path).upsert({"asin": "B0TEST0001", "product_title": "=1+1"})
    with path.open(newline="") as stream:
        assert next(csv.DictReader(stream))["product_title"] == "'=1+1"
