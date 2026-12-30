# Claims and receipts

Every claim, one runnable receipt. Run these on the user's machine from a
temporary clone of the source the node was built from, and remove it when
done, so no checkout is left behind (`src="$(mktemp -d)" && git clone -q
https://github.com/auto-network/autonomy.git "$src" && cd "$src"`, then `cd && rm -rf "$src"`); show
the output, not this file. If a receipt fails, that's a finding — report it
instead of the claim. They need `git` and Python 3; the first one also `pytest`.

The dashboard's address on this machine, whatever its port:

```bash
D="https://$(docker port autonomy-dashboard-1 8080 | head -1 | sed 's/^0\.0\.0\.0/localhost/')"
```

## No CDN at runtime

**Claim:** every UI library is vendored in the image; browsers never
contact a third-party origin.

```bash
python3 -m pytest tools/dashboard/tests/test_no_cdn_dependencies.py -q
curl -sk "$D" | grep -i "content-security-policy" -A1 || \
  curl -skI "$D" | grep -i content-security
ls tools/dashboard/static/vendor/
```

The test pins the property; the CSP names no third-party origin; the
vendor directory is the receipts in bytes.

## No account, no license check, and a short list of what it contacts

**Claim:** Autonomy reports nothing about you or your use; your assistants come
from their makers, and those may count it. By itself a running node
contacts only what the table "What it contacts by itself" in the source's
`README.md` names, and stops when you stop it there.

```bash
grep -n "AUTONOMY_BASE_IMAGE\|AUTONOMY_TAILWIND_URL" docker-compose.yml
docker exec -u autonomy -w /app autonomy-dashboard-1 docker compose config | grep -iE "image:|environment:" -A8
```

Watch it yourself: the name of every server the dashboard opens an encrypted
connection to, for ten minutes.

```bash
docker run --rm --net=container:autonomy-dashboard-1 nicolaka/netshoot \
  timeout 600 tshark -lni any -f 'tcp port 443' -Y tls.handshake.extensions_server_name \
  -T fields -e tls.handshake.extensions_server_name
```

Building fetches anonymously (base image, PyPI, tailwind), each
mirror-overridable; the session images fetch each assistant from its maker.

## The image is signed; a tampered image is refused

**Claim:** the published image verifies against the project key; mutable
references are refused outright. Only for an installation from a release (Path B):
one from the source built its image itself, and nobody signed it. It needs
[`cosign`](https://github.com/sigstore/cosign/releases).

```bash
./deploy/verify-image.sh "some-repo/image:latest"     # exits 2: refuses mutable refs
./deploy/verify-image.sh "$(docker inspect -f '{{.Config.Image}}' autonomy-dashboard-1)"   # image@sha256:... verifies or fails
```

## One volume is the whole deployment

**Claim:** move the volume, the machine is you — identity, orgs, graph,
everything.

```bash
docker volume inspect autonomy-data
python3 -m tools.portability snapshot --help
```

The snapshot/restore path is quiesced and fail-closed (refuses torn or
newer-format volumes). The round-trip — snapshot one machine, restore into a
fresh one, and confirm the restored machine carries the same identity,
membership, data and serving credential — is exercised by
`tools/tests/test_portability.py`, which needs no Docker. That a second
machine serves a published note after the publisher stops is exercised by
`node deploy/harness/fleet-workflow.mjs` (needs Docker; offer, don't force).

## The project network sits clear of the operator's own LAN

**Claim:** the Compose stack pinned its network to `AUTONOMY_SUBNET` and that
subnet overlaps nothing the host routes — the daemon did not silently allocate
a block on top of the operator's home network.

```bash
# After the install, re-read live state and compare the CREATED network
# against the host routes. Read-only; creates nothing.
python3 -m tools.network.network_preflight
docker network inspect "$(docker network ls --format '{{.Name}}' | grep _default | head -1)" \
  --format '{{range .IPAM.Config}}{{.Subnet}}{{end}}'
```

The preflight report's "Pool / host-route overlap" line should read clear and
"Existing network COLLISIONS with the operator's LAN" should list nothing; the
inspected subnet should equal the `AUTONOMY_SUBNET` you recorded in §2. A
non-empty collisions section means a network is sitting on a real network the
host uses — recreate it on a pinned subnet before proceeding.

## No mandated registry or distribution channel

**Claim:** you can obtain, build, and run Autonomy without permission from
anyone — including its authors.

```bash
grep -c "phone\|telemetry\|license" deploy/entrypoint.sh; cat deploy/entrypoint.sh
```

The receipt is the shape of the whole install you just did: a source the
user chose and a local build. The served copy of this very document is
convenience, and you can diff it against `deploy/install/verify.md` in the
source.
