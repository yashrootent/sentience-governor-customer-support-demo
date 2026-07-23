.PHONY: setup serve demo test clean

setup:
	uv sync

serve:
	uv run uvicorn customer_support.server:app --host 127.0.0.1 --port 8090 --reload

demo:
	uv run python -m customer_support.demo

test:
	uv run python -m pytest -q

clean:
	rm -f customer_support.db traces/customer_support.jsonl
