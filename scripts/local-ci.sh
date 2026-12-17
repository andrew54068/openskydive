#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

PORTABLE_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --portable)
      PORTABLE_ONLY=1
      ;;
    -h|--help)
      echo "Usage: $0 [--portable]"
      echo "  --portable  Run portable Python corpora, mock, benchmark, runtime, and CLI checks only."
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

unset OPENAI_API_KEY ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_API_KEY \
  GEMINI_API_KEY GOOGLE_API_KEY GOOGLE_GENAI_API_KEY OPENROUTER_API_KEY \
  AI_GATEWAY_API_KEY CODEX_API_KEY DEEPSEEK_API_KEY AZURE_OPENAI_API_KEY \
  XAI_API_KEY MISTRAL_API_KEY GROQ_API_KEY TOGETHER_API_KEY OPENSKY_CUSTOM_API_KEY

export OPENSKYDIVE_FIXTURE_MODE=1
export PYTEST_XDIST_AUTO_NUM_WORKERS=2
export MAKEFLAGS="-j 2"

echo "==> [1/8] Validate eval corpora..."
python3 corpora/validate_corpora.py

echo "==> [2/8] Run corpora unit tests..."
python3 -m unittest corpora/test_validate_corpora.py -v

echo "==> [3/8] Validate research JSON wire examples..."
python3 research/check_json_examples.py

echo "==> [4/8] Run deterministic mock subscription stdio server tests..."
python3 -m unittest discover -s mocks -p "test_*.py" -v

echo "==> [5/8] Run benchmark harness unit tests..."
python3 -m unittest discover -s benchmarks -p "test_*.py" -v

echo "==> [6/8] Run OpenSkydive Python runtime & daemon/MCP/CLI tests..."
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

echo "==> [7/8] Run CLI passive doctor audit..."
./bin/openskydive doctor

echo "==> [8/8] Run CLI offline self-test..."
./bin/openskydive self-test

if [[ "$PORTABLE_ONLY" -eq 0 && "$(uname -s)" == "Darwin" ]]; then
  echo "==> [9/13] Run Swift 6 OpenSkydiveCore XCTests (--num-workers 2)..."
  swift test --package-path app --parallel --num-workers 2

  echo "==> [10/13] Build & sign dist/OpenSkydive.app..."
  bash scripts/package-app.sh

  echo "==> [11/13] Verify code signature on dist/OpenSkydive.app..."
  codesign --verify --deep --strict dist/OpenSkydive.app

  echo "==> [12/13] Run OpenSkydive.app offline --self-test (0 TCC)..."
  dist/OpenSkydive.app/Contents/MacOS/OpenSkydive --self-test

  echo "==> [13/13] Run Phase 4 objective release gate verifier..."
  python3 benchmarks/verify_gates.py
fi

echo "==> OpenSkydive local CI completed cleanly (0 paid API keys, 0 TCC prompts)."
