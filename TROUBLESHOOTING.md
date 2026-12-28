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

Later the Response moved to `Postprocessor`: a script builds the ACK after the API answers, so a
wrong-patient refusal gets `MSA|AR` (don't resend) and only "not saved" gets `MSA|AE`.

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

## Admin client: "No toolkit found" right after login

**Symptom:** login succeeds, then `RuntimeException: No toolkit found` /
`Error initializing QuantumRenderer: no suitable pipeline found`.

**Cause:** the client needs a Java with JavaFX built in. The `openjfx.jar` the engine serves holds JavaFX
classes but no native libraries (checked: 0 `.dylib`/`.so`/`.dll` inside), so on a plain JDK such as
Temurin it can't draw anything. The project itself develops on Zulu 17 FX (its `.sdkmanrc` says
`java=17.0.17.fx-zulu`), but the README doesn't say the client needs it. This isn't specific to Apple
Silicon; any JDK without JavaFX fails the same way. OpenWebStart also failed to register the local JDK.

**Fix:** download Azul Zulu 17, package "JDK FX", for your OS from azul.com/downloads, then

```
JAVA_HOME=/path/to/zulu17-fx/Contents/Home python3 scripts/admin_client.py
```

Tested on an M-series Mac: Temurin 17 fails with "No toolkit found", Zulu 17.0.21 FX reaches the
Dashboard.

**Upstream:** this is [OpenIntegrationEngine/engine#277](https://github.com/OpenIntegrationEngine/engine/issues/277),
fixed in 4.7.0. It shows up here because `openintegrationengine/engine:latest` on Docker Hub is still 4.5.2
([#721](https://github.com/OpenIntegrationEngine/engine/issues/721), where I added this case and the missing
arm64 image). Without a JavaFX JDK, `scripts/admin_client.py` falls back to swapping in the official JavaFX
17 jars from Maven Central (Apple Silicon only).
