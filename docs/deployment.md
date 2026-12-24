---
title: Deploy and operate
description: Run synckey as a service, protect its state, and monitor traffic.
---

## Run under a supervisor

Run `synckey serve --foreground` under systemd, PM2, or a Windows service manager. This keeps the gateway attached to the process that monitors and restarts it.

On Linux, start with the repository's [example systemd unit](https://github.com/pmdnawaz1/synckey/blob/main/examples/synckey.service). Adapt it to your host before installing it.

1. Create the service account and give it access to a dedicated state directory, such as `/var/lib/synckey`.
2. Install synckey in the Python environment the service will use. Set `ExecStart` to the executable in that environment and set `WorkingDirectory` to an existing directory.
3. Set `Environment=SYNCKEY_HOME=/var/lib/synckey` in the service unit. Make sure that path is writable under the unit's filesystem restrictions. Run `synckey setup` as the same service account with the same environment setting.
4. Install the unit, run `sudo systemctl daemon-reload`, and start it with `sudo systemctl enable --now synckey`.
5. Check `sudo systemctl status synckey`, `sudo journalctl -u synckey`, and the gateway's local `/healthz` endpoint.

The [example PM2 config](https://github.com/pmdnawaz1/synckey/blob/main/examples/ecosystem.config.js) uses `python -m synckey serve --foreground`. Update its interpreter and environment to match your installation, then run `pm2 start examples/ecosystem.config.js` and `pm2 save`. Use `pm2 logs synckey` to inspect output.

## Expose a gateway to your apps

Leave the gateway bound to loopback if a local reverse proxy can reach it. Configure the proxy to terminate HTTPS and forward to `http://127.0.0.1:8787`. Keep the `Authorization` header and all API paths intact. For streaming, turn off buffering on the proxy route. Align its request-body and timeout limits with the workloads you accept.

Restrict direct access to the gateway. `/healthz` requires no key and exposes provider IDs and aggregate key state. Keep it private or restrict it to your health checker if those details should stay internal.

## Back up and rotate

- The unified key is stored as a hash. Keep the plaintext in your application's secret store. Running `synckey renew` replaces it, so update every client that uses the gateway.
- Provider credentials are encrypted on disk with the key in `secret.key`. Back up that file and the SQLite database securely, along with `config.toml`. Restore them together to retain access to the stored provider keys.
- Use a consistent SQLite backup or stop the service before copying state. Include any separate database path set with `SYNCKEY_DB`. Deferred prompts and results can also be present in backups.

## Monitor and scale

Use `synckey dash` for an interactive view, `synckey events` for recent rate limits and routing changes, and `synckey usage --spend` for estimated token costs. Compare estimates with your provider invoice for billing.

Run `synckey serve --foreground --workers 2` for two workers on one host. Use a single deployment with a shared local SQLite database. Workers coordinate reservations, key health and job claims. A crash after upstream success but before saving the result can cause a repeat operation.

For long-lived installations set `gateway.history_days` to limit usage and event history. [Queue retention](configuration.md#deferred-request-defaults) is separate. Check `synckey deferred list` for pending work before taking the gateway offline.

## Dashboard controls

Press **5** for queued and batch jobs or **6** for provider health, latency
and errors. In the keys and queue views use **j/k** to select a row.
Use **e/d** to enable or disable keys, **c** to cancel a queued job or **t**
to retry a failed job. Confirm with **y**. Other keys dismiss the confirmation.
