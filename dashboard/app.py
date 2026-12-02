import os
from datetime import datetime, timezone

import boto3
import pandas as pd
import pg8000.native
import plotly.express as px
import streamlit as st

st.set_page_config(page_title="EIA Electricity Demand Dashboard", layout="wide")

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.environ.get("DB_PORT", "5432"))
DB_NAME = os.environ["DB_NAME"]
DB_USER = os.environ.get("DB_USER", "dashboard_reader")
DB_TABLE = os.environ.get("DB_TABLE", "demand_readings")
AWS_REGION = os.environ.get("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))

STALE_HOURS_THRESHOLD = 36


@st.cache_data(ttl=300)
def load_data() -> pd.DataFrame:
    rds = boto3.client("rds", region_name=AWS_REGION)
    token = rds.generate_db_auth_token(
        DBHostname=DB_HOST, Port=DB_PORT, DBUsername=DB_USER, Region=AWS_REGION,
    )
    conn = pg8000.native.Connection(
        user=DB_USER, host=DB_HOST, port=DB_PORT, database=DB_NAME,
        password=token, ssl_context=True,
    )
    try:
        rows = conn.run(
            f"SELECT period, respondent, respondent_name, demand_actual_mwh, "
            f"demand_forecast_mwh, forecast_error_mwh FROM {DB_TABLE} ORDER BY period"
        )
        columns = [c["name"] for c in conn.columns]
    finally:
        conn.close()
    df = pd.DataFrame(rows, columns=columns)
    df["period"] = pd.to_datetime(df["period"], utc=True)
    return df


st.title("EIA Electricity Demand Pipeline")
st.caption("Hourly actual demand vs. day-ahead forecast, by grid respondent region.")

try:
    df = load_data()
except Exception as exc:
    st.error(f"Could not load data from the database: {exc}")
    st.stop()

if df.empty:
    st.warning("No rows in the database yet -- run the pipeline first.")
    st.stop()

# ---------- sidebar filters ----------
respondents = sorted(df["respondent"].unique())
selected = st.sidebar.multiselect(
    "Respondent(s)", respondents, default=respondents[:1] if respondents else [],
)
min_date = df["period"].min().date()
max_date = df["period"].max().date()
date_range = st.sidebar.date_input(
    "Date range", (min_date, max_date), min_value=min_date, max_value=max_date,
)

filtered = df[df["respondent"].isin(selected)] if selected else df.iloc[0:0]
if isinstance(date_range, tuple) and len(date_range) == 2:
    start, end = date_range
    filtered = filtered[(filtered["period"].dt.date >= start) & (filtered["period"].dt.date <= end)]

# ---------- pipeline health panel ----------
st.subheader("Pipeline health")
latest_period = df["period"].max()
staleness_hours = (datetime.now(timezone.utc) - latest_period).total_seconds() / 3600

col1, col2, col3, col4 = st.columns(4)
col1.metric("Total rows", f"{len(df):,}")
col2.metric("Respondents", df["respondent"].nunique())
col3.metric("Latest period (UTC)", latest_period.strftime("%Y-%m-%d %H:%M"))
col4.metric("Hours since latest data", f"{staleness_hours:.1f}")

if staleness_hours > STALE_HOURS_THRESHOLD:
    st.warning(
        f"Latest data is {staleness_hours:.0f} hours old (threshold: "
        f"{STALE_HOURS_THRESHOLD}h) -- the pipeline may not have run recently."
    )

st.divider()

if filtered.empty:
    st.info("Select at least one respondent in the sidebar to see charts.")
    st.stop()

# ---------- demand vs forecast ----------
st.subheader("Demand vs. forecast")
melted = filtered.melt(
    id_vars=["period", "respondent"],
    value_vars=["demand_actual_mwh", "demand_forecast_mwh"],
    var_name="series", value_name="mwh",
).dropna(subset=["mwh"])
melted["series"] = melted["series"].map(
    {"demand_actual_mwh": "Actual", "demand_forecast_mwh": "Forecast"}
)
fig1 = px.line(
    melted, x="period", y="mwh", color="series",
    line_dash="respondent" if len(selected) > 1 else None,
    labels={"mwh": "MWh", "period": "Time (UTC)"},
)
st.plotly_chart(fig1, use_container_width=True)

# ---------- forecast error ----------
st.subheader("Forecast error")
error_df = filtered.dropna(subset=["forecast_error_mwh"])
if error_df.empty:
    st.info("No rows with both actual and forecast values in this selection yet "
            "(future hours only have a forecast, no actual yet).")
else:
    tab1, tab2 = st.tabs(["Error over time", "Error distribution"])
    with tab1:
        fig2 = px.line(
            error_df, x="period", y="forecast_error_mwh", color="respondent",
            labels={"forecast_error_mwh": "Forecast - Actual (MWh)", "period": "Time (UTC)"},
        )
        fig2.add_hline(y=0, line_dash="dot", line_color="gray")
        st.plotly_chart(fig2, use_container_width=True)
    with tab2:
        fig3 = px.histogram(
            error_df, x="forecast_error_mwh", color="respondent", nbins=40,
            labels={"forecast_error_mwh": "Forecast - Actual (MWh)"},
        )
        st.plotly_chart(fig3, use_container_width=True)
        mae = error_df["forecast_error_mwh"].abs().mean()
        st.caption(f"Mean absolute forecast error across this selection: {mae:.1f} MWh")

with st.expander("Raw data"):
    st.dataframe(filtered.sort_values("period", ascending=False), use_container_width=True)