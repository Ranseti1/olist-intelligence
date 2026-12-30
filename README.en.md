# Olist Intelligence

[中文说明](README.md) · [Executive summary (Chinese)](assets/report_samples/olist_executive_summary.pdf) · [Methodology (Chinese)](docs/methodology.md)

A local decision-support application for e-commerce operations. Seven views cover performance monitoring, fulfillment diagnostics, customer outreach, seller investigations, capacity simulation, reporting and dataset versioning. The interface and example reports are in Chinese.

The project replays 96,470 delivered orders. Among scored late orders, 62.40% received one or two stars. Yet on-time orders contributed 67.55% of all negative reviews. The outreach model ranks orders still awaiting feedback at the daily cutoff. Historical ranking performance does not establish the effect of contacting a customer. Candidate-pool ceilings (38.67% in W3) explain why adding investigation capacity may not improve future coverage.

## Run locally

Use Python 3.12 (verified with 3.12.4) and Node.js 20 or 22 (verified with 22.23.4). Place all nine original CSVs from [Olist on Kaggle](https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce) in `data/raw/`. Use a virtual environment and run from the repository root. For reproducible installs, prefer the verified lock file `backend/requirements.lock.txt`.

```sh
python -m pip install -r backend/requirements.lock.txt
python bootstrap.py
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

In a second terminal run `cd frontend`, `npm ci`, then `npm run dev`. Open [the dashboard](http://127.0.0.1:5174/olist/workbench). To preview the production build, run `npm run build` then `npm run preview` and open [http://127.0.0.1:4173/olist/workbench](http://127.0.0.1:4173/olist/workbench); the preview server proxies `/api` to the backend on port 8000. The bootstrap script builds the local database and trains the models. For Chinese PDF export, install a compatible Chinese font and set `OLIST_CJK_FONT` to its TrueType file if needed.

Code is distributed under the [MIT license](LICENSE). Olist data is governed separately by the dataset terms. This application is intended for local use.
