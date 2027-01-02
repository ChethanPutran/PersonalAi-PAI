# Durable task events

By default the task event stream (`GET /api/v1/tasks/events`) is kept in memory: after a server restart a client gets one
`resync` event and reloads its list. With NATS JetStream the events survive a restart and are shared between several backends.

1. Start NATS with the stack (`compose.yaml` or `compose.dev.yaml`):

   ```bash
   docker compose --profile durable-events up -d
   ```

2. In the admin panel (Settings), or in `config/overrides.yaml`, set these together:

   ```yaml
   event_bus:
     nats_enabled: true
     nats:
       url: nats://pai-nats:4222
       servers: [nats://pai-nats:4222]
   task_events:
     backend: jetstream
   ```

3. Restart the backend (`docker compose --profile durable-events restart pai-backend`).

Check the **Task event log** card on the admin panel's Resources page: "durable (JetStream)". "Degraded" means the
server could not reach NATS at start and is using memory; start NATS and restart the backend.

NATS is not published on the host. Keep the profile on every later `docker compose` command (or set
`COMPOSE_PROFILES=durable-events` in `.env`), or the NATS container is left out. To turn it off again, set
`task_events.backend: memory` and `event_bus.nats_enabled: false`, and restart.
