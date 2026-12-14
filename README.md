# TPEMS — Gujarat Vidyapith (Django 5.2 LTS)

Transparent Practical Evaluation & Monitoring System built with **Django 5.2 LTS**, **HTMX**, **MySQL 8 / SQLite**, **ReportLab**, and **Sarvam AI**.

## Quick Start (Local Development)

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python manage.py migrate
python manage.py seed_tpems
python manage.py runserver
```

### Migrating Existing Data from Streamlit (`tpems.db`)

```bash
python manage.py import_legacy_tpems --sqlite-path /path/to/tpems.db --assets-dir /path/to/assets
```

### Running Tests

```bash
pytest -v
```

### Production Deployment (Docker + Gunicorn + MySQL 8)

```bash
cp .env.example .env
# Edit .env with production SECRET_KEY, MYSQL_* credentials, ADMIN_EMAILS, ADMIN_PASSWORD
docker compose up -d --build
```
