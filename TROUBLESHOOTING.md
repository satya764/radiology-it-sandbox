# Troubleshooting

Problems hit while building this, with the cause and the fix.

## Engine sends `AA` even when the orders API is down

**Symptom:** stop the API (`docker compose stop orders`), send an order, and the sender still gets
`MSA|AA`. The order never reaches the database, but the EHR thinks it was delivered.

**Cause:** the source connector's Response was `Auto-generate (After source transformer)`. That
ACKs as soon as the message parses, before any destination runs.

**Fix:** Source > Source Settings > Response: `Auto-generate (Destinations completed)`, and keep the
destination's Queue Messages on `Never`. Now a failed POST returns `MSA|AE`, so the sender knows
to resend. To push a stuck message through after the API is back: Dashboard > View Messages >
right-click the errored message > Reprocess Messages.

## OHIF warns about an inconsistent series

**Symptom:** the viewer shows a warning on the seeded studies and the slices don't stack.

**Cause:** every slice was a copy of the same test image, so all had the same
ImagePositionPatient.

**Fix:** `seed_studies.py` sets a different z position (5 mm apart) and SliceLocation per slice.

## Admin client: "error connecting to the server" although the engine is up

**Symptom:** `curl -sk https://127.0.0.1:8443/api/server/version` works, the login window doesn't.

**Cause:** Java resolves `localhost` to IPv6 `::1`, but Docker only publishes the port on
`127.0.0.1`.

**Fix:** use `https://127.0.0.1:8443` as the server address.

## Admin client on Apple Silicon: "No toolkit found" right after login

**Symptom:** login succeeds, then `RuntimeException: No toolkit found` /
`Error initializing QuantumRenderer: no suitable pipeline found`.

**Cause:** the `openjfx.jar` the engine serves has no arm64 macOS native libraries. OpenWebStart
also failed to register the local Java 17 install.

**Fix:** `python3 scripts/admin_client.py`. It downloads the client jars from the engine, swaps
`openjfx.jar` for the official JavaFX 17 `mac-aarch64` jars from Maven Central, and starts the client
on Java 17 (`brew install --cask temurin@17`).
