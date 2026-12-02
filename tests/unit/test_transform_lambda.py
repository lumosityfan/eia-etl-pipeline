import io
import json
import os

import boto3
import pandas as pd
import pytest
from moto import mock_aws

import transform_lambda


RAW_BUCKET = "fake-raw-bucket"
PROCESSED_BUCKET = os.environ["PROCESSED_BUCKET"]


@pytest.fixture
def s3_buckets():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=RAW_BUCKET)
        s3.create_bucket(Bucket=PROCESSED_BUCKET)
        yield s3


def put_raw(s3, key, rows):
    s3.put_object(Bucket=RAW_BUCKET, Key=key, Body=json.dumps({"rows": rows}).encode())


# ---------- find_latest_raw_key ----------

def test_find_latest_raw_key_raises_when_bucket_empty(s3_buckets):
    with pytest.raises(RuntimeError):
        transform_lambda.find_latest_raw_key(RAW_BUCKET)


def test_find_latest_raw_key_returns_an_existing_key(s3_buckets):
    put_raw(s3_buckets, "raw/dt=2026-11-17/a.json", [])
    put_raw(s3_buckets, "raw/dt=2026-11-17/b.json", [])
    latest = transform_lambda.find_latest_raw_key(RAW_BUCKET)
    assert latest in {"raw/dt=2026-11-17/a.json", "raw/dt=2026-11-17/b.json"}


# ---------- load_raw_rows ----------

def test_load_raw_rows_returns_rows_list(s3_buckets):
    rows = [{"period": "2026-11-17T00", "respondent": "NY", "respondent-name": "New York", "type": "D", "value": "100"}]
    put_raw(s3_buckets, "raw/dt=2026-11-17/good.json", rows)
    assert transform_lambda.load_raw_rows(RAW_BUCKET, "raw/dt=2026-11-17/good.json") == rows


def test_load_raw_rows_raises_on_malformed_json(s3_buckets):
    """Invalid data: the raw object isn't valid JSON at all."""
    s3_buckets.put_object(Bucket=RAW_BUCKET, Key="raw/dt=2026-11-17/bad.json", Body=b"not json{{{")
    with pytest.raises(json.JSONDecodeError):
        transform_lambda.load_raw_rows(RAW_BUCKET, "raw/dt=2026-11-17/bad.json")


def test_load_raw_rows_raises_when_rows_key_missing(s3_buckets):
    """Invalid data: valid JSON, but the response shape changed and
    there's no top-level "rows" key."""
    s3_buckets.put_object(
        Bucket=RAW_BUCKET, Key="raw/dt=2026-11-17/no_rows_key.json",
        Body=json.dumps({"response": []}).encode(),
    )
    with pytest.raises(KeyError):
        transform_lambda.load_raw_rows(RAW_BUCKET, "raw/dt=2026-11-17/no_rows_key.json")


# ---------- transform(): pure function, invalid-data focus ----------

def make_row(period="2026-11-17T00", respondent="NY", respondent_name="New York", type_="D", value="100"):
    return {"period": period, "respondent": respondent, "respondent-name": respondent_name, "type": type_, "value": value}


def test_transform_computes_forecast_error_for_full_pair():
    rows = [make_row(type_="D", value="100"), make_row(type_="DF", value="95")]
    out = transform_lambda.transform(rows)
    assert len(out) == 1
    assert out.iloc[0]["demand_actual_mwh"] == 100.0
    assert out.iloc[0]["demand_forecast_mwh"] == 95.0
    assert out.iloc[0]["forecast_error_mwh"] == -5.0  # forecast - actual


def test_transform_drops_rows_with_non_numeric_value():
    """Invalid data: a garbage value string instead of a number."""
    rows = [make_row(type_="D", value="not-a-number"), make_row(type_="DF", value="95")]
    out = transform_lambda.transform(rows)
    assert len(out) == 1
    assert "demand_actual_mwh" not in out.columns
    assert out.iloc[0]["demand_forecast_mwh"] == 95.0


def test_transform_drops_rows_missing_respondent():
    """Invalid data: a row with no respondent code at all."""
    rows = [
        {"period": "2026-11-17T00", "respondent-name": "New York", "type": "D", "value": "100"},
        make_row(type_="DF", value="95"),
    ]
    out = transform_lambda.transform(rows)
    assert len(out) == 1
    assert out.iloc[0]["demand_forecast_mwh"] == 95.0


def test_transform_drops_rows_with_malformed_period_string():
    """Invalid data: a malformed period string no longer crashes the
    whole batch -- it's coerced to NaT and dropped, same as a bad
    'value' would be."""
    rows = [make_row(period="not-a-real-period"), make_row(type_="DF", value="95")]
    out = transform_lambda.transform(rows)
    assert len(out) == 1
    assert out.iloc[0]["demand_forecast_mwh"] == 95.0


def test_transform_only_forecast_present_no_actual_yet():
    """Real-world case: a future hour that only has a day-ahead forecast,
    no actual demand yet."""
    rows = [make_row(type_="DF", value="95")]
    out = transform_lambda.transform(rows)
    assert len(out) == 1
    assert "demand_actual_mwh" not in out.columns
    assert out.iloc[0]["demand_forecast_mwh"] == 95.0
    assert "forecast_error_mwh" not in out.columns


def test_transform_drops_sentinel_zero_forecast():
    """Invalid data: EIA's API returns a literal 0 for the day-ahead
    forecast once a period is no longer genuinely day-ahead, rather than
    omitting it. A whole utility region never legitimately forecasts
    exactly 0 MWh, so this sentinel should be dropped like any other
    invalid value -- not recorded as a real forecast."""
    rows = [make_row(type_="D", value="18000"), make_row(type_="DF", value="0")]
    out = transform_lambda.transform(rows)
    assert len(out) == 1
    assert out.iloc[0]["demand_actual_mwh"] == 18000.0
    assert "demand_forecast_mwh" not in out.columns


def test_transform_keeps_zero_actual_demand():
    """A literal 0 is only treated as a sentinel for the forecast type
    (DF) -- an actual (D) reading of exactly 0 is left alone, since the
    sentinel behavior is specific to EIA's forecast series."""
    rows = [make_row(type_="D", value="0"), make_row(type_="DF", value="95")]
    out = transform_lambda.transform(rows)
    assert len(out) == 1
    assert out.iloc[0]["demand_actual_mwh"] == 0.0
    assert out.iloc[0]["demand_forecast_mwh"] == 95.0


def test_transform_empty_rows_list_returns_empty_dataframe():
    """Edge case: extract produced zero rows. transform() now returns a
    clean, correctly-shaped empty result instead of raising KeyError."""
    out = transform_lambda.transform([])
    assert len(out) == 0
    assert list(out.columns) == [
        "period", "respondent", "respondent-name",
        "demand_actual_mwh", "demand_forecast_mwh", "forecast_error_mwh",
    ]


def test_transform_all_rows_invalid_yields_empty_result():
    """All rows fail validation (bad value), but the columns still
    exist, so dropna empties the frame instead of crashing."""
    rows = [make_row(type_="D", value="garbage"), make_row(type_="DF", value="also-garbage")]
    out = transform_lambda.transform(rows)
    assert len(out) == 0


# ---------- write_processed_to_s3 / lambda_handler (moto) ----------

def test_write_processed_to_s3_round_trips(s3_buckets):
    df = pd.DataFrame([{"period": pd.Timestamp("2026-11-17T00:00:00Z"), "respondent": "NY", "demand_actual_mwh": 100.0}])
    key = transform_lambda.write_processed_to_s3(df, PROCESSED_BUCKET)
    assert key.startswith("processed/dt=")
    obj = s3_buckets.get_object(Bucket=PROCESSED_BUCKET, Key=key)
    round_tripped = pd.read_parquet(io.BytesIO(obj["Body"].read()))
    assert round_tripped.iloc[0]["demand_actual_mwh"] == 100.0


def test_lambda_handler_end_to_end_with_explicit_key(s3_buckets, monkeypatch):
    monkeypatch.setenv("RAW_BUCKET", RAW_BUCKET)

    rows = [make_row(type_="D", value="100"), make_row(type_="DF", value="95")]
    put_raw(s3_buckets, "raw/dt=2026-11-17/good.json", rows)

    result = transform_lambda.lambda_handler({"s3_key": "raw/dt=2026-11-17/good.json"}, None)

    assert result["row_count"] == 1
    assert result["s3_key"].startswith("processed/dt=")


def test_lambda_handler_raises_on_missing_raw_key(s3_buckets, monkeypatch):
    """Invalid data: event references a raw file that doesn't exist."""
    monkeypatch.setenv("RAW_BUCKET", RAW_BUCKET)

    with pytest.raises(Exception):
        transform_lambda.lambda_handler({"s3_key": "raw/dt=2026-11-17/does-not-exist.json"}, None)
