# Check an existing A2A service

Use only an approved URL. The standalone preview uses a2a-sdk 1.4.1 and httpx 0.29.0. The host may supply a short-lived A2A_CHECK_TOKEN. Use HTTPS for an authorized read-only target or HTTP on loopback. No peer daemon is required.

```sh
python -I service_check.py "$APPROVED_URL" --release "$BUILD" > report.json
python -I service_check.py --review < report.json
```

The default ListTasks check does not prove replay safety. JSON goes to stdout and explanations to stderr. Keep credentials out of build and retention declarations. Review only trusted reports locally. Their validity is at most 900 seconds and may be shortened by retention or authorization expiry. Recheck after restarts, upgrades, identity or configuration changes.

## Disposable services only

The following modes perform writes. Use fresh fixtures and test credentials. Never replay on a production task.

```sh
python -I service_check.py http://127.0.0.1:8100/a2a --isolated-replay
```

Exercise two handoffs and distinguish reading from permission to answer.

```sh
python -I service_check.py http://127.0.0.1:8100/a2a --isolated-handoff > report.json
python -I service_check.py --review --require handoff --require recoverStart < report.json
```

Pass repeated `--require` values for read, recoverStart, reply, result, handoff or revocation. Missing required observations, failures and expired reports return exit 1. A normal response can establish lookup conditions but cannot prove recovery from an actual lost acknowledgment. After a missing acknowledgment, query the original operation only.

[Comparison tests](service_check_trial.py) use a separately installed sample. For the owner fixture install the local receipt wheel in a clean environment with the locked dependencies.

```sh
python -m pip install --no-index --find-links "$WHEELS" "$RECEIPT_WHEEL" 'a2a-sdk[http-server]' uvicorn starlette mcp sqlalchemy aiosqlite greenlet
python -m pip check
python -B owner_only.py
python -B service_check_trial.py "$SAMPLE_PY" "$HELLO_WORLD"
```
