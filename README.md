# smoketester

Functional smoke tester (`smoketester.py`) for the ofshore.dev apps. It runs checks on a timer, validates responses with the Claude API, and saves results to Supabase (`smoke_test_results`).

## How to run

`pip install -r requirements.txt`, then `python smoketester.py`. The `Dockerfile` runs the same command.

## Environment variables

- `ANTHROPIC_API_KEY`
- `CHECK_INTERVAL`
- `SUPABASE_KEY`
- `SUPABASE_URL`
