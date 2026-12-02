import os

# Dummy AWS creds so boto3/moto never try to reach real AWS or real
# credential sources during mocked unit tests. Scoped to tests/unit/ only --
# tests/integration/ must use the real credential chain untouched.
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_SECURITY_TOKEN", "testing")
os.environ.setdefault("AWS_SESSION_TOKEN", "testing")
