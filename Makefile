PYTHON ?= python3.12
VENV := .venv/bin/python
export PIP_DISABLE_PIP_VERSION_CHECK = 1
export OMP_NUM_THREADS ?= 2
export OPENBLAS_NUM_THREADS ?= 2

.PHONY: setup setup-workstation setup-website masks test test-workstation test-website e2e package

setup: setup-workstation setup-website

setup-workstation:
	cd workstation && $(PYTHON) -m venv .venv
	cd workstation && $(VENV) -m pip install --require-hashes --only-binary=:all: -r requirements-test.lock
	cd workstation && $(VENV) -m pip check
	cd workstation && $(VENV) -m scripts.install_darktable

setup-website:
	npm --prefix website ci --no-fund --no-audit

# Build a candidate. Activate the printed release separately after reviewing it.
masks:
	cd workstation && $(VENV) -m scripts.install_mask_tools $(MASK_FLAGS)

test: test-workstation test-website

test-workstation:
	cd workstation && $(VENV) -m pytest -q -rs tests

test-website:
	cd website && node worker/index.test.mjs
	npm --prefix website run build:fixture
	npm --prefix website run validate -- --fixture

e2e: test-website
	cd website && node scripts/compare-browser.mjs

package:
	npm --prefix website run build
	npm --prefix website run validate
