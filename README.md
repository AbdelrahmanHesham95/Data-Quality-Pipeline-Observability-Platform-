# Online Retail Data Engineering Platform

## Overview
An end-to-end retail data pipeline focused on data transformation, data quality, orchestration, and monitoring.

## Technologies
- Python and Pandas
- Apache Airflow
- Docker Compose
- Prometheus
- Grafana

## Pipeline
1. Read raw retail data.
2. Validate and transform records.
3. Store valid records in the Silver layer.
4. Isolate rejected records in Quarantine.
5. Generate a data quality report.
6. Monitor pipeline metrics using Prometheus and Grafana.

## Project Structure
- src/processing/: Pipeline implementation and tests
- dags/: Airflow DAG
- data/lake/: Data layers
- data/reports/: Reports and notebook
- monitoring/: Prometheus and Grafana configuration
- docker-compose.yaml: Airflow services
- monitoring-compose.yaml: Monitoring services
- requirements.txt: Python dependencies

## Setup
1. Install Docker Desktop and Git.
2. Copy `.env.example` to `.env`.
3. Update local credentials in `.env`.
4. Review the Docker Compose configuration.
5. Install Python dependencies with `pip install -r requirements.txt` for local execution.

## Data and Security
Generated datasets and secrets should not be committed to Git.
Use an authorized copy of the source dataset.

## Project Status
End-to-end retail data processing with data quality checks and monitoring.

## Grafana Dashboard

![Grafana Dashboard](docs/images/grafana.PNG)
