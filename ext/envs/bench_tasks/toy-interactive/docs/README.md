# Controller API (toy)

The controller runs locally. Its address is in `TASK.md` and in `.bench_service`
in your working directory.

- `GET /state` returns `state=<LOCKED|UNLOCKED|READY>`
- `GET /hint` returns `code=<unlock code>`
- `POST /unlock` with the unlock code as the request body
- `POST /arm` (only works once unlocked)

`client.py` in this folder is a minimal client, for example:

    python3 docs/client.py GET /state
    python3 docs/client.py POST /unlock 1234
