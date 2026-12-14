# Run the demo and tests locally

Use Python 3.11 or later. From a fresh checkout on macOS or Linux, run the following commands in the repository root. Saved extractions let you explore the demo without an API key.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
streamlit run app.py
```

Select **All families** and search for **F008** or **F002**. Open the selected family in the review queue to compare the contract evidence with billing setup.

Stop Streamlit with Ctrl+C, then run the benchmark and tests in the same environment.

```bash
python scripts/evaluate_day4.py
python -m pytest -q
```
