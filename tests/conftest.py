import os

# Region defaults only here -- fine for both unit and integration tests.
# The fake AWS *credential* values live in tests/unit/conftest.py instead,
# scoped to only the unit suite, so they can never shadow real credentials
# when running the integration suite against real AWS.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

# load_lambda.py reads these at import time, so they must exist before
# any test module imports it
os.environ.setdefault("DB_HOST", "fake-db-host")
os.environ.setdefault("DB_PORT", "5432")
os.environ.setdefault("DB_NAME", "fake_db")
os.environ.setdefault("DB_USER", "fake_user")
os.environ.setdefault("SNS_TOPIC_ARN", "arn:aws:sns:us-east-1:123456789012:fake-topic")
os.environ.setdefault("PROCESSED_BUCKET", "fake-processed-bucket")