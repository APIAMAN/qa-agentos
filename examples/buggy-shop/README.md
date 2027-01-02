# Demo shop

A small API with planted bugs, to try the API tests on. It needs only Python 3.12.

```bash
python examples/buggy-shop/shop.py --port 8200                   # works as described
python examples/buggy-shop/shop.py --port 8200 --bugs all        # every planted bug
python examples/buggy-shop/shop.py --port 8200 --bugs wrong-total
```

`openapi.yaml` describes the correct behaviour. `python shop.py --help` lists the bugs.

| Login method | Kind of credential | Demo values |
|---|---|---|
| `shopKey` | API key | `demo-shop-key` |
| `auditor` | Basic | `demo-auditor` / `demo-auditor-password` |
| `staff` | Bearer | `demo-staff-token` |
| `shopLogin` | OAuth client | `demo-client` / `demo-client-secret` |

The shop keeps everything in memory, so a restart resets it. Do not put it on the internet.

To test it from the runner container, start it with `--host 0.0.0.0`, set `ALLOW_PRIVATE_TARGETS=true`, and
create a target with the address the egress proxy can reach, for example `http://host.docker.internal:8200`.
On Linux that name needs `extra_hosts: ["host.docker.internal:host-gateway"]` on the `egress-proxy` service.
