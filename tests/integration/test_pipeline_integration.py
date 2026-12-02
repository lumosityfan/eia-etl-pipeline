import json
import os

import boto3
import pytest

pytestmark = pytest.mark.integration

REQUIRED_ENV = ["RAW_BUCKET", "PROCESSED_BUCKET", "DB_HOST", "DB_NAME", "DB_USER", "SNS_TOPIC_ARN"]
_missing = [v for v in REQUIRED_ENV if not os.environ.get(v)]
if _missing:
    pytest.skip(
        f"Integration tests need real AWS/RDS config as env vars; missing: {_missing}. "
        f"Export them, then run `pytest -m integration -v`.",
        allow_module_level=True,
    )

os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", os.environ["AWS_DEFAULT_REGION"])
os.environ["DB_TABLE"] = "demand_readings_test"  # isolated table -- never the real one

import load_lambda
import transform_lambda

RAW_KEY = "raw/dt=1999-01-01/integration-test.json"
TEST_RESPONDENT = "ZZTEST"


@pytest.fixture
def cleanup():
    """Always remove whatever this test wrote, pass or fail."""
    written = {"s3_keys": [], "db_rows": False}
    yield written

    s3 = boto3.client("s3")
    for key, bucket in written["s3_keys"]:
        s3.delete_object(Bucket=bucket, Key=key)

    if written["db_rows"]:
        conn = load_lambda.get_connection()
        try:
            conn.run(f"DELETE FROM {load_lambda.DB_TABLE} WHERE respondent = :r", r=TEST_RESPONDENT)
        finally:
            conn.close()


def test_transform_then_load_end_to_end_is_idempotent(cleanup):
    raw_bucket = os.environ["RAW_BUCKET"]
    processed_bucket = os.environ["PROCESSED_BUCKET"]

    rows = [
        {"period": "2026-11-17T00", "respondent": TEST_RESPONDENT,
         "respondent-name": "Integration Test Region", "type": "D", "value": "111"},
        {"period": "2026-11-17T00", "respondent": TEST_RESPONDENT,
         "respondent-name": "Integration Test Region", "type": "DF", "value": "100"},
    ]
    s3 = boto3.client("s3")
    s3.put_object(Bucket=raw_bucket, Key=RAW_KEY, Body=json.dumps({"rows": rows}).encode())
    cleanup["s3_keys"].append((RAW_KEY, raw_bucket))

    # ---- transform ----
    transform_result = transform_lambda.lambda_handler({"s3_key": RAW_KEY}, None)
    assert transform_result["row_count"] == 1
    processed_key = transform_result["s3_key"]
    cleanup["s3_keys"].append((processed_key, processed_bucket))

    # ---- load (first run: initial insert) ----
    load_result_1 = load_lambda.lambda_handler({"s3_key": processed_key}, None)
    cleanup["db_rows"] = True
    assert load_result_1["row_count"] == 1

    conn = load_lambda.get_connection()
    try:
        rows_in_db = conn.run(
            f"SELECT demand_actual_mwh, demand_forecast_mwh, forecast_error_mwh "
            f"FROM {load_lambda.DB_TABLE} WHERE respondent = :r",
            r=TEST_RESPONDENT,
        )
    finally:
        conn.close()
    assert len(rows_in_db) == 1
    actual, forecast, error = rows_in_db[0]
    assert actual == 111.0
    assert forecast == 100.0
    assert error == forecast - actual

    # ---- load again (rerun: must update in place, not duplicate) ----
    load_result_2 = load_lambda.lambda_handler({"s3_key": processed_key}, None)
    assert load_result_2["row_count"] == 1

    conn = load_lambda.get_connection()
    try:
        count = conn.run(
            f"SELECT count(*) FROM {load_lambda.DB_TABLE} WHERE respondent = :r",
            r=TEST_RESPONDENT,
        )[0][0]
    finally:
        conn.close()
    assert count == 1  # rerun upserted in place, did not duplicate
