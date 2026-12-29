# Traefik (Docker) integration

If you run Traefik in Docker with host services exposed via
`host.docker.internal`, use a dynamic config like:

```yaml
http:
  routers:
    snap:
      rule: Host(`snap.nextstoplabs.org`)
      entryPoints:
        - https
      service: snap
      tls:
        certResolver: letsencrypt
  services:
    snap:
      loadBalancer:
        servers:
          - url: "http://host.docker.internal:8000"
```

## Gotchas

1. **`host.docker.internal` needs `host-gateway` on Linux.** The Traefik
   container must be started with:

   ```yaml
   extra_hosts:
     - "host.docker.internal:host-gateway"
   ```

   (Your other routers already work through this, so it's likely set.)

2. **Gunicorn must NOT bind to 127.0.0.1 only.** From inside a container,
   `host.docker.internal` is the host's gateway IP (e.g. `172.17.0.1`), not
   loopback. `deploy/systemd/snap-platform.service` therefore binds
   `0.0.0.0:8000`. **Close port 8000 in your cloud/edge firewall** (IONOS
   firewall or `ufw deny 8000`) so the API is only reachable through Traefik.

3. **Django must trust the proxy.** `snap_platform/settings.py` already sets
   `SECURE_PROXY_SSL_HEADER` and `CSRF_TRUSTED_ORIGINS` (default
   `https://snap.nextstoplabs.org`). If you use additional domains, override
   via `.env` in the project root — both systemd units load it
   (`EnvironmentFile=-...`):

   ```
   SNAP_ALLOWED_HOSTS=snap.nextstoplabs.org,rail.s2r.nextstoplabs.org
   SNAP_CSRF_TRUSTED_ORIGINS=https://snap.nextstoplabs.org,https://rail.s2r.nextstoplabs.org
   ```

4. **Large bodies.** Traefik's default max request body is unlimited for
   reverse proxies, but if you use a buffering middleware set it >= 50M for
   large GPX traces.
