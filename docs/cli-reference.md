---
title: CLI reference
description: Find commands for setup, routing, and day-to-day operations.
---

Run `synckey --help` to list commands and `synckey COMMAND --help` for command-specific options. Examples use uppercase placeholders for values you supply.

## Setup and gateway

| Command | Purpose |
| --- | --- |
| `synckey setup` | Run interactive setup and add provider keys. |
| `synckey --guide` | Open the interactive walkthrough. |
| `synckey serve` | Start a detached gateway. |
| `synckey serve --foreground` | Run in the terminal or under a service supervisor. |
| `synckey serve --port 9000` | Start the gateway on a different port. |
| `synckey stop` | Stop the detached instance. |
| `synckey renew` | Generate a new unified key and invalidate the old key. Update clients after rotating. |
| `synckey version` | Print the installed CLI version. |

## Keys, models, and routing

| Command | Purpose |
| --- | --- |
| `synckey providers` | List provider IDs and signup links. |
| `synckey keys` | List stored keys and their status. |
| `synckey keys add PROVIDER` | Add an upstream credential interactively. |
| `synckey test` | Check provider credentials. |
| `synckey models --refresh` | Refresh the model index. |
| `synckey models --tier mid` | Show models in a tier. |
| `synckey config` | Show current model defaults and aliases. |
| `synckey config set-default MODEL` | Set the global default to a model, tier, or alias. |
| `synckey config provider-default PROVIDER MODEL` | Set a provider-specific default. |
| `synckey config alias NAME MODEL` | Create or update an alias. |
| `synckey config unalias NAME` | Remove an alias. |
| `synckey routing priority` | Show provider priority. Pass provider IDs to set the order. |
| `synckey tier set MODEL TIER` | Store a tier override. |
| `synckey tier unset MODEL` | Remove the stored override. |
| `synckey tier list` | Show tier overrides. |

## Application access and diagnostics

| Command | Purpose |
| --- | --- |
| `synckey clients create NAME --daily 5 --monthly 40` | Issue an app key with estimated USD limits. Add `--batch` for batches. |
| `synckey clients list` | Inspect registered clients. |
| `synckey clients revoke NAME` | Disable an app key. |
| `synckey config validate` | Check settings before restarting. |
| `synckey doctor` | Check local state and gateway health. |
| `synckey explain MODEL` | Preview routes without sending a prompt. |
| `synckey keys --limits ID --rpm 60 --tpm 100000` | Set request and token caps. |

## Monitoring

| Command | Purpose |
| --- | --- |
| `synckey status` | Show an overview of provider and key state. |
| `synckey dash` | Open the terminal dashboard. |
| `synckey usage --recent` | Inspect recent usage records. |
| `synckey usage --spend` | Inspect estimated costs grouped by provider and model. |
| `synckey events --limit 20` | Show recent routing and key events. |
| `synckey deferred list` | Show recent deferred jobs. |
| `synckey deferred get ID` | Inspect a deferred job by ID. |

Use the same state directory for the gateway and CLI. If the CLI sees different keys or usage than the service, compare their `SYNCKEY_HOME` and `SYNCKEY_DB` values.
