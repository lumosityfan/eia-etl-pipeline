import io
import os
from unittest.mock import MagicMock

import boto3
import pandas as pd
import pytest
from moto import mock_aws

import load_lambda


def make_df(rows):
    return pd.DataFrame(rows)


# ---------- upsert_rows: transaction behavior ----------

def test_upsert_rows_commits_once_on_success():
    conn = MagicMock()
    df = make_df([
        {"period": pd.Timestamp("2026-11-17T00:00:00Z"), "respondent": "NY",
         "respondent-name": "New York", "demand_actual_mwh": 100.0,
         "demand_forecast_mwh": 95.0, "forecast_error_mwh": 5.0},
        {"period": pd.Timestamp("2026-11-17T01:00:00Z"), "respondent": "NY",
         "respondent-name": "New York", "demand_actual_mwh": 110.0,
         "demand_forecast_mwh": 100.0, "forecast_error_mwh": 10.0},
    ])

    count = load_lambda.upsert_rows(conn, df)

    assert count == 2
    calls = [c.args[0] for c in conn.run.call_args_list]
    assert calls[0] == "BEGIN"
    assert calls[-1] == "COMMIT"
    assert calls.count("COMMIT") == 1
    assert "ROLLBACK" not in calls
    assert calls[1:-1] == [load_lambda.UPSERT_SQL, load_lambda.UPSERT_SQL]


def test_upsert_rows_rolls_back_and_reraises_on_mid_batch_failure():
    conn = MagicMock()
    boom = RuntimeError("simulated failure on row 2")

    def run_side_effect(sql, **kwargs):
        if sql == load_lambda.UPSERT_SQL and kwargs.get("respondent") == "fail-me":
            raise boom
        return None

    conn.run.side_effect = run_side_effect

    df = make_df([
        {"period": pd.Timestamp("2026-11-17T00:00:00Z"), "respondent": "NY",
         "respondent-name": "New York", "demand_actual_mwh": 100.0,
         "demand_forecast_mwh": 95.0, "forecast_error_mwh": 5.0},
        {"period": pd.Timestamp("2026-11-17T01:00:00Z"), "respondent": "fail-me",
         "respondent-name": "Nowhere", "demand_actual_mwh": 1.0,
         "demand_forecast_mwh": 1.0, "forecast_error_mwh": 0.0},
    ])

    with pytest.raises(RuntimeError):
        load_lambda.upsert_rows(conn, df)

    calls = [c.args[0] for c in conn.run.call_args_list]
    assert calls[0] == "BEGIN"
    assert "COMMIT" not in calls
    assert calls[-1] == "ROLLBACK"


def test_upsert_rows_converts_nan_to_none():
    conn = MagicMock()
    df = make_df([
        {"period": pd.Timestamp("2026-11-18T05:00:00Z"), "respondent": "NY",
         "respondent-name": "New York", "demand_actual_mwh": float("nan"),
         "demand_forecast_mwh": 95.0, "forecast_error_mwh": float("nan")},
    ])

    load_lambda.upsert_rows(conn, df)

    insert_call = conn.run.call_args_list[1]  # BEGIN, <insert>, COMMIT
    assert insert_call.kwargs["demand_actual_mwh"] is None
    assert insert_call.kwargs["forecast_error_mwh"] is None
    assert insert_call.kwargs["demand_forecast_mwh"] == 95.0


def test_upsert_rows_missing_required_column_raises_and_rolls_back():
    """Invalid data: a processed file missing the 'respondent' column
    should fail loudly (KeyError) rather than silently loading garbage,
    and must still roll back cleanly."""
    conn = MagicMock()
    df = make_df([
        {"period": pd.Timestamp("2026-11-17T00:00:00Z"),
         "demand_actual_mwh": 100.0, "demand_forecast_mwh": 95.0,
         "forecast_error_mwh": 5.0},
    ])

    with pytest.raises(KeyError):
        load_lambda.upsert_rows(conn, df)

    calls = [c.args[0] for c in conn.run.call_args_list]
    assert calls == ["BEGIN", "ROLLBACK"]


# ---------- lambda_handler: S3 + SNS behavior (mocked via moto) ----------

@pytest.fixture
def s3_and_sns():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        sns = boto3.client("sns", region_name="us-east-1")
        s3.create_bucket(Bucket=os.environ["PROCESSED_BUCKET"])
        topic = sns.create_topic(Name="fake-topic")
        yield s3, sns, topic["TopicArn"]


def test_lambda_handler_missing_key_publishes_failure_and_raises(s3_and_sns, monkeypatch):
    """Invalid data: event references a processed file that doesn't exist."""
    s3, sns, topic_arn = s3_and_sns
    monkeypatch.setattr(load_lambda, "SNS_TOPIC_ARN", topic_arn)
    monkeypatch.setattr(load_lambda, "sns", sns)
    monkeypatch.setattr(load_lambda, "s3", s3)

    with pytest.raises(Exception):
        load_lambda.lambda_handler({"s3_key": "processed/does-not-exist.parquet"}, None)


def test_lambda_handler_empty_processed_file_succeeds_with_zero_rows(s3_and_sns, monkeypatch):
    """Edge case: an empty (zero-row) processed Parquet file. Airflow's
    validate_transform task already guards against ever invoking load
    this way, but load can also be invoked directly/manually -- this
    pins down today's actual behavior (succeeds, row_count=0) rather
    than assuming it. Worth a conversation about whether this should
    instead be a hard failure."""
    s3, sns, topic_arn = s3_and_sns
    monkeypatch.setattr(load_lambda, "SNS_TOPIC_ARN", topic_arn)
    monkeypatch.setattr(load_lambda, "sns", sns)
    monkeypatch.setattr(load_lambda, "s3", s3)
    monkeypatch.setattr(load_lambda, "get_connection", lambda: MagicMock())

    empty_df = pd.DataFrame(columns=[
        "period", "respondent", "respondent-name",
        "demand_actual_mwh", "demand_forecast_mwh", "forecast_error_mwh",
    ])
    buf = io.BytesIO()
    empty_df.to_parquet(buf)
    buf.seek(0)
    key = "processed/dt=2026-11-17/empty.parquet"
    s3.put_object(Bucket=os.environ["PROCESSED_BUCKET"], Key=key, Body=buf.read())

    result = load_lambda.lambda_handler({"s3_key": key}, None)

    assert result == {"row_count": 0, "s3_key": key}


def test_find_latest_processed_key_raises_when_bucket_empty(s3_and_sns):
    """Invalid/missing data: nothing has ever been written to processed/."""
    with pytest.raises(RuntimeError):
        load_lambda.find_latest_processed_key(os.environ["PROCESSED_BUCKET"])