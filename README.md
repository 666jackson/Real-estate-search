# Real-estate search

Map-based search of Greater Taipei housing transactions by total price.

Data: Taiwan government open data (Ministry of the Interior actual-price registry and others),
used under the Open Government Data License, version 1.0.

## Run

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```
