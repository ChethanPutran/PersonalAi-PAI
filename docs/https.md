# HTTPS for the web app (microphone)

Browsers allow the microphone (web chat voice) only on `https://` or `http://localhost`. The compose files have a
`pai-https` service (Caddy, `docker/Caddyfile`) that serves the backend over https with a certificate from its own
private CA (`tls internal`).

1. In `.env`: `PAI_HTTPS_HOST=<the name or IP you type in the browser>` (default `localhost`), optional `PAI_HTTPS_PORT` (default 8443).
2. `docker compose -f compose.dev.yaml up -d pai-https` (or `compose.yaml`).
3. Open `https://<PAI_HTTPS_HOST>:8443/chat`. WebSockets (voice, chat status, devices) and streaming replies pass through.
4. The browser warns about the certificate until it trusts the CA: copy it out with
   `docker cp pai-https:/data/caddy/pki/authorities/local/root.crt ./pai-root.crt` and import it as a trusted
   authority (Chrome: Settings > Privacy and security > Security > Manage certificates > Authorities; Firefox:
   Settings > Privacy & Security > Certificates > View Certificates > Authorities; Windows/macOS: system keychain).
   Clicking through the warning also works for the mic, but the app cannot register a service worker that way.

Changing `PAI_HTTPS_HOST` makes Caddy issue a new certificate for it on the next start. The CA lives in the
`pai-https-data` volume: keep it, or every browser must trust the new root again. The mobile apps keep using port 8000.
