#!/usr/bin/env bash
# Start the web page inside the app container.
#   docker compose exec app bash scripts/run_ui.sh        (then open http://localhost:8501)
# Stop it with Ctrl+C. The options keep Streamlit from asking for an email or sending usage data.
exec python -m streamlit run src/ui/app.py \
  --server.headless true \
  --server.address 0.0.0.0 \
  --server.port 8501 \
  --browser.gatherUsageStats false
