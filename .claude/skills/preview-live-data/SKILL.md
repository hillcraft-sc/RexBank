---
name: preview-live-data
description: Run a changed module (classify.py and friends) against the running container's real data without touching the deployed app, and diff classification old vs new. Use before shipping any classification or derived-view change.
---

# Previewing a change against live data

To see a change against real data without touching the running app, stream the changed module into the container's `/tmp` and run it there (`docker cp` can't write to the container's tmpfs `/tmp`, so use stdin):

```sh
docker compose exec -T finances mkdir -p /tmp/y
docker compose exec -T finances sh -c 'cat > /tmp/y/classify.py' < classify.py
docker compose exec -T -w /tmp/y -e PYTHONPATH=/tmp/y:/app finances /app/.venv/bin/python -c "..."
```

Use `-w /tmp/y` (with `-c`, the working directory comes first on `sys.path`, so `-w /app` silently loads the deployed module). Copy `household_config.py` and `profiles.py` along with `classify.py` (the sorting rules are read from the database, so the preview uses the live ones). Never copy `db.py` into the preview dir: it finds `data/` relative to its own file and would open an empty DB. `/tmp` in the container is wiped on every redeploy. For a classification change, load the deployed `/app/classify.py` under another name with `importlib` and diff `flow`/`group` per transaction between old and new.
