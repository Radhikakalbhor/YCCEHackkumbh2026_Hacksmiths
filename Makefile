PY ?= python

.PHONY: setup run eval train test smoke frontend

setup:
	$(PY) -m pip install -r requirements.txt
	$(PY) -m backend.db
	cd frontend && npm install

run:
	$(PY) -m uvicorn backend.api.main:app --host 0.0.0.0 --port 8000

frontend:
	cd frontend && npm run dev

train:
	$(PY) -m backend.qc.train

eval:
	$(PY) -m eval.eval_qc

test:
	$(PY) -m pytest -q tests

smoke:
	$(PY) -m eval.smoke
